"""Bind project page observations to individual Anomaly hover picks."""
from functools import lru_cache
import sys

import numpy as np
from PIL import Image

from game_knowledge import identity
from result_screen import visible_client
from runtime_paths import VISUAL_HELPER, visual_helper_ready


def available():
    """True when the optional board helper is installed at the resolved path."""
    return visual_helper_ready(VISUAL_HELPER)


@lru_cache(maxsize=1)
def readers():
    helper = VISUAL_HELPER
    if not (helper / "chapter_read.py").is_file():
        raise FileNotFoundError(
            "截图识别需要可选的摆牌助手（nte-board-bot），当前目录没有 chapter_read.py："
            f"{helper}。请用 CITYPAVER_BOARD_HELPER 指向该目录后重启训练器。"
            "未安装时策略会跳过需要画面识别的动作，其余流程不受影响。")
    if str(helper) not in sys.path:
        sys.path.insert(0,str(helper))
    import chapter_read
    import shop_vision
    from hand_frame import read_hand_frame
    return chapter_read,shop_vision,read_hand_frame


def mark(s,action,point,**facts):
    key=f"visual/{action}/{len(s['points'])}"
    s["points"][key]=dict(action=action,point=list(point),**facts)
    return {"key":key}


def appearance(image,point):
    x,y=map(int,point)
    crop=image.crop((x-26,y-20,x+27,y+21)).convert("RGB").resize((8,6),Image.Resampling.BOX)
    return np.asarray(crop,dtype=np.int16)


def hand_boxes(image):
    from auto_board import hand_hud
    from vision import card_boxes
    hud=hand_hud(image)
    return [list(map(int,b)) for b in sorted(card_boxes(image,hud[0]))] if hud else []


def raised_target(before,after,slot):
    """Check that exactly the chosen outline rose while the other outlines stayed put."""
    if not 2<=len(before)==len(after) or type(slot)!=int or not 1<=slot<=len(before):return False
    for index,(old,new) in enumerate(zip(before,after),1):
        if len(old)!=4 or len(new)!=4:return False
        l,t,r,b=old
        width=r-l
        if width<=0 or b<=t:return False
        if max(abs(l-new[0]),abs(r-new[2]))>.09*width:return False
        top=(t-new[1])/width; bottom=(b-new[3])/width
        if index==slot:
            if not (.10<=top<=.5 and .15<=bottom<=.65):return False
        elif abs(top)>.07 or abs(bottom)>.07:return False
    return True


def raised_without_hover(boxes,slot,cursor):
    if not cursor or not 3<=len(boxes)<=6 or not 1<=slot<=len(boxes):return False
    if any(len(box)!=4 for box in boxes):return False
    x,y=cursor
    if any(l-30<=x<=r+30 and t-75<=y<=b+75 for l,t,r,b in boxes):return False
    others=[box for i,box in enumerate(boxes,1) if i!=slot]
    w=float(np.median([r-l for l,t,r,b in others]))
    if w<=0 or any(not .86*w<=r-l<=1.14*w for l,t,r,b in boxes):return False
    tops=[v[1] for v in others];bottoms=[v[3] for v in others]
    if max(tops)-min(tops)>.09*w or max(bottoms)-min(bottoms)>.10*w:return False
    _,t,_,b=boxes[slot-1]
    return .10*w<=min(tops)-t<=.45*w and .15*w<=min(bottoms)-b<=.60*w


def direct_shelf(shop,image):
    if not (shop.matches(image,shop.EXIT_LABEL,"exit") and shop.matches(image,shop.REFRESH_LABEL,"refresh")):
        raise shop.Unreadable("商店离店与刷新控件未同时确认")
    wallet=shop.digits(image.crop((113,48,207,91)))
    prices=[None]*7
    faces=[]
    for slot in range(1,7):
        x,cy=shop.POINTS[slot];y=shop.PRICE_Y[slot]
        edge=shop.coin(image,x,y)
        if edge is None:
            if slot in (5,6) and shop.empty_slot(image,x,cy):continue
            raise shop.Unreadable(f"直营货位 {slot} 尚未读清")
        sold=any(shop.matches(image,(edge+4+dx,y-15+dy,edge+81+dx,y+16+dy),"sold")
                 for dx in (0,2,-2,4,-4) for dy in (0,-1,1))
        prices[slot]=-1 if sold else shop.digits(image.crop((edge+2,y-17,x+76,y+16)))
        if not sold and shop.physical_offer(image,slot)=="牌":
            faces.append((slot,(x-66,cy+69,x+65,cy+98)))
    captions={}
    if faces:
        for (slot,_),title in zip(faces,shop.read_fields(image,[rect for _,rect in faces]),strict=True):
            captions[slot]=title.strip("[]【】()|「」")
    return wallet,prices,captions


