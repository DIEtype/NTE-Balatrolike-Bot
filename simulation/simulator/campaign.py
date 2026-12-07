"""Numerical N10 route/shop environment. Random outcomes use an offline scenario seed."""
from copy import deepcopy
import json
from math import floor
from random import Random

from simulator import BUILDINGS,HERE,INT32_MAX,NAMES,SettlementEnv,Unsupported,key
from card_model import CARDS


RULES = json.loads((HERE/"data/campaign_rules.json").read_bytes())
FX = {"Laser":0,"Shiny":1,"Hologram":2,"Recyclable":3,"Glass":4,"Digital":6,"Steel":7,"NegativeFilm":10,"Silver":11,"Galaxy":13,"Energy":15,
      "Nail":16,"Pollution":17,"ShortRental":18,"Debt":19,"GalaxyRetrigger":24}
RANK = ("Common","Rare","Epic","Legendary")
KINDS = ("Small","Big","Boss")
# Frequencies of the newly attached ordinal on 65 first-swap deck changes in the N10 logs.
DISCARD_EFFECTS = {0:6,1:10,2:9,3:11,4:3,6:9,7:4,11:10,15:3}


def canonical(name):
    if name in RULES["cards"]:
        return name
    return next((k for k in RULES["cards"] if k.casefold()==name.casefold()),name)


def price_at(base, discount):
    return max(0, floor(base*(1-discount)+.500000001))


def new_card(name, uid, effects=(), price=None):
    name=canonical(name)
    rule=RULES["cards"][name]
    c=dict(card=name,id=uid,kind=rule["kind"],effects=list(effects),price=price)
    if rule["kind"]=="Joker":
        delta={FX.get(f,f):v for f,v in RULES["delta"]["Joker"].items()}
        c["reference"]=rule["price"]+sum(delta.get(f,0) for f in c["effects"])
        if name=="GreenJoker":
            c.update(PendingXMultBonus=0.,PermanentXMultBonus=0.)
    return c


def actor(c):
    item=dict(CardID=c["card"],InstanceID=c["id"],AttachEffects=c["effects"][:],UpgradeLevel=0,
                BlindUpgradeLevel=0,PermanentCapacityBonus=0,PermanentConversionRateBonus=0)
    if "reference" in c:
        item["ReferenceBuyPrice"]=c["reference"]
    item.update((f,c[f]) for f in ("PendingXMultBonus","PermanentXMultBonus") if f in c)
    return item


def plain_candidates(cells):
    occupied={(c["X"],c["Y"]) if isinstance(c,dict) else tuple(c) for c in cells}
    return sorted({(x+dx,y+dy) for x,y in occupied for dx,dy in ((1,0),(-1,0),(0,1),(0,-1))
                   if 0<=x+dx<7 and 0<=y+dy<7}-occupied)


