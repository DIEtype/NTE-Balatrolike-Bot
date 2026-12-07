"""Consume the bound Anomaly host's visible activity snapshots, one request at a time."""
from collections import Counter
from datetime import datetime, timezone
import json
import re
import time
from uuid import uuid4

from game_knowledge import Terrain, generic_shop_value, identify, identity
from native_samples import HostFeed, NativeWindow, convert, journal
from trainer_core import ARMS, PRIORITY, TAG_NAMES, bf, queue_request, route, write_json
from result_screen import defeat_labels, result_pair, visible_client
from visual_actions import prepare, raised_target, raised_without_hover, read_unknown_offers, semantic_frame

WORDS={"enter":("进入关卡","开始本关","进入本关","Play Blind"),"route_skip":("跳过关卡","跳过本关","跳关","Skip Blind"),
       "settle":("结算","开始结算","进行结算","Settle"),"clear":("完成关卡","结束本关","通过本关","Finish Blind"),
       "leave":("离开商店","离店","Leave Shop"),"reward":("领取过关奖励","领取通关奖励","领取奖励","Claim Reward"),
       "discard":("换牌","确认换牌","Discard"),"pack_done":("结束选牌","跳过卡包","Skip Pack"),
       "new_run":("新的一局","再来一局","重新开局","重新开始挑战","New Run")}
WON=("挑战成功","挑战胜利","本轮胜利","Run Won")
LOST=("你输了","挑战失败","本轮失败","Run Lost","Game Over")
LAND_WORDS=("买地","购地","地块","扩建","购买土地","buy plot","buy land")
KINDS={"普通地":"普通地","高价值":"高价值","河景":"河景","城市纪念碑":"城市纪念碑"}

HAND_WIDGET = re.compile(r"(?:UI_)?BalatroLikeHandCardItem\d*(?:_C(?:_\d+)?)?", re.I)
# SDK visibility flags. Disabled and locked hand cards can still belong to the visible hand.
OFF_PAGE = 1 | 2 | 4 | 8 | 256 | 512 | 2048 | 4096

def visible_hand_candidate(control):
    if control["category"] == 3 or control.get("reasons", 0) & OFF_PAGE:
        return False
    ancestry = " ".join(control.get(k, "") for k in ("window", "owner", "path")).lower()
    return "balatrolikeshop" not in ancestry

def value(texts,pattern):
    hits={m[1] for text in texts if (m:=re.fullmatch(pattern,text,re.I))}
    return hits.pop() if len(hits)==1 else None