def semantic_frame(s,image,pending=None,armed=None):
    """Every point below is in the current normalized client, never a desktop position."""
    chapter,shop,hand=readers()
    norm=image.convert("RGB").resize((1920,1080),Image.Resampling.LANCZOS)
    s["points"]={}
    if s["paused"] or s["result_visible"] or s["outcome"]:return
    if shop.shop_landmarks(norm):
        s["visual_page"]="shop"
        quote=armed or (pending or {}).get("visual_offer")
        if quote and (armed or pending.get("op")=="inspect_offer"):
            slot=quote["slot"]
            point=shop.buy_button(norm,slot)
            x,_=shop.POINTS[slot]
            edge=shop.coin(norm,x,shop.PRICE_Y[slot])
            if point and edge is not None:
                y=shop.PRICE_Y[slot]
                cost=shop.digits(norm.crop((edge+2,y-17,x+76,y+16)))
                wallet=shop.digits(norm.crop((113,48,207,91)))
                if cost==quote["price"] and wallet==quote["wallet"]:
                    s.update(wallet=wallet,armed_offer=quote)
                    s["offers"]=[(identity(quote["row"]),cost,mark(s,"buy_card",point,quote=quote))]
                    return
        wallet,prices,captions=direct_shelf(shop,norm)
        s.update(wallet=wallet,offers=[],shelf_prices=prices)
        for slot in range(1,7):
            price=prices[slot]
            if price is None or price<0:continue
            point=shop.POINTS[slot]
            kind=shop.physical_offer(norm,slot)
            title=captions.get(slot) or (shop.icon_guess(norm,point,61) if kind=="策略" else None)
            card=identity(title)
            quote=dict(row=card["row_id"],slot=slot,price=price,wallet=wallet)
            s["offers"].append((card,price,mark(s,"inspect_offer",point,quote=quote)))
        l,t,r,b=shop.EXIT_LABEL
        s["buttons"]["leave"]=[mark(s,"leave",((l+r)//2,(t+b)//2))]
        if not s["offers"]:s["texts"].append("售罄")
        return
    if chapter.locate(norm):
        page=chapter.read_preview(norm)
        if page:
            if s["blind"] is not None and s["blind"]!=page.slot:
                s["paused"]=True
                return
            s.update(visual_page="route",blind=page.slot,route_goals=list(page.goals))
            from trainer_core import TAG_NAMES
            s["tag"]=next((k for k,v in TAG_NAMES.items() if page.slot<2 and v==page.tags[page.slot]),None)
            if not s["buttons"]["enter"]:s["buttons"]["enter"]=[mark(s,"enter",page.select_point)]
            if not page.skip_point:s["buttons"]["route_skip"]=[]
            elif not s["buttons"]["route_skip"]:s["buttons"]["route_skip"]=[mark(s,"route_skip",page.skip_point)]
            return
    if s["cards"] and (s["buttons"]["play_hand"] or s["buttons"]["play_selected"]) and not any(c["row_id"] for c in s["cards"]):
        read=hand(norm,checkpoint={"phase":"Playing"},captured_at=None,evidence="game_client",hwnd=None,foreground=True,
                  include_label_regions=True)
        names=read["hand_slots"] or []
        widgets={w["position"]:w for w in read["widgets"].get("hand_labels",[])}
        widgets.update((w["position"],w) for w in read["widgets"]["hand"])
        s["hand_read_status"]=f"活动控件 {len(s['cards'])} 张，画面读到 {len(names)} 张，识别到 {len(widgets)} 个单卡区域"
        if read["hand_view"]!="对局候选" or len(names)!=len(s["cards"]):return
        s["visual_page"]="hand"
        s["visual_hand_rows"]=[identity(name)["row_id"] for name in read["hand_slots"]]
        s["visual_hand_boxes"]=hand_boxes(norm)
        candidates=[]
        for position in sorted(widgets):
            w=widgets[position]
            card=identity(w["name"])
            if card["kind"]!="building":continue
            l,t,r,b=w["visible_rect"]
            target=mark(s,"select_card",((l+r)//2,(t+b)//2),row=card["row_id"],slot=w["position"],
                        visible_rect=[l,t,r,b])
            candidates.append(dict(**card,**target,binding=["visible_hand",w["position"],card["row_id"]],
                                   widget=None,plain=False,selected=False,clickable=True))
        s["visual_cards"]=candidates


def prepare(pid,image,info,cancel):
    """Recheck target pixels, move only the cursor, then let the SDK pick its own widget."""
    if cancel.is_set():return None
    _,shop,_=readers()
    norm=image.convert("RGB").resize((1920,1080),Image.Resampling.LANCZOS)
    pt=tuple(info["point"])
    actual=visible_client(pid)
    if actual is None or actual.size!=image.size:return None
    fresh=actual.convert("RGB").resize((1920,1080),Image.Resampling.LANCZOS)
    if np.abs(appearance(norm,pt)-appearance(fresh,pt)).mean()>13:return None
    op=info["action"]
    if op in ("inspect_offer","buy_card"):
        q=info["quote"]
        i=q["slot"]
        if not shop.shop_landmarks(fresh) or i not in range(1,7):return None
        x=shop.POINTS[i][0];y=shop.PRICE_Y[i]
        edge=shop.coin(fresh,x,y)
        if edge is None or shop.digits(fresh.crop((edge+2,y-17,x+76,y+16)))!=q["price"]:return None
        if shop.digits(fresh.crop((113,48,207,91)))!=q["wallet"]:return None
        if op=="buy_card" and shop.buy_button(fresh,i)!=pt:return None
    point=shop.client(pt,actual.size)
    screen=None
    if op=="select_card" and info.get("visible_rect"):
        screen=visible_client(pid,size=actual.size,hover_rect=info["visible_rect"])
    if screen is None:
        screen=visible_client(pid,point,actual.size)
    if not screen or cancel.wait(.18):return None
    if op=="select_card":
        # Compare with the target already hovered, so hovering alone cannot acknowledge selection.
        hovered=visible_client(pid)
        if hovered is None or hovered.size!=actual.size:return None
        info["hover_boxes"]=hand_boxes(hovered.convert("RGB").resize((1920,1080),Image.Resampling.LANCZOS))
    if op=="inspect_offer":
        tipped=visible_client(pid)
        if tipped is None or tipped.size!=actual.size:return None
        tip=shop.tooltip(shop.normal(tipped),shop.POINTS[i],title_hint=identity(q["row"])["name"])
        if identity(tip.name)["row_id"]!=q["row"]:return None
    return screen


def read_unknown_offers(s,image,pid,cancel):
    if s.get("visual_page")!="shop" or s.get("armed_offer"):return
    shop=readers()[1]
    moved=False
    try:
        for index,(card,price,control) in enumerate(s["offers"]):
            if card["row_id"] or price>s["wallet"] or cancel.is_set():continue
            target=s["points"][control["key"]]
            pt=tuple(target["point"])
            if not visible_client(pid,shop.client(pt,image.size),image.size):return
            moved=True
            if cancel.wait(.3):return
            actual=visible_client(pid)
            if actual is None or actual.size!=image.size:return
            try:title=shop.tooltip(shop.normal(actual),pt).name
            except shop.Unreadable:continue
            known=identity(title)
            target["quote"]["row"]=known["row_id"]
            s["offers"][index]=(known,price,control)
    finally:
        if moved and not cancel.is_set():
            visible_client(pid,shop.client((818,108),image.size),image.size)
            cancel.wait(.35)
