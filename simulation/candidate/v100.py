"""Use observed growth, the final payout order, and the visible replacement cards."""
from copy import copy

from card_model import abilities, cfg, kind
from v90 import TRAINER_PROFILE, ai_rack, effects, identity, name
from v91 import estimate_payment
from v94 import GOAL, known_pile, points, trial_after
from v99 import Policy as PreviousPolicy

LIMIT = 2_147_483_647
BONUSES = ("PermanentMultBonus", "PermanentXMultBonus", "PermanentChipsBonus")
COPIES = {"Brainstorm", "Blueprint"}


def income_rank(rack, cash, coupons):
    sources = [source for _, source in abilities(rack)]
    interest = min(8 if "CouponInterest" in coupons else 5, max(0, cash//5))
    if "CouponInterestPlus" in coupons:
        interest = max(interest, 8)
    for c in sources:
        interest *= cfg(c).get("InterestMultiplier", 1)
    return interest + 3 * sum(name(c) == "GoldenJoker" for c in sources)


def payout_move(s, legal, finishing):
    b = s["board"]
    rack = b["rack"]
    names = {name(c) for c in rack}
    if not names & COPIES or not names & {"ImportantCustomer", "GoldenJoker"}:
        return None
    bank = b["CurrentBlindScore"]
    target = b["BlindTargetScore"]
    if not finishing and (b["PlaysLeft"] != 1 or ("settle",) not in legal):
        return None
    current = income_rank(rack, s["cash"], s.get("coupons") or [])
    scores = None
    by_id = {identity(c): i for i,c in enumerate(rack)}
    best, move = (current, 0), None
    for a in legal:
        if a[0] != "move_joker":
            continue
        order = list(rack)
        order.insert(a[2], order.pop(by_id[a[1]]))
        amount = income_rank(order, s["cash"], s.get("coupons") or [])
        if amount <= current or amount < best[0]:
            continue
        value = 0
        if not finishing:
            if scores is None:
                scores = points(b)
            value = estimate_payment(b, order)[0]["score"]
            if bank < target and value < (target-bank)*1.2+5:
                continue
            if any(bank + value < goal <= bank + scores for goal in (100_000_000, GOAL)):
                continue
        if (amount,value) > best:
            best,move = (amount,value),a
    return move


def steel_exchange(s, legal):
    b = s["board"]
    if b["CurrentBlindScore"] >= b["BlindTargetScore"] or b.get("boss") == "DisposalFee":
        return None
    ids = {a[1] for a in legal if a[0] == "discard" and len(a)==2}
    fuel = [c for c in b["hand"] if identity(c) in ids and 7 not in effects(c)]
    if len(fuel)<2:
        return None
    pile = known_pile(b)
    if not pile or not any(7 in effects(c) for c in pile[1:len(fuel)]):
        return None
    fuel.sort(key=lambda c:(name(c) in ("StreetShop","Takoyaki"),kind(c)=="Building",bool(effects(c))))
    held = sum(7 in effects(c) for c in b["hand"])
    best_count, best_score = held, points(b)
    selected = None
    for k in range(1,min(len(fuel),len(pile))+1):
        if k>1 and 7 not in effects(pile[k-1]):
            continue
        move = ("discard", *(identity(c) for c in fuel[:k]))
        after = trial_after(s,pile,move).s["board"]
        count = sum(7 in effects(c) for c in after["hand"])
        score = points(after)
        if count > best_count and score > best_score*1.06:
            best_count,best_score = count,score
            selected = move if k>1 else None
    return selected


class Policy(PreviousPolicy):
    def __init__(self):
        super().__init__()
        self.growth = {}
        self.archive_first_seen = {}
        self.natural_hands = 2
        self.last_hand_coupon = 0
        self.closing = None
        self.pending_card = None

    def remember(self, s):
        b = s["board"]
        for c in b["rack"]:
            if c.get("boss_sealed"):
                continue
            totals = {k:(c.get(k) or 0)+(c.get(k.replace("Permanent","Pending")) or 0) for k in BONUSES}
            for key, field, initial in (("PermanentMultBonus","value","InitialMult"),("PermanentXMultBonus","mult","InitialXMult")):
                live = c.get(field)
                if live is not None and any(e["Op"] == ("GrowMult" if field=="value" else "GrowXMult") for e in self.card_effects(c)):
                    totals[key] = live-cfg(c)[initial]
            self.growth[identity(c)] = totals
            if name(c)=="GreenArchive":
                self.archive_first_seen.setdefault(identity(c),self.stage_at(s))
        if not any(name(c)=="OnePunch" for c in b["rack"]):
            coupons = int("CouponDiscardPlus" in (s.get("coupons") or []))
            hands = b["PlaysLeft"]+b.get("settlements",0)
            if hands >= self.natural_hands:
                self.natural_hands,self.last_hand_coupon = hands,coupons

    @staticmethod
    def card_effects(card):
        from card_model import CARDS
        return CARDS[name(card)]["effects"]

    def budget_value(self, items, cash, s):
        score, margin = super().budget_value(items,cash,s)
        names = {name(c) for c in items}
        hands = self.natural_hands + int("CouponDiscardPlus" in (s.get("coupons") or []))-self.last_hand_coupon
        if "OnePunch" in names:
            score -= .85*max(0,hands-2)
        elif "FirstCharge" in names and hands >= 3:
            score -= .45
        for c in items:
            card = name(c)
            if card=="PopUpCraze" and (cfg(ai_rack(c,0))["InitialMult"]+c.get("PermanentMultBonus",0))<=.001:
                score -= .75
            elif card=="GreenArchive" and self.stage>=7 and not c.get("PermanentMultBonus",0) and not c.get("PendingMultBonus",0):
                if self.stage-self.archive_first_seen.get(identity(c),self.stage)>=2:
                    score -= .35
        return score,margin

    def market(self,s,g,phase):
        rack = [dict(c,**self.growth.get(identity(c),{})) for c in s.get("rack") or []]
        s = dict(s,rack=rack)
        names = {name(c) for c in rack}
        shop = s.get("shop") or {}
        cash = s["cash"]
        section,field,op = ("pack","candidates","pack_take") if phase=="pack" else ("shop","offers","buy_card")
        offers = (s.get(section) or {}).get(field) or []
        direct = {a[1]:a for a in g[op] if len(a)==2}
        if self.pending_card in direct:
            chosen = direct[self.pending_card]
            self.pending_card = None
            return chosen
        self.pending_card = None
        chosen = super().market(s,g,phase)
        if g["select_theme"]:
            if {"WorkingCapital","Tycoon"} <= names and "BigSpender" in names and names & COPIES:
                targets = [a for a in g["select_theme"] if "Consumption" not in str(a) and "Transport" in str(a)]
                if targets:
                    return targets[0]
            return chosen
        protected = COPIES | {"WorkingCapital","Tycoon","RefinedLifestyle"}
        sales = {a[1]:a for a in g["sell_joker"]}
        for c in offers:
            card = name(c)
            if card in names or cash < (c.get("price") or 0):
                continue
            if card=="BigSpender" and 2 in effects(c) and cash>=75:
                eligible = True
            elif card=="FinancialAdvisor":
                eligible = cash>=45 and ("ImportantCustomer" in names or "CouponInterestPlus" in (s.get("coupons") or []))
            elif card=="WelcomeBack":
                eligible = phase=="shop" and shop.get("regular")==0 and cash>=35
            else:
                continue
            if not eligible:
                continue
            if identity(c) in direct:
                return direct[identity(c)]
            if phase=="pack" and not g["pack_take"] and not g["sell_joker"]:
                continue
            replace = [t for t in rack if identity(t) in sales and name(t) not in protected and 10 not in effects(t)]
            if card=="WelcomeBack":
                replace=[t for t in replace if name(t) in ("Consumerism","ImportantCustomer","PopUpCraze","GreenArchive")]
            if replace:
                def lost(t):
                    n=name(t)
                    return (int(n=="ImportantCustomer" and card=="FinancialAdvisor"), int(11 in effects(t) or 13 in effects(t)),
                            self.budget_value(rack,cash,s)[0]-self.budget_value([x for x in rack if identity(x)!=identity(t)],cash+(t.get("sell") or 0),s)[0])
                self.pending_card = identity(c)
                return sales[identity(min(replace,key=lost))]
        if phase=="shop" and chosen[0]=="buy_pack":
            box = next((c for c in shop.get("packs") or [] if identity(c)==chosen[1]),{})
            if "ThemeBox" in name(box) and {"WorkingCapital","Tycoon","BigSpender"}<=names and names & COPIES and len(rack)>=6:
                reduced=g.copy()
                reduced["buy_pack"]=[a for a in g["buy_pack"] if a!=chosen]
                chosen=super().market(s,reduced,phase)
        if phase=="shop" and chosen[0]=="reroll" and shop.get("quote") is not None:
            quote=shop["quote"]; rebate=2*sum(name(source)=="Consumerism" for _,source in abilities([ai_rack(c,i) for i,c in enumerate(rack)]))
            net=max(0,quote-rebate)
            if net and names & {"Tycoon","WorkingCapital"}:
                # Reserve the money bands that feed this rack. A cheap new shelf
                # still has value, especially with permanent reroll growth.
                limit=5 if "WelcomeBack" in names else 3
                if net>limit or cash-net<max(25,50 if "BigSpender" in names else 0):
                    if g["skip_shop"]:
                        return g["skip_shop"][0]
        return chosen

    def choose(self,s,legal):
        if s.get("phase")!="play" or not legal:
            self.closing=None
            return super().choose(s,legal)
        self.remember(s)
        b=s["board"]
        bank,target=b["CurrentBlindScore"],b["BlindTargetScore"]
        finish=("finish",) in legal
        token=(s["act"],s["blind"],bank,b.get("settlements",0))
        if finish and bank>=GOAL and (bank>=LIMIT*.90 or bank+1.15*points(b)>=LIMIT):
            return ("finish",)
        if self.closing and self.closing[0]==token and self.closing[1] in legal:
            action=self.closing[1]
            self.closing=None
            return action
        self.closing=None
        probe=copy(self)
        if getattr(self,"record",None):
            probe.record=(self.record[0],list(self.record[1]))
        chosen=super(Policy,probe).choose(s,legal)
        if chosen[0] in ("settle","finish","move_joker"):
            end = chosen[0]=="finish" and finish
            move = payout_move(s,legal,end)
            if move and (end or b["PlaysLeft"]==1):
                self.closing=(token,("finish",) if end else ("settle",))
                return move
        if chosen[0] in ("finish","settle") and finish and bank>=target and b["PlaysLeft"]>0 and bank<100_000_000 and any(name(c)=="GreenJoker" for c in b["rack"]):
            hand={identity(c):c for c in b["hand"]}
            places=[a for a in legal if a[0]=="place"]
            if places:
                # On an already secured blind a permanent +0.02 can justify
                # releasing a steel. Prefer a clean card and a better layout.
                pile=known_pile(b)
                if pile is not None and bank+points(b)*b["PlaysLeft"]<80_000_000:
                    rank=lambda a:(19 not in effects(hand[a[1]]),7 not in effects(hand[a[1]]),points(trial_after(s,pile,a).s["board"]))
                    return max(places,key=rank)
        if chosen[0] in ("settle","discard","flow","place") and self.stage_at(s)>=20:
            swap=steel_exchange(s,legal)
            if swap:
                if chosen[0]!="place":
                    return swap
                pile=known_pile(b)
                if points(trial_after(s,pile,swap).s["board"]) > 1.06*points(trial_after(s,pile,chosen).s["board"]):
                    return swap
        self.__dict__.update(probe.__dict__)
        return chosen

    @staticmethod
    def stage_at(s):
        return 3*(s["act"]-1)+s["blind"]+1