def read_frame(catalog, result_scores=None):
    controls=catalog["controls"]
    texts={line.strip() for c in controls if not (c.get("reasons",0) & (256|1024|2048|4096))
           for line in c["text"].splitlines() if line.strip()}
    active=[c for c in controls if c["category"]==1 and not c.get("reasons") and not c.get("land")
            and not any(w in c["text"].lower() for w in LAND_WORDS)]
    buttons={k:[c for c in active if c["text"].strip() in words] for k,words in WORDS.items()}
    native_names={"discard":"Btn_DiscardSelected","play_hand":"Btn_PlayAllHandCards",
                  "play_selected":"Btn_PlaySelected","pending_play":"Btn_UndoPendingPlay"}
    for op,name in native_names.items():
        buttons[op]=[]
        for c in active:
            caption=c["text"].strip()
            named=c.get("name")==name and "balatrolikesceneform" in c.get("window","").lower()
            if op=="play_selected" and caption in WORDS["settle"]+WORDS["discard"]:continue
            if op=="discard" and caption and caption not in WORDS["discard"]:continue
            if named or caption in WORDS.get(op,()):buttons[op].append(c)
    has_native_items=any(HAND_WIDGET.fullmatch(c.get("name","")) and visible_hand_candidate(c) for c in controls)
    cards=[];offers=[];cells={}; spots=[]; selected=[];slot_markers=[]
    for c in controls:
        text=c["text"].strip()
        if (m:=re.fullmatch(r"(?:格子\s*)?([A-Z]\d+)\s*[:：· ]\s*(普通地|高价值|河景|城市纪念碑)",text)):
            cells[m[1]]=KINDS[m[2]]
            if c in active and m[2] not in ("河景","城市纪念碑"):spots.append((m[1],c))
        if (m:=re.fullmatch(r"(?:购买|Buy)\s*[:： ]?\s*(.+?)\s*[\(（·]\s*(\d+)\s*(?:金币|G)?[)）]?",text,re.I)):
            if c in active:offers.append((identity(m[1].strip()),int(m[2]),c))
        path=" ".join(str(c.get(k,"")) for k in ("owner","path","name")).lower()
        if not visible_hand_candidate(c):continue
        if has_native_items:
            if not HAND_WIDGET.fullmatch(c.get("name","")):continue
        elif c.get("name") in native_names.values() or not any(k in path for k in ("handcard","hand_card","cardinhand","handitem","handentry")):continue
        lines=[part.strip() for part in text.splitlines() if part.strip()]
        code=lines[0] if lines else None
        is_selected="已选中" in lines or "选中" in lines or "Selected" in lines
        is_plain=any(v in lines for v in ("无词条","无附加效果","无正面词条","No edition"))
        marks=any(v in lines for v in ("未选中","Unselected")) or is_selected
        card=identity(code)
        binding=[c.get(k,"") for k in ("window","owner","path","name")] + [code]
        cards.append(dict(**card,key=c["key"],widget=c.get("name"),binding=binding,plain=is_plain,selected=is_selected,clickable=c in active))
        slot_markers.append(marks)
        if is_selected:selected.append(c["key"])
    score=value(texts,r"(?:关卡分数|分数|Score)\s*[:： ]\s*(\d+\s*/\s*\d+)")
    names={name:tag for tag,name in TAG_NAMES.items()}
    tags={names[t] for t in texts if t in names}
    wallet=value(texts,r"(?:金币|余额|Gold)\s*[:： ]\s*(\d+)")
    chips=value(texts,r"(?:底分|Chips)\s*[:： ]\s*(\d+)")
    mult=value(texts,r"(?:倍率|Mult)\s*[:： ]\s*(\d+(?:\.\d+)?)")
    counts={}
    for t in texts:
        if m:=re.fullmatch(r"(DistinctBuildingCards/[A-Za-z]+)\s*[:：=]\s*(\d+)",t):counts[m[1]]=int(m[2])
    run=value(texts,r"(?:局号|Run ID)\s*[:： ]\s*([\w-]+)")
    layout=value(texts,r"(?:棋盘编号|Layout ID)\s*[:： ]\s*([\w-]+)")
    outcome="won" if texts.intersection(WON) else "failed" if texts.intersection(LOST) else None
    if texts.intersection(WON) and texts.intersection(LOST):outcome=None
    pair=result_pair(active)
    if pair and result_scores and all(result_scores.get(k,0)>=.73 for k in ("lost","again","below")) and not texts.intersection(WON):
        outcome="failed"
        buttons["new_run"]=[pair[0]]
    # On a blind result, underlying shop or hand controls do not define a playable page.
    result_visible=bool(pair)
    blind_names={"小关":0,"大关":1,"底关":2,"Boss":2}
    blind=value(texts,r"(?:当前关卡|本关|Blind)\s*[:： ]\s*(小关|大关|底关|Boss)")
    blind=blind_names.get(blind)
    native_blinds={"SmallBlindCard":0,"BigBlindCard":1,"BossBlindCard":2}
    route_controls=[c for c in active if c.get("owner") in native_blinds
                    and (c.get("name"),c["text"].strip()) in (("Button_Choose","选择"),("Button_Skip","跳过"))]
    owners={c["owner"] for c in route_controls}
    if len(owners)==1:
        owner=next(iter(owners))
        blind=native_blinds[owner]
        for op,name in (("enter","Button_Choose"),("route_skip","Button_Skip")):
            buttons[op]=[c for c in route_controls if c["name"]==name]
    # Short labels are shared with other pages. Accept them only with an explicit active blind.
    elif blind is not None and not owners:
        for op,word in (("enter","选择"),("route_skip","跳过")):
            buttons[op]+=[c for c in active if c["text"].strip()==word]
    current_tag=value(texts,r"(?:本关跳关奖励|当前跳关标签|Current skip tag)\s*[:： ]\s*(.+)")
    if current_tag:
        tags={names.get(current_tag,current_tag)} if (current_tag in names or current_tag in TAG_NAMES) else set()
    elif blind==2:
        tags=set()
    plays=value(texts,r"(?:剩余结算|结算次数|Plays)\s*[:： ]\s*(\d+)")
    swaps=value(texts,r"(?:剩余换牌|换牌次数|Discards)\s*[:： ]\s*(\d+)")
    first=bool(texts.intersection(("本关尚未换牌","本关首次换牌可用","First discard available")))
    hero=bool(texts.intersection(("当前角色：黑羽","角色：黑羽","当前助理：黑羽")))
    def pause_menu(c):
        return "balatrolikepausemenu" in (c.get("window","")+" "+c.get("owner","")+" "+c.get("path","")).lower()
    paused=any(pause_menu(c) for c in controls) and (any(pause_menu(c) for c in active) or not any(buttons.values()))
    return dict(paused=paused,result_visible=result_visible,result_scores=result_scores,blind=blind,
                texts=sorted(texts),buttons=buttons,active=active,cards=cards,offers=offers,spots=spots,
                selected=selected,selection_known=bool(slot_markers) and all(slot_markers),terrain=cells,
                run=run,layout=layout,outcome=outcome,first=first,black_feather=hero,score=score,
                tag=next(iter(tags)) if len(tags)==1 else None,wallet=int(wallet) if wallet else None,
                plays=plays,swaps=swaps,scene={"base_chips":int(chips) if chips else None,"base_mult":float(mult) if mult else None,"counts":counts})