def reward(cash, act, blind, buildings, rack, coupons, unused_discards, pending_investments=0):
    """End-of-blind income, after the current hand's own payouts, before entering the shop."""
    base=RULES["blinds"][(min(8,act)-1)*3+blind]["clear_reward"]
    # Only the rack owner keeps its edition; copied end-of-blind bodies are separate.
    bodies=[]
    for i,c in enumerate(rack):
        name=c["card"]
        target=i+1 if name=="Blueprint" else 0 if name=="Brainstorm" else i
        if 0<=target<len(rack) and rack[target]["card"] not in ("Blueprint","Brainstorm"):
            bodies.append(rack[target]["card"])
    stalls=sum(b["CardID"]=="Takoyaki" for b in buildings)
    centre=3*sum(b["CardID"]=="InvestCenter" for b in buildings)
    debt=-2*sum(19 in (b.get("AttachEffects",b.get("effects")) or []) for b in buildings)
    delayed=bodies.count("DelayedGratification")*2*unused_discards[1] if unused_discards[0]==0 else 0
    investment=25*pending_investments if blind==2 else 0
    cap=8 if "CouponInterest" in coupons else 5
    consumption={"StreetShop","Konbini","LargeStore","LuxuryHall","InvestCenter"}
    cap+=bodies.count("CommercialBank")*sum(b["CardID"] in consumption for b in buildings)
    interest=cap if "CouponInterestPlus" in coupons else min(cap,max(0,cash+stalls+centre+delayed+investment+debt)//5)
    paid=dict(clear=base,stalls=stalls,debt=debt,delayed=delayed,investment=investment,
              interest=interest*2**bodies.count("ImportantCustomer"))
    if centre:
        paid["investment_centres"]=centre
    return paid


class CampaignEnv:
    def __init__(self, seed=0, *, unlocked=None, state=None):
        self.rng=Random(seed)
        # The full-pool comparison uses all card IDs for direct offers and pack contents.
        self.unlocked=frozenset(RULES["cards"] if unlocked is None else unlocked)
        if state is not None:
            self.s=deepcopy(state)
            return
        self.s=dict(phase="route",act=1,blind=0,cash=10,deck=[],rack=[],coupons=[],base_slots=6,
                    tags=[],double=0,skips=0,hands=0,unused=0,boss_history=[],shop=None,pack=None,
                    board=None,discards=2,used_discards=0,cells=[{"X":x,"Y":y} for x in range(2,5) for y in range(2,5)])
        self.s["deck"]=[new_card(k,self._id()) for k in RULES["initial"]]
        self._preview()

    def observe(self):
        return deepcopy(self.s)

    def fork(self):
        return deepcopy(self)

    def _id(self):
        return f"{self.rng.getrandbits(128):032x}"

    def _weighted(self, weights):
        if not weights or sum(weights.values())<=0:
            raise Unsupported("no eligible weighted outcomes")
        return self.rng.choices(list(weights),weights=list(weights.values()),k=1)[0]

    def _boss(self):
        s=self.s
        eligible={k:v for k,v in RULES["boss"].items() if v["min"]<=s["act"]}
        pool={k:v for k,v in eligible.items() if v["type"] not in s["boss_history"]}
        if not pool:
            pool=eligible
            s["boss_history"]=[]
        return self._weighted({k:v["w"] for k,v in pool.items()})

    def _preview(self):
        pool={k:v["weight"] for k,v in RULES["tags"].items() if v["min"]<=self.s["act"] and v["weight"]>0}
        self.s.update(route_tags=[self._weighted(pool),self._weighted(pool)],boss=self._boss())

    def target(self):
        s=self.s
        rule=RULES["blinds"][(min(s["act"],8)-1)*3+s["blind"]]
        factor=RULES["boss"][s["boss"]]["factor"] if s["blind"]==2 else 1
        return min(INT32_MAX, int(rule["base_target"]*2**max(0,s["act"]-8)*factor))

    def _advance(self):
        s=self.s
        if s["blind"]==2:
            s["boss_history"].append(RULES["boss"][s["boss"]]["type"])
            s["act"]+=1
            s["blind"]=0
            self._preview()
        else:
            s["blind"]+=1
        s.update(phase="route",shop=None,pack=None,board=None)

    def _take_tag(self,name):
        s=self.s
        double=RULES["tags"][name]["double"]!="None" and s["double"]>0
        if double and s["double"]>1:
            raise Unsupported("stacked double tags have no verified resolution order")
        amount=1+int(double)
        s["double"]-=int(double)
        if name=="tag_double":
            s["double"]+=1
        elif name=="tag_economy":
            s["cash"]+=amount*min(30,max(0,s["cash"]))
        elif name in ("tag_speed","tag_handy","tag_garbage"):
            s["cash"]+=amount*{"tag_speed":5*s["skips"],"tag_handy":s["hands"],"tag_garbage":s["unused"]}[name]
        elif name=="tag_boss_reroll":
            # A replaced preview uses one draw in the current boss cycle.
            previous=RULES["boss"].get(s.get("boss"),{}).get("type")
            if previous and previous not in s["boss_history"]:
                s["boss_history"].append(previous)
            s["boss"]=self._boss()
        else:
            s["tags"] += [name]*amount

    def _consume(self, name):
        n=self.s["tags"].count(name)
        self.s["tags"]=[t for t in self.s["tags"] if t!=name]
        return n

    def _hand_size(self, rack=None):
        s=self.s
        cards=(c["CardID"] for c in rack) if rack is not None else (c["card"] for c in s["rack"])
        return max(1,5+s.get("hand_bonus",0)+sum(RULES["coupons"][k]["ExtraHandSize"] for k in s["coupons"])
                   +sum(RULES["cards"].get(k,{}).get("ExtraHandSize",0) for k in cards))

    def _start(self, rack=None):
        s=self.s
        if rack is None:
            rack=[dict(actor(c),SlotIndex=i) for i,c in enumerate(s["rack"])]
        s["hand_bonus"]=2*self._consume("tag_hand_size")
        plays=2+self._consume("tag_extra_hand")+sum(RULES["coupons"][k]["ExtraHands"] for k in s["coupons"])
        if s["blind"]==2 and s["boss"]=="TightDeadline":
            plays=max(1,plays-1)
        limits=[RULES["cards"].get(c["CardID"],{}).get("SettlementLimitPerBlind",0) for c in rack if not c.get("boss_sealed")]
        if any(n>0 for n in limits):
            plays=min([plays]+[n for n in limits if n>0])
        s["discards"]=2+sum(RULES["coupons"][k]["ExtraDiscards"] for k in s["coupons"])
        s["used_discards"]=0
        cards=[actor(c) for c in s["deck"]]
        self.rng.shuffle(cards)
        h=self._hand_size(rack)
        cells=[c if isinstance(c,dict) else dict(X=c[0],Y=c[1]) for c in s["cells"]]
        s["board"]=dict(CurrentPhase=2,CurrentBlindType=s["blind"],CurrentBlindScore=0,BlindTargetScore=self.target(),
                        PlaysLeft=plays,Money=s["cash"],boss=s["boss"] if s["blind"]==2 else None,settlements=0,commercial_income=0,
                        AvailableCells=cells,Plots=[],rack=rack,
                        coupons=list(s["coupons"]),buildings=[],hand=cards[:h],draw=cards[h:])
        if s.get("legacy_half_range"):
            s["board"]["legacy_half_range"] = True
        s["phase"]="play"

    def _card_pool(self,categories,minimum="Common",exclude=(),theme="Max"):
        return {k:v for k,v in RULES["cards"].items() if v["kind"] in categories and k not in exclude
                and (not v["locked"] or k in self.unlocked) and RANK.index(v["rarity"])>=RANK.index(minimum)
                and (theme=="Max" or theme==CARDS[k]["props"].get("JokerType",CARDS[k]["props"].get("BldType")))}

    def _sample_name(self,categories,rarity=None,minimum="Common",exclude=(),theme="Max"):
        choices=self._card_pool(categories,minimum,exclude,theme)
        rarity=rarity or self._weighted({r:RULES["rarities"][r] for r in RANK if any(v["rarity"]==r for v in choices.values())})
        pool=[k for k,v in choices.items() if v["rarity"]==rarity]
        if not pool:
            raise Unsupported(f"no eligible {categories} {rarity} candidates")
        return self.rng.choice(pool)

    def _discount(self):
        return max((RULES["coupons"][c]["ShopDiscount"] for c in self.s["coupons"]),default=0)

    def _plain_quote(self):
        s=self.s
        if len(s["cells"])!=9:
            return None
        return self._plot_quote(3)

    def _plot_quote(self, base):
        s=self.s
        discount=max([0]+[RULES["coupons"][k]["ShopDiscount"] for k in s["coupons"] if RULES["coupons"][k]["bDiscountPlots"]])
        return price_at(max(0,base-s["shop"].get("land_discount",0)),discount)

    def _offer(self,kind,rarity=None):
        k=self._sample_name([kind],rarity)
        chance=max([.1]+[RULES["coupons"][c]["ShopAttachChance"] for c in self.s["coupons"]])
        fx=[]
        if kind in RULES["attach"] and self.rng.random()<chance:
            fx.append(self._weighted(RULES["attach"][kind]))
        if kind=="Building" and self.rng.random()<RULES["defaults"]["BuildingNegativeAttachChance"]:
            fx.append(self.rng.choice(RULES["negative"]))
        price=RULES["cards"][k]["price"]+sum(RULES["delta"].get(kind,{}).get(f,0) for f in fx)
        card=new_card(k,self._id(),[FX.get(f,f) for f in fx],price_at(price,self._discount()))
        return dict(card,base_price=price)

    def _extra_offer(self,epic):
        if not epic:
            return self._offer(self._weighted(RULES["categories"]))
        name=self._sample_name(["Building","Joker"],rarity="Epic")
        return self._offer(RULES["cards"][name]["kind"],"Epic")

    def _direct(self):
        fixed=RULES["fixed"]
        offers=[self._offer(fixed[str(i)] if str(i) in fixed else self._weighted(RULES["categories"]))
                for i in range(RULES["count"])]
        for coupon in self.s["coupons"]:
            rule=RULES["coupons"][coupon]
            offers.extend(self._extra_offer(False) for _ in range(rule["ExtraShopCardSlots"]))
            offers.extend(self._extra_offer(True) for _ in range(rule["ExtraEpicCardSlots"]))
        return offers

    def _open_shop(self):
        s=self.s
        eligible=[k for k,r in RULES["coupons"].items() if k not in s["coupons"] and
                  r["PrerequisiteCouponID"] in ("None",*s["coupons"])]
        self.rng.shuffle(eligible)
        coupons=[dict(id=self._id(),card=k,price=RULES["coupons"][k]["Cost"]) for k in eligible[:1+self._consume("tag_voucher")]]
        packs=[]
        # Deduplicated N10 shelves first showed boxes in act 3. Each shop showed two distinct offers.
        stage="act1_2" if s["act"]<3 else "act3_plus"
        shelf=RULES["pack_shelf_counts"][stage].copy()
        for _ in range(2):
            rarity=self._weighted(RULES["pack_weights"])
            k=self._weighted({k:weight for k,weight in shelf.items() if RULES["packs"][k]["rarity"]==rarity})
            del shelf[k]
            cost=RULES["packs"][k]["price"]
            packs.append(dict(id=self._id(),card=k,base_price=cost,price=price_at(cost,self._discount())))
        direct=self._direct()
        for tag in list(s["tags"]):
            if tag in ("tag_foil","tag_holographic","tag_polychrome","tag_negative"):
                opts=[c for c in direct if c["kind"]=="Joker" or tag in ("tag_foil","tag_holographic") and c["kind"]=="Building"]
                if opts:
                    c=self.rng.choice(opts)
                    fx={"tag_foil":11,"tag_holographic":2,"tag_polychrome":13,"tag_negative":10}[tag]
                    if fx not in c["effects"]:
                        c["effects"].append(fx)
                    c.update(price=0,base_price=0)
            elif tag in ("tag_uncommon","tag_rare"):
                c=self._offer("Joker","Rare" if tag=="tag_uncommon" else "Epic")
                c["base_price"]=0 if tag=="tag_uncommon" else c["base_price"]/2
                c["price"]=price_at(c["base_price"],self._discount())
                direct.append(c)
            elif tag=="tag_coupon":
                for c in direct+packs:
                    c["base_price"]/=2
                    c["price"]=price_at(c["base_price"],self._discount())
            else:
                continue
            s["tags"].remove(tag)
        d6=self._consume("tag_d6")
        land=3*self._consume("tag_land_grant")
        free=int(any(c["card"]=="ComparisonShopper" for c in s["rack"]))
        regular=0 if d6 or "CouponRerollPlus" in s["coupons"] else 3 if "CouponReroll" in s["coupons"] else 5
        s["shop"]=dict(offers=direct,packs=packs,coupons=coupons,spent=0,quote=0 if free else regular,
                       regular=regular,free=free,land_discount=land)
        s["phase"]="shop"
        n=self._consume("tag_spectralpack")
        if n:
            s["queued_packs"]=["PackPhantomStandard"]*(n-1)
            self._open_pack("PackPhantomStandard")

    def _room(self,c):
        return c["kind"]!="Joker" or 10 in c["effects"] or sum(10 not in j["effects"] for j in self.s["rack"])<self.s["base_slots"]

    def _buyable(self,c):
        return self._room(c) and self.s["cash"]>=c["price"]

    def _gain(self,c):
        item=deepcopy(c)
        if item["kind"]=="Phantom":
            raise Unsupported("phantom choice requires its target/effect")
        if item["kind"]=="Joker":
            if item.get("sell") is None:
                cost=item.get("price")
                if cost is None:
                    effects={v:k for k,v in FX.items()}
                    cost=RULES["cards"][item["card"]]["price"]+sum(
                        RULES["delta"]["Joker"].get(effects.get(f,f),0) for f in item["effects"])
                item["sell"]=max(1,int(cost//2))
            self.s["rack"].append(item)
        else:
            self.s["deck"].append(item)

    def _open_pack(self,k):
        rule=RULES["packs"][k]
        if rule["source"]=="ThemeBox":
            themes=[]
            for child_id in rule["children"]:
                child=RULES["packs"][child_id]
                pool=self._card_pool(child["categories"],child["min"],theme=child["theme"])
                if len(pool)>=child["n"]:
                    themes.append(child_id)
            if len(themes)<rule["n"]:
                raise Unsupported(f"{k} has fewer than {rule['n']} eligible themes")
            self.s.update(phase="pack",pack=dict(config=k,left=1,candidates=[],themes=self.rng.sample(themes,rule["n"])))
            return
        candidates=[]
        for _ in range(rule["n"]):
            name=self._sample_name(rule["categories"],minimum=rule["min"],exclude=[c["card"] for c in candidates],
                                   theme=rule["theme"])
            effects=[]
            if RULES["cards"][name]["kind"]=="Joker":
                # Empirical scenario weights from 42 distinct visible strategy-pack candidates.
                effect=self._weighted({None:35,11:3,13:1,10:1,24:1,2:1})
                if effect is not None:
                    effects.append(effect)
            candidates.append(new_card(name,self._id(),effects))
        self.s.update(phase="pack",pack=dict(config=k,left=rule["pick"],candidates=candidates))

    def _close_pack(self):
        self.s.update(phase="shop",pack=None)
        if self.s.get("queued_packs"):
            self._open_pack(self.s["queued_packs"].pop(0))

    def _coupon(self,c):
        s=self.s
        k=c["card"]
        s["coupons"].append(k)
        sh=s["shop"]
        if k in ("CouponDiscount","CouponDiscountPlus"):
            for item in sh["offers"]+sh["packs"]:
                if "base_price" not in item:
                    raise Unsupported("undiscounted quote missing")
                item["price"]=price_at(item["base_price"],self._discount())
        if k in ("CouponReroll","CouponRerollPlus"):
            sh["regular"]=0 if k=="CouponRerollPlus" else max(0,sh["regular"]-2)
            sh["quote"]=0 if sh["free"] else sh["regular"]+sh["spent"]
        if k in ("CouponSlot","CouponSlotPlus"):
            sh["offers"].append(self._extra_offer(k=="CouponSlotPlus"))

    def legal_actions(self):
        s=self.s
        phase=s["phase"]
        if phase=="route":
            return [("start",)]+([("skip",)] if s["blind"]<2 else [])
        if phase=="reward":
            return [("open_shop",)]
        if phase=="play":
            board=s["board"]
            actions=SettlementEnv(board).legal_actions()
            fee=10 if board["boss"]=="DisposalFee" else 0
            if s["discards"]>0 and s["cash"]>=fee:
                actions.extend(("discard",c["InstanceID"]) for c in board["hand"]
                               if s["used_discards"] or len(c["AttachEffects"])<=1 or c["CardID"]=="FlowMid")
            return actions
        if phase=="pack":
            return ([("pack_skip",)]+[("pack_take",c["id"]) for c in s["pack"]["candidates"] if self._room(c) and c["kind"]!="Phantom"]
                    +[("select_theme",child) for child in s["pack"].get("themes",[])]
                    +[("sell_joker",c["id"]) for c in s["rack"] if type(c.get("sell")) is int])
        if phase!="shop":
            return []
        sh=s["shop"]
        plot=self._plain_quote()
        return ([("skip_shop",)]+([("reroll",)] if s["cash"]>=sh["quote"] else [])
                +([("buy_plain_plot",x,y) for x,y in plain_candidates(s["cells"])] if plot is not None and s["cash"]>=plot else [])
                +[("buy_card",c["id"]) for c in sh["offers"] if self._buyable(c)]
                +[("buy_pack",c["id"]) for c in sh["packs"] if s["cash"]>=c["price"]]
                +[("buy_coupon",c["id"]) for c in sh["coupons"] if s["cash"]>=c["price"] and c["card"] not in s["coupons"]]
                +[("sell_joker",c["id"]) for c in s["rack"] if type(c.get("sell")) is int])

    def _discard(self,uid):
        s=self.s
        board=s["board"]
        hand=board["hand"]
        card=next(c for c in hand if c["InstanceID"]==uid)
        hand.remove(card)
        effect=None
        if not s["used_discards"] and key(card["CardID"]) in BUILDINGS:
            effect=self._weighted(DISCARD_EFFECTS)
            owned=next(c for c in s["deck"] if c["id"]==uid)
            owned["effects"]=[effect]
        fee=10 if board["boss"]=="DisposalFee" else 0
        income=sum(b["CardID"]=="StreetShop" for b in board["buildings"])
        if "commercial_income" in board:
            board["commercial_income"]+=income
        for b in board["buildings"]:
            if b["CardID"]=="LoanCenter":
                b["OwnFlow"]+=15
                b["RoundMultBonus"]+=.2
        for j in board["rack"]:
            if j["CardID"]=="GreenJoker":
                j["PendingXMultBonus"]-=.02
        s["cash"]+=income-fee
        board["Money"]=s["cash"]
        if s["used_discards"] or not any(c["card"]=="TurnoverSpecialist" for c in s["rack"]):
            s["discards"]-=1
        s["used_discards"]+=1
        n=3 if board["boss"]=="FixedSupply" else min(max(0,self._hand_size()-len(hand)),1)
        hand.extend(board["draw"][:n])
        del board["draw"][:n]
        return 0,dict(discarded=uid,added_effect=effect,street_shop_income=income,fee=fee)

    def _play(self,action):
        s=self.s
        if action[0]=="discard":
            return self._discard(action[1])
        old=s["board"]
        board,points,_,info=SettlementEnv(old).step(action)
        s["board"]=board
        for stored,j in zip(s["rack"],board["rack"]):
            if j["CardID"]=="GreenJoker":
                stored.update((f,j[f]) for f in ("PermanentXMultBonus","PendingXMultBonus"))
        if action[0]=="settle":
            if info["building_income"] is None:
                raise Unsupported("unmodeled in-blind cash")
            s["cash"]+=info["building_income"]
            s["hands"]+=1
            # Carry only static states whose post-settlement effects the scorer implements.
            resumable=(board["PlaysLeft"]>0 and all(not (set(c["AttachEffects"])-{0,1,2,7,10,11,16})
                       and c["CardID"] in {*NAMES,"FlowMid"} for c in old["buildings"]+old["hand"]+old["draw"])
                       and old["boss"] in (None,"BusinessTax","RelocationBan","FixedSupply","HeightLimit",
                                           "CongestionPenalty","TightDeadline","DisposalFee"))
            if resumable:
                board["hand"]=deepcopy(old["hand"])
                n=max(0,self._hand_size()-len(board["hand"]))
                if old["boss"]=="FixedSupply":
                    n=3
                board["hand"]+=deepcopy(old["draw"][:n])
                board["draw"]=deepcopy(old["draw"][n:])
                for b,prior,part in zip(board["buildings"],old["buildings"],info["buildings"]):
                    b["OwnFlow"]=0
                    b["SettlementCountThisRound"]=prior.get("SettlementCountThisRound",0)+part["triggers"]
                board.update(CurrentPhase=2,Money=s["cash"])
                info.update(end="playing",card_transition_modeled=True)
        if info.get("end")=="cleared":
            paid=reward(s["cash"],s["act"],s["blind"],old["buildings"],s["rack"],s["coupons"],
                        (s["used_discards"],s["discards"]),self._consume("tag_investment") if s["blind"]==2 else 0)
            s["cash"]+=sum(paid.values())
            s["unused"]+=s["discards"]
            s["phase"]="reward"
            info["payout"]=paid
        elif info.get("end")=="failed":
            s["phase"]="failed"
        elif info.get("end")=="end_of_modeled_horizon":
            s["phase"]="horizon"
        return points,info

    def is_legal_action(self,action):
        return action in self.legal_actions()

    def step(self,action):
        """Commit both state and random stream only if the entire transition succeeds."""
        action=tuple(action)
        if not self.is_legal_action(action):
            raise ValueError(f"illegal action {action}")
        trial=self.fork()
        points,info=trial._apply(action)
        self.s,self.rng=trial.s,trial.rng
        return self.observe(),points,self.s["phase"] in ("failed","horizon"),info

    def _apply(self,action):
        op=action[0]
        s=self.s
        if s["phase"]=="play":
            return self._play(action)
        if op=="start":
            self._start()
        elif op=="skip":
            s["skips"]+=1
            self._take_tag(s["route_tags"][s["blind"]])
            self._advance()
        elif op=="open_shop":
            self._open_shop()
        elif op=="skip_shop":
            self._advance()
        elif op=="buy_plain_plot":
            s["cash"]-=self._plain_quote()
            s["cells"].append(dict(X=action[1],Y=action[2]))
        elif op=="reroll":
            sh=s["shop"]
            s["cash"]-=sh["quote"]
            s["cash"]+=2*sum(c["card"]=="Consumerism" for c in s["rack"])
            sh["spent"]+=1
            sh["free"]=max(0,sh["free"]-1)
            sh["quote"]=0 if sh["free"] else sh["regular"]+sh["spent"]
            sh["offers"]=self._direct()
        elif op in ("buy_card","buy_coupon","buy_pack"):
            rows=s["shop"][{"buy_card":"offers","buy_pack":"packs","buy_coupon":"coupons"}[op]]
            item=next(c for c in rows if c["id"]==action[1])
            s["cash"]-=item["price"]
            if op=="buy_coupon":
                self._coupon(item)
            else:
                rows.remove(item)
                if op=="buy_card":
                    rebate=sum(c["card"]=="Consumerism" for c in s["rack"])
                    self._gain(item)
                    s["cash"]+=rebate
                else:
                    self._open_pack(item["card"])
        elif op=="sell_joker":
            item=next(c for c in s["rack"] if c["id"]==action[1])
            s["rack"].remove(item)
            s["cash"]+=item["sell"]
        elif op=="select_theme":
            box=s["pack"]["config"]
            self._open_pack(action[1])
            s["pack"]["box"]=box
        elif op=="pack_take":
            pack=s["pack"]
            item=next(c for c in pack["candidates"] if c["id"]==action[1])
            self._gain(item)
            pack["candidates"].remove(item)
            pack["left"]-=1
            if not pack["left"]:
                self._close_pack()
        elif op=="pack_skip":
            self._close_pack()
        return 0,{"phase":s["phase"]}
