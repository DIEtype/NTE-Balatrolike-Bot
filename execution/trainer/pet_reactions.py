"""Turn a policy event into one short, evidence-bound text/pose decision."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Cue:
    pose: str
    text: str = ""
    priority: int = 0
    ttl: float = 1.6


REST = Cue("idle")
SEARCH = Cue("think", "（正在深度思考中...）", 1)
TIERS = ((1_000_000, "100万！我再数一遍零。"), (10_000_000, "1000万！小数点往哪儿跑？"),
         (100_000_000, "破亿！这下真是个小目标了。"), (1_000_000_000, "10亿！刚才谁说小目标来着？"),
         (2_100_000_000, "21亿！这张记分板，值得截个图。"))
SWAPS = {"rescue", "reach", "steel", "draw", "street", "open_street"}
SHOP = ("挑选商品中…", "货比三家中…", "（捂紧钱包）")
CARD_LINES = {
    "Blueprint": "复制！待会儿给你挑个好上家。",
    "Brainstorm": "首位拷贝来了，底下那个位置要留好。",
    "OnePunch": "只给一次结算？行，这拳有四倍。",
    "PickySelection": "少拿一张手牌，换250分。这买卖我做。",
    "RefinedLifestyle": "精致生活！我给建筑攒的好词条都有用了。",
    "WelcomeBack": "欢迎您再来？那我可真要常来了。",
    "Tycoon": "商界大亨到位。钱留手里也能加倍率。",
    "WorkingCapital": "流动资金！每攒10金，多25分。",
}


def amount(value):
    return f"{value:,}" if abs(value) < 100_000 else f"{value / 10_000:.1f}万"


class Reactions:
    def __init__(self, name=lambda key: key):
        self.name = name
        self.reset()

    def reset(self):
        self.seen = set()
        self.ready = self.pending = self.scope = self.revision = self.stage = None
        self.shop_count = 0
        self.in_shop = False
        self.previous_phase = None
        self.beat = 0
        self.refreshes = 0
        self.growth_refreshes = 0
        self.lines = {}
        self.last_offer = None

    def variant(self, key, *lines):
        count = self.lines.get(key, 0)
        self.lines[key] = count + 1
        return lines[count % len(lines)]

    def once(self, key):
        if key in self.seen:
            return False
        self.seen.add(key)
        return True

    def read(self, row):
        status = row.get("status")
        if status == "ready":
            scope = row.get("host"), row.get("run_id")
            rev = row.get("revision")
            stage = (row["act"] - 1)*3 + row["blind"] + 1 if type(row.get("act")) is int and type(row.get("blind")) is int else None
            if (self.scope is not None and scope != self.scope
                    or type(rev) is int and type(self.revision) is int and rev < self.revision
                    or stage == 1 and (self.previous_phase in (7, 8) or self.stage and self.stage > 1)):
                self.reset()
            self.scope, self.revision, self.previous_phase, self.stage = scope, rev, row.get("phase"), stage
            self.ready, self.pending = row, None
            return self.decision(row)
        if status == "dispatch_started":
            if self.ready and self.ready.get("observation") == (row.get("action") or {}).get("observation_ticket"):
                self.pending = (row["ticket"], self.ready, self.stage)
            return None
        if status in ("blocked", "dispatch_failed", "error"):
            self.ready = self.pending = None
            return Cue("stunned", "这步还要核对。", 7, 2)
        if status != "outcome" or not self.pending or row.get("ticket") != self.pending[0]:
            return None
        _, before, stage = self.pending
        self.pending = self.ready = None
        result = row.get("result") or {}
        if result.get("status") != "observed":
            return Cue("think", "还没看清，先别记分。", 7, 2)
        op = (before.get("policy_action") or [""])[0]
        if op == "reroll":
            self.refreshes += 1
            if "WelcomeBack" in (before.get("rack_cards") or []) or (before.get("thought") or {}).get("kind")=="grow_refresh":
                self.growth_refreshes += 1
        if op=="skip_shop" and row.get("phase") != 4:
            self.in_shop = False
        delta, bank, old = result.get("booked_score_delta"), row.get("blind_score"), before.get("blind_score")
        same_stage = (before.get("act"), before.get("floor")) == (row.get("act"), row.get("floor"))
        settled = (op == "settle" and same_stage and all(type(n) is int for n in (old, bank, delta))
                   and delta >= 0 and bank - old == delta)
        if settled:
            self.seen.update(limit for limit, _ in TIERS if limit <= old)
        won24 = (stage == 24 and op in ("settle", "finish") and same_stage and row.get("phase") in (3, 8)
                 and row.get("passed") is True and self.once("won24"))
        celebrations = [line for limit, line in TIERS if settled and old < limit <= bank and self.once(limit)]
        challenge = self.challenge(before.get("difficulty")) if won24 else ""
        if celebrations:
            return Cue("win", ("24关过啦！" if won24 else "") + celebrations[-1] + challenge, 10, 2.7)
        if won24:
            return Cue("win", "24关过了！" + (challenge or "让我叉会儿腰。"), 10, 2.7)
        if settled:
            predicted = (before.get("thought") or {}).get("estimate")
            if self.once(("receipt", stage)):
                target = before.get("target") or (before.get("thought") or {}).get("target")
                if type(target) is int and old < target <= bank and bank-target <= target*.05:
                    line = f"好险好险，只多了{amount(bank-target)}分！" if bank>target else "一分不多。好险，刚好压线！"
                    return Cue("ready", line, 5, 2)
                end = ("，对上了。" if predicted == delta else "，和预计有出入。") if predicted is not None else "。"
                return Cue("ready", f"到账{amount(delta)}{end}", 5, 2)
        if row.get("phase") == 4 and before.get("phase") != 4:
            return self.shop()
        return None

    def shop(self):
        if self.in_shop:
            return None
        self.in_shop = True
        self.refreshes = 0
        self.growth_refreshes = 0
        self.last_offer = None
        text = SHOP[self.shop_count % len(SHOP)]
        self.shop_count += 1
        return Cue("think", text, 3, 2)

    @staticmethod
    def challenge(difficulty):
        if type(difficulty) is int and 1 <= difficulty < 10:
            return f"要去试试难度{difficulty+1}吗？"
        return ""

    def shopping(self, row, op):
        arrival = self.shop()
        item = row.get("item") or {}
        card = item.get("card")
        name = item.get("name") or (self.name(card) if card else "这张")
        f = row.get("thought") or {}
        # Repeated advice from the same shelf must not advance the shopping dialogue.
        offer = (row.get("revision"), tuple(row.get("policy_action") or [op]))
        if offer == self.last_offer:
            return None
        self.last_offer = offer
        if op == "reroll":
            count = self.refreshes + 1
            rack = row.get("rack_cards")
            if f.get("kind") == "grow_refresh" or rack and "WelcomeBack" in rack:
                lines = ("刷新一次，再来就长0.3倍率。", "再养0.3。老板，我又来了。", "继续养倍率，我都快混成店员了。")
                growth = self.growth_refreshes
                return Cue("plan", lines[growth] if growth < len(lines) else f"第{count}刷，再来接着长。", 5)
            if rack is None and f.get("kind") != "reroll":
                return Cue("think", "我再翻一页。", 4)
            lines = ("我再看看下一排。", "第二刷了，还没挑中。", "三刷。老板，换点新面孔？")
            text = lines[count-1] if count<=3 else f"第{count}刷了……好牌藏哪儿了？"
            return Cue("think" if count==1 else "plan" if count==2 else "stunned", text, 5)
        if op in ("buy_pack","open_pack_ui"):
            if op == "buy_pack":
                return Cue("ready",self.variant(op,"我挑这个包。","这个包里会有谁？"),4)
            return Cue("ready", self.variant("pack","能开出什么呢？","拆包是我最擅长的部分。","来，让我看一眼！"), 5)
        if op in ("buy_card","pack_take"):
            if card in CARD_LINES and self.once(("card",card)):
                return Cue("ready",CARD_LINES[card],6,2.3)
            if name=="精益求精" and self.once(("card",name)):
                return Cue("ready","精益求精，前面这几关靠你撑场啦。",6,2.3)
            if op == "pack_take":
                return Cue("play",self.variant(op,f"包里我挑{name}。",f"就你啦，{name}。"),5)
            price = item.get("price")
            txt = f"{price}金，{name}归我。" if type(price) is int and price>=0 else f"我拿{name}。"
            return Cue("ready",self.variant(op,txt,f"{name}，进货！"),4)
        if op == "select_theme":
            return Cue("think","先挑主题，再拆里面那层。",4)
        if op == "sell_joker":
            if f.get("kind") == "replacement":
                return Cue("plan", f"{name}先歇会儿，给{self.name(f['incoming'])}腾个位。",6,2.3)
            return Cue("plan",self.variant(op,f"{name}先下班，空个位置。",f"换阵容了，{name}先撤。"),5)
        if op == "skip_shop" and f.get("kind") == "save":
            return Cue("think",f"再刷净花{f['net']}金。捂紧，走人。",5)
        if op == "skip_shop":
            for passed in row.get("offered_cards") or []:
                if passed in CARD_LINES and self.once(("left_on_shelf",passed)):
                    return Cue("think",f"{self.name(passed)}我看见啦，这家先逛到这。",4)
        return arrival

    def decision(self, row):
        action = row.get("policy_action") or [(row.get("action") or {}).get("op","")]
        op = action[0]
        if row.get("phase") == 4:
            return self.shopping(row, op)
        self.in_shop = False
        if row.get("phase") != 2:
            return REST
        self.beat += 1
        f = row.get("thought") or {}
        kind = f.get("kind")
        if kind == "payout" and self.once((kind,self.stage)):
            opening = "让复制吃利息" if f["interest_copy"] else "换个收钱的站位"
            text = self.variant(kind, f"{opening}。预计收益{f['before']:g}→{f['after']:g}金。",
                                f"结算键等等。换个位，预计多收{f['after']-f['before']:g}金。")
            return Cue("plan", text,7,2.5)
        if kind == "shiny" and self.once((kind,self.stage)):
            return Cue("ready","够过了，闪亮还能收钱。再结一次。" if f["bank"]>=f["target"] else "闪亮有进账，这手先结。",6,2.2)
        if kind == "harvest" and self.once((kind,self.stage)):
            return Cue("plan","过关先等等，小铺的换牌钱还没收完。" if op=="discard" else "先摆小铺，剩下的换牌还能挣钱。",6,2.2)
        if kind in SWAPS and self.once(kind):
            if kind == "rescue":
                text = f"差{amount(f['target']-f['bank']-f['before'])}分。换{len(f['known'])}张还有救！"
            elif kind == "reach":
                goal = "一亿" if f["milestone"] == 100_000_000 else "11亿"
                text = f"够过了。换{len(f['known'])}张捞钢牌，冲{goal}！"
            elif kind == "steel":
                text = f"钢牌在第{f['count']}张。我来捞它。"
            elif kind == "draw":
                text = f"下一张是{self.name(f['incoming'])}。这手我换。"
            elif kind == "open_street":
                text = "先让街边小铺开张，再换牌。"
            else:
                text = "小铺还开着，换张牌赚点零花。"
            return Cue("plan", text, 6, 2.5)
        if kind in ("move", "place", "salvage") and f["estimate"] > f["before"] and self.once((kind,self.stage)):
            card = (row.get("item") or {}).get("name") or "这张"
            text = (f"{card}放这儿，预计{amount(f['before'])}→{amount(f['estimate'])}。"
                    if kind != "salvage" else f"再拧一下，预计能到{amount(f['estimate'])}。")
            if kind == "place":
                text = self.variant(kind,text,f"这里试过了，预计{amount(f['estimate'])}分。")
            return Cue("plan", text, 3, 2.3)
        if kind == "flow_plan" and self.once((kind, self.stage)):
            return Cue("play", f"这波客流，给{self.name(f['card'])}。", 3, 1.8)
        last_chance = (row.get("plays")==1 and type(f.get("target")) is int and type(f.get("bank")) is int
                       and f["bank"] < f["target"])
        if kind == "settle" and self.once(("last_chance" if last_chance else kind, self.stage)):
            predicted = f["estimate"]
            need = f.get("target", row.get("target"))
            bank = f.get("bank", row.get("blind_score"))
            score = f"我算这手有{amount(predicted)}。结！"
            if type(bank) is int and type(need) is int and bank < need:
                gap = need-bank
                if predicted < gap and row.get("plays")==1:
                    score = f"最后一手，预计还差{amount(gap-predicted)}。悬了……"
                elif predicted < gap:
                    score = self.variant("short",score,"有点难，这手还够不到线。")
                elif predicted >= gap*1.5:
                    score = self.variant("easy","简单简单，这手预计够了。",score)
            return Cue("think", score, 4, 2)
        if op in ("place","flow") and self.once(("look_at_rack",self.stage)):
            cards = row.get("rack_cards") or []
            for card,line in (("RefinedLifestyle","建筑带的好词条，精致生活都记着呢。"),
                              ("WorkingCapital","流动资金在手，零钱也是分。"),
                              ("Tycoon","钱包先捂好，大亨按存款算倍率。"),
                              ("OnePunch","就这一拳，我再瞄一眼。"),
                              ("PickySelection","少一格手牌，那250分可得用上。"),
                              ("Blueprint","我看看，复制现在跟着谁。")):
                if card in cards and self.once(("play_card",card)):
                    return Cue("think",line,3,2)
        return Cue("play" if op in ("place", "flow", "move_building") else "think",
                   "...." if self.beat % 9 == 0 else "")