def progressed(op,before,after):
    a,b=set(before["actions"]),set(after["actions"])
    if op=="inspect_offer":
        return bool(before.get("visual_offer")) and after.get("armed_offer")==before["visual_offer"]
    if not b and not after["outcome"]:return False
    if after["outcome"] and not before["outcome"]:return op=="settle"
    if op=="new_run":return not after["outcome"] and not after.get("result_visible") and bool(b & {"enter","settle","play_hand"})
    if op=="enter":return bool(b & {"settle","play_hand"}) and not after.get("result_visible")
    if op=="route_skip":
        old,new=before.get("blind"),after.get("blind")
        return (old in (0,1) and new==old+1 and "enter" in b) or ("enter" not in b and bool(b & {"reward","leave"}))
    if op in ("clear","reward","leave","pack_done","choose_card"):
        return op not in b and a!=b
    if op=="buy_card":
        quote=before.get("chosen_offer")
        if not quote or "leave" not in b:return False
        if v:=before.get("visual_offer"):
            prices=after.get("shelf_prices") or []
            return len(prices)>v["slot"] and prices[v["slot"]]==-1 and after["wallet"]==v["wallet"]-v["price"]
        return (before["offers"].count(quote)>after["offers"].count(quote)
                and before["wallet"] is not None and after["wallet"]==before["wallet"]-quote[1])
    if op=="settle":
        return (before["score"] is not None and after["score"] is not None and before["score"]!=after["score"]
                or before.get("plays") is not None and after.get("plays") is not None and before["plays"]!=after["plays"]
                or bool(b & {"clear","reward","leave"}))
    if op=="discard" and before.get("swaps") is not None and after.get("swaps") is not None:
        return before["swaps"]!=after["swaps"]
    if op=="play_hand":
        return ("pending_play" not in a and "pending_play" in b or bool(b & {"clear","reward","leave"}) or
                bool(before.get("hand_widgets")) and before["hand_widgets"]!=after.get("hand_widgets") and
                bool(b & {"play_hand","settle","discard"}))
    if op=="play_selected":
        return ("pending_play" in a and "pending_play" not in b and bool(b & {"settle","play_hand","clear","reward","leave"}))
    if op in ("discard","place","select_card"):
        if op=="select_card" and (before.get("wanted_card") or [""])[0]=="visible_hand":
            if after.get("confirmed_single")==before["wanted_card"]:return True
            return "pending_play" not in a and {"pending_play","play_selected"}<=b
        if not before["hand"] or (not after["hand"] and op=="select_card"):return False
        if op=="select_card":
            return bool(before.get("wanted_card")) and after.get("selection_known") and after.get("selected_bindings")==[before["wanted_card"]]
        return (bool(after.get("selection_known")) and
                [c[0] for c in before["hand"]]!=[c[0] for c in after["hand"]])
    return False


def target_widget(receipt,cards):
    if not receipt or receipt.get("status")!="ui_click_completed" or receipt.get("op") not in ("at_select_card","select_card"):
        return None
    matches=[]
    for card in cards:
        window,owner,_,name,caption=card["binding"]
        path=(window+"/"+owner+"/"+name if receipt["op"]=="at_select_card" else window+"/"+name)
        if receipt.get("target")==path+" "+(caption or ""):matches.append(card)
    return matches[0] if len(matches)==1 else None


def hand_scope(state):
    widgets=state.get("hand_widgets") or []
    rows=state.get("visual_hand_rows") or []
    if not widgets or len(widgets)!=len(rows) or len(set(widgets))!=len(widgets):return None
    return tuple(widgets),tuple(rows)


def selected_outline(pending,before,after):
    wanted=before.get("wanted_card")
    if not wanted or len(wanted)!=3 or wanted[0]!="visible_hand" or not pending.get("bound_widget"):return False
    scope=hand_scope(after)
    if not scope or scope[0]!=tuple(before.get("hand_widgets") or ()) or pending["bound_widget"] not in scope[0]:return False
    prior=hand_scope(before)
    if prior and scope!=prior:return False
    _,slot,row=wanted
    if type(slot)!=int or not 1<=slot<=len(scope[1]) or scope[1][slot-1]!=row:return False
    boxes=after.get("visual_hand_boxes",[])
    if len(boxes)!=len(scope[1]):return False
    base=(pending.get("visual_target") or {}).get("hover_boxes",[])
    if prior and raised_target(base,boxes,slot):return True
    return raised_without_hover(boxes,slot,after.get("cursor_after")) and raised_without_hover(boxes,slot,after.get("cursor_before"))


def consumed_widget(before,after,widget):
    old=before.get("hand_widgets") or []
    new=after.get("hand_widgets") or []
    if not widget or old.count(widget)!=1 or len(set(old))!=len(old) or not new:return False
    return bool(set(after["actions"]).intersection({"play_hand","play_selected","discard","settle"})) and sorted(new)==sorted(x for x in old if x!=widget)


def recorded_widget(pending):
    receipt=pending.get("receipt") or {}
    if (pending.get("op")!="select_card" or receipt.get("ticket")!=pending.get("ticket")
        or receipt.get("status")!="ui_click_completed" or receipt.get("op") not in ("select_card","at_select_card")):return None
    target=receipt.get("target","").partition(" ")[0].split("/")
    if not target or "balatrolikesceneform" not in target[0].lower():return None
    widget=target[-1]
    old=json.loads(pending["state"]).get("hand_widgets") or []
    return widget if old.count(widget)==1 and re.fullmatch(r"(?:UI_)?BalatroLikeHandCardItem\d*_C_\d+",widget) else None

def merge_native(s,n):
    if not n:return
    if n["phase"]==1 and s["buttons"]["enter"] and s["blind"] is None and n.get("blind_type") in (0,1,2):
        s["blind"]=n["blind_type"]
    if n["phase"]==3 and s["buttons"]["leave"]:
        if s["wallet"] is None:s["wallet"]=n["wallet"]
        owned={item["row_id"] for item in n["reported_rack"] if item["row_id"]}
        s["owned"]=owned
        for c in s["active"]:
            m=re.fullmatch(r"(?:购买|Buy)\s*[:： ]?\s*(.+)",c["text"].strip())
            if not m:continue
            card=identify(m[1])
            if not card:continue
            quotes=[item for item in n["quotes"] if item["row_id"]==card.row_id and item["kind"]==card.kind
                    and type(item["price"])==int and item["price"]>=0]
            if len(quotes)==1 and not any(x["key"]==c["key"] for _,_,x in s["offers"]):
                s["offers"].append((identity(card.row_id,card.kind),quotes[0]["price"],c))
    if n["phase"]==2 and (s["buttons"]["settle"] or s["buttons"]["play_hand"]):
        # The only binding shared by these two channels is a visibly named card.
        # An anonymous UMG instance is never mapped by list position.
        seen=Counter(c["row_id"] for c in s["cards"] if c["row_id"])
        native=Counter(c["row_id"] for c in n["hand_by_id"].values() if c["row_id"])
        if n["hand_count"]==len(s["cards"])==len(n["hand_by_id"]):
            for c in s["cards"]:
                key=c["row_id"]
                if key and seen[key]==native[key]==1:
                    c["native_candidate_id"]=next(uid for uid,ref in n["hand_by_id"].items() if ref["row_id"]==key)

def decide(s,arm,selected_by_policy=None):
    def button(k):
        matches=s["buttons"][k]
        if len(matches)==1:return k,matches[0]["key"]
    if s.get("paused"):return None
    if s["outcome"]:return button("new_run")
    if s["result_visible"] or s["buttons"]["new_run"]:return None
    if s.get("armed_offer") and len(s["offers"])==1:return "buy_card",s["offers"][0][2]["key"]
    for k in ("reward","clear"):
        if b:=button(k):return b
    if button("enter") or button("route_skip"):
        if arm[0]=="tag" and button("route_skip") and s["blind"]!=2:
            if s["blind"] is not None and route(arm[0],s["blind"],s["tag"])=="skip":return button("route_skip")
        return button("enter")
    if button("leave"):
        options=[]
        for item,price,c in s["offers"]:
            row=item["row_id"]
            if not row or row in s.get("owned",()) or s["wallet"] is None or price>s["wallet"]:continue
            delta=generic_shop_value(identify(row,item["kind"]),s["scene"])
            if row in bf.ECONOMY_PICKS or (delta is not None and delta>0):
                rank=bf.ECONOMY_PICKS.index(row) if row in bf.ECONOMY_PICKS else len(bf.ECONOMY_PICKS)
                options.append((rank,-(delta or 0),price,c["key"]))
        if options:
            key=min(options)[-1]
            return s.get("points",{}).get(key,{}).get("action","buy_card"),key
        if s["wallet"] is None or not (s["offers"] or "售罄" in s["texts"] or "Sold out" in s["texts"]):return None
        return button("leave")
    if button("pack_done"):
        for c in s["active"]:
            m=re.fullmatch(r"(?:选择|选取)\s*[:： ]\s*(.+)",c["text"].strip())
            if m and identify(m[1]):return "choose_card",c["key"]
        return button("pack_done")
    if button("pending_play") and button("play_selected"):
        if selected_by_policy and selected_by_policy[0]=="visible_hand":return button("play_selected")
        selected=[c["binding"] for c in s["cards"] if c["selected"]]
        if selected_by_policy and s["selection_known"] and selected==[selected_by_policy]:return button("play_selected")
        return None
    if s.get("confirmed_single") and selected_by_policy==s["confirmed_single"]:
        sites=[(cell,c) for cell,c in s["spots"] if any(x in c.get("name","").lower()
               for x in ("legalplacement","placeablecell","availableplacement")) and s["terrain"].get(cell) in ("普通地","高价值")]
        if sites:return "place",min(sites,key=lambda x:(s["terrain"][x[0]]!="高价值",x[0]))[1]["key"]
        # The live scene's selected-card button has an empty caption even when active.
        # Bind by its native widget name only after this policy's single selection was observed.
        window=s.get("confirmed_hand_window")
        matches=[c for c in s["buttons"]["play_selected"] if c["text"].strip() in ("打出选中的牌","打出选中手牌","Play Selected")
                 or (window and c.get("window")==window and c.get("name")=="Btn_PlaySelected" and not c["text"].strip())]
        if len(matches)==1:return "play_selected",matches[0]["key"]
        return None
    if not button("settle") and not button("play_hand"):return None
    if s.get("visual_cards") and not s["buttons"]["pending_play"]:
        card=max(s["visual_cards"],key=lambda c:identify(c["row_id"],"building").raw.get("BaseCapacity",0))
        return "select_card",card["key"]
    cards=[c for c in s["cards"] if c["row_id"] and c["kind"]=="building"]
    if arm[1]=="first" and s["black_feather"] and s["first"] and s["selection_known"] and button("discard"):
        pool=[c for c in cards if c["plain"] and (c["clickable"] or c["selected"])]
        pool.sort(key=lambda c:(PRIORITY.index(c["row_id"]) if c["row_id"] in PRIORITY else len(PRIORITY),c["key"]))
        if pool:
            wanted=pool[0]["key"]
            if s["selected"]==[wanted]:return button("discard")
            if not s["selected"]:return "select_card",wanted
    if s["selection_known"] and s["spots"]:
        # Only explicit legal placement buttons for the selected instance qualify.
        spots=[(cell,c) for cell,c in s["spots"] if any(v in c.get("name","").lower()
               for v in ("legalplacement","placeablecell","availableplacement"))
               and s["terrain"].get(cell) in ("普通地","高价值")]
        if spots and len(s["selected"])==1 and any(c["key"]==s["selected"][0] for c in cards):
            return "place",min(spots,key=lambda x:(s["terrain"][x[0]]!="高价值",x[0]))[1]["key"]
    if not s["selected"] and s["selection_known"] and cards and s["terrain"]:
        usable=[c for c in cards if c["clickable"]]
        if usable:
            pick=max(usable,key=lambda c:identify(c["row_id"],"building").raw.get("BaseCapacity",0))
            return "select_card",pick["key"]
    if cards and s["score"] and button("settle"):
        score,target=map(int,s["score"].split("/"))
        if target>0 and score>=target:return button("settle")
    if s["cards"]:return None
    return button("settle")

class Controller:
    """A settled command needs a changed semantic state before another action is issued."""
    def __init__(self,channel,cancel,notify,allow_pointer=True):
        self.dir,self.cancel,self.notify=channel,cancel,notify
        self.db=Terrain(channel/"terrain.sqlite")
        self.logfile=channel/"auto-training.jsonl"
        self.pending_file=channel/"auto-pending.json"
        self.episode_file=channel/"auto-episode.json"
        self.rounds=Counter();self.wins=Counter()
        if self.logfile.exists():
            for line in self.logfile.read_text(encoding="utf-8").splitlines():
                try:r=json.loads(line)
                except ValueError:continue
                if r.get("event")=="outcome":
                    arm=tuple(r["arm"]);self.rounds[arm]+=1;self.wins[arm]+=int(r["result"]=="won")
        self.arm=self.next_arm()
        self.last=None
        self.pending=json.loads(self.pending_file.read_bytes()) if self.pending_file.exists() else None
        if self.pending and self.pending.get("arm"):self.arm=tuple(self.pending["arm"])
        saved=json.loads(self.episode_file.read_bytes()) if self.episode_file.exists() else {}
        self.outcome_open=bool(saved.get("terminal") or self.pending and self.pending.get("op")=="new_run")
        self.eligible=False
        self.feed=HostFeed(journal.DEFAULT_LOGS,int(channel.name.split("-")[0]))
        self.native=NativeWindow();self.native_busy_until=0
        self.local_run=uuid4().hex;self.local_layout=uuid4().hex
        self.rejected_frame=None;self.rejected=set()
        self.selected_by_policy=None
        self.armed_offer=None
        self.allow_pointer=allow_pointer
        self.hand_bindings={}
        self.binding_scope=None
        self.selection_watch=None
        self.outline_samples=0
        self.reported_wait=None
        self.pending_since=time.monotonic()
        if self.pending:
            path=self.dir/(self.pending["ticket"]+".json")
            if path.exists():
                reply=json.loads(path.read_bytes())
                if reply.get("ticket")==self.pending["ticket"]:
                    self.pending["receipt"]=reply
                    self.pending["ack"]=reply.get("status")
                    if bound:=recorded_widget(self.pending):self.pending["bound_widget"]=bound
                    self.pending_since-=max(0,time.time()-reply.get("at_ms",time.time()*1000)/1000)

    def next_arm(self):
        if min(self.rounds[a] for a in ARMS)<2 or sum(self.rounds.values())%5==0:
            return min(ARMS,key=lambda a:self.rounds[a])
        return max(ARMS,key=lambda a:(self.wins[a]+1)/(self.rounds[a]+2))

    def log(self,kind,**data):
        with self.logfile.open("a",encoding="utf-8") as f:
            f.write(json.dumps(dict(event=kind,time=datetime.now(timezone.utc).isoformat(),arm=self.arm)|data,
                               ensure_ascii=False,separators=(",",":"))+"\n")

    def request(self,op,selector=None,ticket=None):
        ticket=ticket or uuid4().hex
        queue_request(self.dir,ticket,op,selector)
        p=self.dir/(ticket+".json"); end=time.monotonic()+7
        while not p.exists() and time.monotonic()<end:
            if self.cancel.wait(.08) and op=="scan":return None,None
            if self.cancel.is_set():time.sleep(.08)
        if not p.exists():return None,None
        receipt=json.loads(p.read_bytes())
        c=self.dir/(ticket+".catalog.json")
        catalog=json.loads(c.read_bytes()) if c.exists() else None
        if op=="scan":
            p.unlink(missing_ok=True);c.unlink(missing_ok=True)
        return receipt,catalog

    def run(self, *, one_building=False):
        dirty=False;published=time.monotonic()
        trial_target=None
        trial_started=time.monotonic()
        try:
            if (self.dir/"bridge-placement-pending.json").exists():
                return "上一笔桥接放牌尚待核对，请用「桥接试放一张」复核"
            if one_building and self.pending:
                return "上一笔动作仍待核对，本次未开始试打"
            while not self.cancel.is_set():
                if one_building and time.monotonic()-trial_started>60:
                    return "单卡试打结束，尚未核实目标离手或落格" if trial_target else "一分钟内未能绑定建筑牌，未发出动作"
                for event in self.feed.poll():
                    dirty=True;self.log("native_observation",record=event)
                    self.native.accept(event)
                    if event["event"]=="request":self.native_busy_until=time.monotonic()+4
                if dirty and time.monotonic()-published>=5:
                    convert(journal.DEFAULT_LOGS,self.dir.parents[1]/"native-training")
                    dirty=False;published=time.monotonic()
                receipt,cat=self.request("scan")
                if self.cancel.is_set():break
                if not cat or not cat.get("frame"):
                    self.notify("等待 Anomaly 活动数据 · "+(receipt or {}).get("status","暂无回执"))
                    self.cancel.wait(1);continue
                if self.rejected_frame!=cat["frame"]:
                    self.rejected_frame=cat["frame"];self.rejected.clear()
                policy_catalog=cat if not self.rejected else {**cat,"controls":[
                    {**c,"category":2} if c["key"] in self.rejected else c for c in cat["controls"]]}
                scores=None
                if result_pair(policy_catalog["controls"]):
                    scores=defeat_labels(visible_client(self.feed.pid))
                s=read_frame(policy_catalog,scores)
                native=self.native.current()
                merge_native(s,native)
                image=None;vision_error=None;cursor_before=None;cursor_after=None
                if (not s["paused"] and not s["outcome"] and not s["result_visible"]
                    and any("balatrolike" in c.get("window","").lower() for c in s["active"])):
                    if self.pending or self.selection_watch:cursor_before=visible_client(self.feed.pid,read_cursor=True)
                    image=visible_client(self.feed.pid)
                    if image is not None:
                        try:
                            semantic_frame(s,image,self.pending,self.armed_offer)
                            if self.pending or self.selection_watch:cursor_after=visible_client(self.feed.pid,size=image.size,read_cursor=True)
                            if self.allow_pointer and not self.pending:read_unknown_offers(s,image,self.feed.pid,self.cancel)
                        except (ValueError,RuntimeError,OSError,ImportError) as error:
                            vision_error=str(error)
                            # A rejected partial read must not create an action.
                            s=read_frame(policy_catalog,scores);merge_native(s,native)
                    if self.cancel.is_set():break
                if s["layout"] or s["terrain"] or s["buttons"]["settle"]:
                    s["terrain"]=self.db.update(self.dir.name,s["run"] or self.local_run,
                                                s["layout"] or self.local_layout,cat["sequence"],s["terrain"])
                if not s["paused"] and s["cards"] and image is None and not vision_error:
                    vision_error="没有取得游戏前台画面"
                fingerprint=(cat["frame"],json.dumps(native,sort_keys=True),s["outcome"],s.get("visual_page"),s.get("hand_read_status"),
                             s["blind"],s["tag"],s["wallet"],str(s.get("shelf_prices")),str(s.get("visual_cards")),vision_error)
                if fingerprint!=self.last:
                    self.log("observation",frame=cat["frame"],source=cat["source"],controls=cat["controls"],
                             hand=s["cards"],native=native,terrain=s["terrain"],wallet=s["wallet"],score=s["score"],
                             blind=s["blind"],skip_tag=s["tag"],offers=[dict(card=i,price=p,control=c["key"]) for i,p,c in s["offers"]],
                             outcome=s["outcome"],defeat_label_scores=scores,visual_page=s.get("visual_page"),
                             visual_cards=s.get("visual_cards"),visual_hand_rows=s.get("visual_hand_rows"),
                             hand_read_status=s.get("hand_read_status"),read_error=vision_error)
                    self.last=fingerprint
                # Require a changed business observation, not a new SDK scan number or animation.
                stamp=dict(run=s["run"],wallet=s["wallet"],score=s["score"],outcome=s["outcome"],
                           hand=[[c["raw_id"],c["selected"]] for c in s["cards"]],terrain=s["terrain"],tag=s["tag"],
                           blind=s["blind"],result_visible=s["result_visible"],
                           shelf_prices=s.get("shelf_prices"),armed_offer=s.get("armed_offer"),
                           selected_bindings=[c["binding"] for c in s["cards"] if c["selected"]],
                           hand_widgets=[c["widget"] for c in s["cards"]],
                           visual_hand_rows=s.get("visual_hand_rows"),visual_hand_boxes=s.get("visual_hand_boxes",[]),
                           cursor_before=cursor_before,cursor_after=cursor_after,
                           plays=s["plays"],swaps=s["swaps"],selection_known=s["selection_known"],
                           offers=[[i["row_id"] or i["raw_id"],p] for i,p,_ in s["offers"]],
                           actions=sorted(k for k,v in s["buttons"].items() if v))
                scope=hand_scope(stamp)
                if scope!=self.binding_scope:
                    self.hand_bindings.clear()
                    self.binding_scope=scope
                watch=self.pending if self.pending and self.pending["op"]=="select_card" else self.selection_watch
                match=None
                if watch:
                    old=json.loads(watch["state"])
                    match=target_widget(watch.get("receipt"),s["cards"])
                    if match:watch["bound_widget"]=match["widget"]
                    if selected_outline(watch,old,stamp):
                        self.outline_samples+=1
                        if self.outline_samples>=2:
                            stamp["confirmed_single"]=s["confirmed_single"]=old["wanted_card"]
                            bound=[c for c in s["cards"] if c["widget"]==watch["bound_widget"]]
                            if len(bound)==1:
                                s["confirmed_hand_window"]=bound[0]["binding"][0]
                    else:self.outline_samples=0
                else:self.outline_samples=0
                if self.pending:
                    previous=json.loads(self.pending["state"])
                    verified=progressed(self.pending["op"],previous,stamp)
                    removed=self.pending["op"] in ("select_card","play_selected","place") and consumed_widget(previous,stamp,self.pending.get("bound_widget"))
                    if removed:verified=True
                    interrupted=bool(s["outcome"] and not previous["outcome"] and not verified)
                    moved_to_route=(s["blind"] is not None and bool(s["buttons"]["enter"])
                                    and self.pending["op"] in ("select_card","play_hand","play_selected","discard","place")
                                    and "enter" not in previous["actions"])
                    if not verified and not interrupted and not moved_to_route:
                        elapsed=int(time.monotonic()-self.pending_since)
                        op=self.pending["op"];ack=self.pending.get("ack","no_receipt")
                        reason=("无法读取前台游戏画面" if image is None and op=="select_card" else
                                "旧请求缺少点击前牌面，正复核无悬停时的选中标记与手牌变化" if op=="select_card" and self.pending.get("visual_target") and not self.pending["visual_target"].get("hover_boxes") else
                                "尚未看到目标牌选中、移出手牌或进入待提交状态" if op=="select_card" else "后续局面尚未确认")
                        if elapsed>=12 and self.reported_wait!=(self.pending["ticket"],reason):
                            self.log("pending_unconfirmed",ticket=self.pending["ticket"],op=op,ack=ack,reason=reason,elapsed=elapsed,
                                     observed_actions=stamp["actions"],hand_widgets=stamp["hand_widgets"],target=self.pending.get("visual_target"))
                            self.reported_wait=(self.pending["ticket"],reason)
                        wanted=previous.get("wanted_card") or []
                        label=(identity(wanted[-1]).get("name") or str(wanted[-1])) if wanted else op
                        self.notify(f"{label} · {ack} · {reason}（{elapsed} 秒）");self.cancel.wait(.5);continue
                    self.log("target_left_hand" if removed else "action_interrupted_by_terminal" if interrupted else "action_superseded_by_route" if moved_to_route else "subsequent_observation",
                             ticket=self.pending["ticket"],frame=cat["frame"],state=stamp,reward=None)
                    self.selected_by_policy=(previous.get("wanted_card") if self.pending["op"]=="select_card"
                                             and verified and not removed and self.pending.get("ack")=="ui_click_completed" and not s["outcome"] else None)
                    self.selection_watch=self.pending if self.selected_by_policy else None
                    if self.selected_by_policy and scope and match and previous.get("wanted_card",[None])[0]=="visible_hand" and scope==hand_scope(previous):
                        self.hand_bindings[tuple(self.selected_by_policy)]=match["key"]
                    self.armed_offer=(previous.get("visual_offer") if self.pending["op"]=="inspect_offer" and verified else None)
                    if self.pending["op"]=="new_run":self.eligible=True
                    if self.pending["op"] in ("enter","route_skip","new_run"):self.local_layout=uuid4().hex
                    completed_op=self.pending["op"]
                    self.pending_file.unlink(missing_ok=True);self.pending=None
                    if one_building:
                        if removed:return "实测目标牌已离手，具体落格尚待棋盘核对"
                        if interrupted or moved_to_route:return "牌局页面已切换，本次单卡试打结束"
                        if completed_op in ("play_selected","place"):
                            return "单卡提交后局面已变化，目标落格尚待核对"
                if one_building and (s["outcome"] or s["result_visible"] or s["buttons"]["enter"] or s["buttons"]["leave"]):
                    return "当前不在出牌页，本次单卡试打结束"
                if s["outcome"] and not self.outcome_open:
                    self.log("outcome" if self.eligible else "attached_outcome",result=s["outcome"],frame=cat["frame"])
                    if self.eligible:
                        self.rounds[self.arm]+=1;self.wins[self.arm]+=int(s["outcome"]=="won")
                    self.eligible=False
                    self.outcome_open=True
                    write_json(self.episode_file,{"terminal":True})
                    self.local_run=uuid4().hex
                if self.outcome_open and not s["outcome"] and not s["result_visible"] and (s["buttons"]["enter"] or s["buttons"]["settle"] or s["buttons"]["play_hand"]):
                    self.arm=self.next_arm();self.outcome_open=False
                    write_json(self.episode_file,{"terminal":False})
                if self.selected_by_policy and not (self.selected_by_policy[0]=="visible_hand" and (s["buttons"]["pending_play"] or s.get("confirmed_single")==self.selected_by_policy)) and stamp["selected_bindings"]!=[self.selected_by_policy]:
                    if (self.selection_watch and self.selected_by_policy[0]=="visible_hand" and
                        not s["outcome"] and not s["buttons"]["enter"] and not s["buttons"]["leave"] and
                        self.selection_watch.get("bound_widget") in stamp["hand_widgets"]):
                        self.notify("目标单卡仍在手中，正在复核选中态");self.cancel.wait(.5);continue
                    self.selected_by_policy=None
                    self.selection_watch=None
                action=decide(s,self.arm,self.selected_by_policy)
                if not action:
                    self.notify("游戏处于暂停菜单，等待返回牌局" if s["paused"] else
                                "单卡已选中，等候可确认的放置格或单卡提交控件" if s.get("confirmed_single") else
                                "等待同一游戏窗口前台显示失败标题、未达标和新的一局" if s["result_visible"] else
                                vision_error or s.get("hand_read_status") or "已读到手牌控件，等待识别牌面" if s["cards"] else
                                "等待当前关位与跳关奖励" if s["buttons"]["enter"] else
                                "等待当前货架与金币" if s["buttons"]["leave"] else
                                f"已收到 {len(cat['controls'])} 个活动控件，等待可判定动作")
                    self.cancel.wait(.6);continue
                if self.cancel.is_set():break
                if time.monotonic()<self.native_busy_until:
                    self.notify("同一宿主报告其他策略的动作，等待其结束");self.cancel.wait(.5);continue
                op,key=action; ticket=uuid4().hex
                if one_building:
                    if op=="select_card":
                        candidates=[c for c in s["cards"]+s.get("visual_cards",[]) if c["key"]==key]
                        if trial_target or len(candidates)!=1 or candidates[0].get("kind")!="building":
                            return "未取得唯一可试打的建筑，本次结束"
                        if s["selected"] or s["buttons"]["pending_play"]:
                            return "已有选中或待提交的牌，本次未开始试打"
                    elif op not in ("play_selected","place") or not trial_target or self.selected_by_policy!=trial_target:
                        return "当前策略没有为这张建筑给出放置动作，本次结束"
                    elif not (s.get("confirmed_single")==trial_target or s["selection_known"] and stamp["selected_bindings"]==[trial_target]):
                        self.notify("正在核对是否只选中目标建筑");self.cancel.wait(.3);continue
                target=s.get("points",{}).get(key)
                mapped_key=None
                if target:
                    if op=="select_card":
                        mapped_key=self.hand_bindings.get(("visible_hand",target["slot"],target["row"]))
                    if mapped_key and not any(c["clickable"] and c["key"]==mapped_key for c in s["cards"]):mapped_key=None
                    if not mapped_key and not self.allow_pointer:
                        self.notify("无鼠标模式 · 当前目标尚未绑定到具名或已核实的活动控件");self.cancel.wait(.5);continue
                if target and not mapped_key:
                    if cat.get("trainer_protocol")!=2:
                        self.notify("当前宿主仍在用旧版训练插件，请在 Anomaly 重新载入黑羽策略训练");self.cancel.wait(.6);continue
                    target_id=(key,json.dumps(target,sort_keys=True))
                    if target_id in self.rejected:
                        self.notify("Anomaly 尚未确认该位置有唯一可操作的活动控件");self.cancel.wait(.6);continue
                    try:point=prepare(self.feed.pid,image,target,self.cancel)
                    except (ValueError,RuntimeError,OSError) as error:
                        self.notify("等待重新核实目标 · "+str(error));self.cancel.wait(.5);continue
                    if not point or self.cancel.is_set():
                        if op=="select_card" and not self.cancel.is_set():
                            self.notify("未能定位单卡控件。请保持游戏前台，也可将鼠标停在目标牌面上。")
                            self.cancel.wait(.4)
                        continue
                    if op=="select_card" and cat.get("card_hit_rect") and target.get("visible_rect"):
                        bounds=visible_client(self.feed.pid,size=image.size,screen_rect=target["visible_rect"])
                        if not bounds or not(bounds[0]<=point[0]<bounds[2] and bounds[1]<=point[1]<bounds[3]):continue
                        point=(*point,*bounds)
                if op=="select_card":
                    stamp["wanted_card"]=next(c["binding"] for c in s["cards"]+s.get("visual_cards",[]) if c["key"]==key)
                    if one_building:trial_target=stamp["wanted_card"]
                if op=="buy_card":
                    stamp["chosen_offer"]=next([i["row_id"] or i["raw_id"],p] for i,p,c in s["offers"] if c["key"]==key)
                if target and "quote" in target:stamp["visual_offer"]=target["quote"]
                signature=json.dumps(stamp,sort_keys=True,ensure_ascii=False)
                self.pending=dict(ticket=ticket,state=signature,op=op,target=list(action),frame=cat["frame"],arm=self.arm,
                                  visual_offer=stamp.get("visual_offer"),visual_target=target)
                if op in ("play_selected","place") and self.selection_watch:self.pending["bound_widget"]=self.selection_watch.get("bound_widget")
                self.outline_samples=0;self.reported_wait=None;self.pending_since=time.monotonic()
                write_json(self.pending_file,self.pending)
                self.log("action",origin="project_policy",**self.pending)
                pointed=target and not mapped_key
                reply,_=self.request("at_"+op if pointed else op,point if pointed else (cat["frame"],mapped_key or key),ticket)
                status=(reply or {}).get("status","no_receipt");self.log("receipt",ticket=ticket,status=status,host_receipt=reply)
                self.pending.update(ack=status,receipt=reply)
                if bound:=recorded_widget(self.pending):self.pending["bound_widget"]=bound
                write_json(self.pending_file,self.pending)
                refused=(status in ("no_matching_control","ambiguous_control","click_refused","expired","bulk_play_disabled","cursor_changed","pick_unavailable","scan_failed")
                         or status=="ui_click_refused" and reply.get("invocations")==0)
                if refused and status not in ("cursor_changed","expired"):
                    self.rejected.add(target_id if pointed else mapped_key or key)
                if refused or status in ("catalog_changed","incomplete_catalog"):
                    self.pending_file.unlink(missing_ok=True);self.pending=None
                    if one_building:return f"单卡请求未执行（{status}），本次结束"
                self.notify(f"{op} · {status}");self.cancel.wait(.35)
        finally:
            self.db.db.close()
            if dirty:convert(journal.DEFAULT_LOGS,self.dir.parents[1]/"native-training")
