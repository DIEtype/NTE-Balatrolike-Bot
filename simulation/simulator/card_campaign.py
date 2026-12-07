"""Opt-in, seeded campaign branch for studying card interactions across turns."""
from copy import copy, deepcopy
from collections import Counter
from itertools import combinations

from campaign import CampaignEnv, DISCARD_EFFECTS, RULES, actor, new_card
from card_model import (BLIND_DEBUFFS, CARDS, NEGATIVE, abilities, area, blind_effect, building_fx, cfg,
                        fx, kind, name, plot_cells, restore_seal, sell_value, themes)
from card_events import draw, resolve, settlement, temporary
from simulator import INT32_MAX, blind_score_after
import card_phantoms as phantom
from planner import border

GROWTH = ("PermanentChipsBonus","PermanentMultBonus","PermanentXMultBonus","PendingChipsBonus","PendingMultBonus","PendingXMultBonus")


def object_card(c):
    a = actor(c)
    a.update({k:c[k] for k in (*GROWTH,"sell","UpgradeLevel") if k in c})
    return a


def placements(card, free, others):
    footprints = [(area(other),9 in fx(other)) for other in others]
    orientations = [(card,())]
    if cfg(card)["BuildWidth"]!=cfg(card)["BuildHeight"]:
        turned = not card.get("bPlacementRotated",False)
        orientations.append((dict(card,bPlacementRotated=turned),(turned,)))
    for candidate, orientation in orientations:
        for x,y in sorted(free):
            cells = area(candidate,x,y)
            if cells<=free and not any((isolated or 9 in fx(card)) and border(cells)&other for other,isolated in footprints):
                yield (x,y,*orientation)


class CardCampaign(CampaignEnv):
    def __init__(self, seed=0, *, unlocked=None, state=None):
        super().__init__(seed,unlocked=unlocked,state=state)
        if state is None:
            self.s["total_score"] = 0
        elif self.s.get("board") and self.s["phase"]=="play":
            restore_seal(self.s["board"])

    def market_board(self):
        return dict(buildings=[],rack=[object_card(c) for c in self.s["rack"]],hand=[],draw=[],settlements=0,
                    Money=self.s["cash"],PlaysLeft=1,AvailableCells=self.s["cells"],permanent=[object_card(c) for c in self.s["deck"]])

    def sync(self,b):
        cards = {c["id"]:c for c in self.s["rack"]}
        for obj in b["rack"]:
            cards[obj["InstanceID"]].update({k:obj[k] for k in GROWTH if k in obj})
        self.s["cash"] = b["Money"]

    def market_event(self,trigger,**event):
        b = self.market_board()
        resolve(b,trigger,self.rng,event=event)
        self.sync(b)

    def _hand_size(self, rack=None):
        if rack is None:
            rack = self.s["board"]["rack"] if self.s["phase"]=="play" else [object_card(c) for c in self.s["rack"]]
        return max(1,5+self.s.get("hand_bonus",0)+sum(RULES["coupons"][k]["ExtraHandSize"] for k in self.s["coupons"])
                   +sum(cfg(src)["ExtraHandSize"] for _,src in abilities(rack)))

    def _start(self):
        rack = self.s["rack"]
        boss = self.s["boss"] if self.s["blind"]==2 else None
        sealed = self.rng.choice(rack)["id"] if boss=="LicenseInspection" and rack else None
        for item in rack[:]:
            if item not in rack or item["id"]==sealed:
                continue
            factor = CARDS[item["card"]]["props"]["BlindStartConsumeRightSellValueMult"]
            idx = rack.index(item)+1
            if factor and idx<len(rack) and 14 not in rack[idx]["effects"]:
                target = rack.pop(idx)
                item["PermanentMultBonus"] = item.get("PermanentMultBonus",0)+factor*sell_value(object_card(target))
        slots = [dict(object_card(c),SlotIndex=i) for i,c in enumerate(rack)]
        for c in slots:
            if c["InstanceID"]==sealed:
                c["boss_sealed"] = True
        super()._start(slots)
        s,b = self.s,self.s["board"]
        b["Plots"] = deepcopy(s.get("plots", []))
        if sealed is not None:
            b["SealedJokerID"] = sealed
        if boss=="MunicipalRepairs":
            locked = {(c["X"],c["Y"]) for c in s.get("locked_cells",[])}
            locked.update((p["GridX"],p["GridY"]) for p in b["Plots"] if p.get("bIsLocked"))
            candidates = sorted({(c["X"],c["Y"]) for c in b["AvailableCells"]}-locked)
            b["BossBlockedCells"] = [dict(X=x,Y=y) for x,y in self.rng.sample(candidates,min(4,len(candidates)))]
        owned = {c["id"]:c for c in s["deck"]}
        for obj in b["hand"]+b["draw"]:
            obj.update(object_card(owned[obj["InstanceID"]]))
        b["permanent"] = [object_card(c) for c in s["deck"]]
        if boss=="SectorDebt":
            counts = Counter(cfg(c)["BldType"] for c in b["permanent"] if kind(c)=="Building")
            if counts:
                b["debt_theme"] = self.rng.choice(sorted(k for k,v in counts.items() if v==max(counts.values())))
        s["discards"] += sum(cfg(src)["ExtraDiscardsPerBlind"] for _,src in abilities(b["rack"]))
        for owner,src in abilities(b["rack"]):
            p = cfg(src)
            if p["SettlementLimitPerBlind"]:
                b["PlaysLeft"] = min(b["PlaysLeft"],p["SettlementLimitPerBlind"])
            if p["BlindRandomThemePool"]:
                owner["theme"] = self.rng.choice(p["BlindRandomThemePool"])
        b.update(DiscardsLeft=s["discards"],DiscardActions=0,PlacedBuildings=0,DemolishedNonTrafficCells=0,
                 EffectCardsUsedSinceSettlement=0,used_empower=False)

    def _gain(self,c):
        if c["kind"]=="Phantom":
            phantom.apply(self,c["card"],self.pending_targets)
            self.s.pop("phantom_candidate_ids",None)
            return
        super()._gain(c)
        if c["kind"]=="Building":
            self.market_event("OnBuildingAdded",themes=themes(object_card(c)))

    def legal_actions(self, include_multi=True):
        s = self.s
        if s["phase"]=="play":
            actions = self.play_actions()
            if include_multi:
                ids = [a[1] for a in actions if a[0]=="discard"]
                for size in range(2,len(ids)+1):
                    actions.extend(("discard", *group) for group in combinations(ids,size))
            return actions + self.rack_moves()
        # Borrowing applies to purchase quotes, never to the balance used to evaluate a listener.
        if s["phase"]=="shop":
            allowed = max((cfg(src)["DebtLimit"] for _,src in abilities(self.market_board()["rack"])),default=0)
            view = copy(self)
            view.s = dict(s,cash=s["cash"]+allowed)
            actions = CampaignEnv.legal_actions(view)
        else:
            actions = super().legal_actions()
        if s["phase"] not in ("shop","pack"):
            return actions + self.rack_moves() if s["phase"]=="route" else actions
        protected = {c["id"] for c in s["rack"] if 14 in c["effects"]}
        blocked = {(c["X"],c["Y"]) for c in s.get("locked_cells",[])}
        actions = [a for a in actions if not (a[0]=="sell_joker" and a[1] in protected
                                               or a[0]=="buy_plain_plot" and a[1:] in blocked)]
        pack = s["phase"]=="pack"
        if not pack:
            blocked.update((p["GridX"],p["GridY"]) for p in s.get("plots",[])
                           if p.get("bIsLocked") and "GridX" in p and "GridY" in p)
            occupied = plot_cells(s.get("plots"), (1,2,3,"Riverside","HighValue","Monument","Park"))
            if view.s["cash"]>=self._high_value_quote()>=0:
                unavailable = occupied | blocked
                actions.extend(("buy_high_value_plot",c["X"],c["Y"]) for c in s["cells"]
                               if (c["X"],c["Y"]) not in unavailable)
            actions.extend(self.rack_moves())
        for c in (s["pack"]["candidates"] if pack else s["shop"]["offers"]):
            if c["kind"]!="Phantom":
                continue
            base = ("pack_take" if pack else "buy_card",c["id"])
            if not pack:
                if base not in actions:
                    continue
                actions.remove(base)
            actions.extend(base+ids for ids in phantom.targets(self,c["card"]))
        return actions

    def _high_value_quote(self):
        return self.s["shop"].get("high_value_quote", self._plot_quote(5))

    def rack_moves(self):
        rack = self.s["rack"]
        return [("move_joker", c["id"], i) for j,c in enumerate(rack) for i in range(len(rack)) if i!=j]

    def is_legal_action(self,action):
        if self.s["phase"]=="play" and action[:1]==("discard",) and len(action)>2:
            ids = action[1:]
            available = {a[1] for a in self.play_actions() if a[0]=="discard"}
            return len(set(ids))==len(ids) and available.issuperset(ids)
        if self.s["phase"]=="play" and action[:1] in (("place",),("move_building",)) and len(action)==5:
            if type(action[4]) is not bool:
                return False
            zone = "hand" if action[0]=="place" else "buildings"
            card = next((c for c in self.s["board"][zone] if c["InstanceID"]==action[1]),None)
            if card and bool(card.get("bPlacementRotated"))==action[4]:
                action = action[:4]
        return action in self.legal_actions(include_multi=False)

    def play_actions(self):
        b = self.s["board"]
        occupied = set().union(*(area(c) for c in b["buildings"]))
        land = {(c["X"],c["Y"]) for c in b["AvailableCells"]}
        land -= {(c["X"],c["Y"]) for c in b.get("BossBlockedCells",[])+self.s.get("locked_cells",[])}
        land -= {(p["GridX"],p["GridY"]) for p in b.get("Plots",[]) if p.get("bIsLocked")}
        free = land-occupied
        result = [("settle",)] if b["PlaysLeft"]>0 else []
        if b["CurrentBlindScore"]>=b["BlindTargetScore"]:
            result.append(("finish",))
        nature_upgrade = any(cfg(src)["bAllowNatureUpgrade"] for _,src in abilities(b["rack"]))
        for c in b["hand"]:
            uid = c["InstanceID"]
            if self.s["discards"]>0 and 5 not in fx(c) and (b["boss"]!="DisposalFee" or self.s["cash"]>=10):
                result.append(("discard",uid))
            if kind(c)=="Building":
                result.extend(("place",uid,*pos) for pos in placements(c,free,b["buildings"]))
                continue
            if kind(c)!="Empower":
                continue
            typ = cfg(c)["EmpowerType"]
            for dest in b["buildings"]:
                ok = (typ.startswith("Traffic") and cfg(dest)["BaseCapacity"]>0
                      or typ=="Demolish" and 16 not in building_fx(b,dest)
                      or typ=="Renovate" and (nature_upgrade or "Nature" not in themes(dest)) and
                      dest.get("BlindUpgradeLevel",0)+dest.get("UpgradeLevel",0)<len(cfg(dest)["UpgradeCapacities"]))
                if ok:
                    result.append(("flow" if typ.startswith("Traffic") else "use",uid,dest["InstanceID"]))
            if typ=="RandomTraffic" and any(cfg(d)["BaseCapacity"]>0 for d in b["buildings"]):
                result.append(("use",uid))
        for c in b["buildings"]:
            if 16 in building_fx(b,c) or c.get("bRecallLockedByEffect"):
                continue
            others = [d for d in b["buildings"] if d is not c]
            available = free | (area(c)&land)
            result.extend(("move_building",c["InstanceID"],*pos) for pos in placements(c,available,others)
                          if pos!=(c["GridX"],c["GridY"]))
        return result

    def _apply(self,action):
        op = action[0]
        s = self.s
        if op=="move_joker":
            uid, slot = action[1:]
            rack = s["rack"]
            rack.insert(slot, rack.pop(next(i for i,c in enumerate(rack) if c["id"]==uid)))
            if s["phase"]=="play":
                board_cards = {c["InstanceID"]:c for c in s["board"]["rack"]}
                s["board"]["rack"] = [board_cards[c["id"]] for c in rack]
                for i,c in enumerate(s["board"]["rack"]):
                    c["SlotIndex"] = i
            return 0,dict(phase=s["phase"])
        if self.s["phase"]=="play":
            return self._play(action)
        if op=="buy_high_value_plot":
            s["cash"] -= self._high_value_quote()
            s.setdefault("plots",[]).append(dict(GridX=action[1],GridY=action[2],PlotType=2,bPlayerPurchased=True))
            return 0,dict(phase=s["phase"])
        if op=="skip_shop":
            for c in s["rack"]:
                if c["card"]=="WelcomeBack":
                    c["PermanentMultBonus"] = c.get("PermanentMultBonus",0)+c.get("PendingMultBonus",0)
                    c["PendingMultBonus"] = 0
        if op in ("buy_card","reroll"):
            # Run on the old rack; base market code already credits ordinary Consumerism.
            before = self.market_board()
            trigger = "OnPurchase" if op=="buy_card" else "OnShopRerolled"
            resolve(before,trigger,self.rng)
            base_rebate = sum(c["card"]=="Consumerism" for c in self.s["rack"])*(1 if op=="buy_card" else 2)
            before["Money"] -= base_rebate
            self.sync(before)
        self.pending_targets = action[2:]
        points,info = super()._apply(action)
        self.pending_targets = ()
        if op=="open_shop":
            free = sum(cfg(src)["bFirstShopRerollFree"] for _,src in abilities(self.market_board()["rack"]))
            if free:
                self.s["shop"].update(free=1,quote=0)
        return points,info

    def place(self,b,c,x,y):
        c.update(GridX=x,GridY=y,OwnFlow=0,SettlementCountThisRound=0,SettlementRoundsOnBoard=0)
        b["buildings"].append(c)
        b["PlacedBuildings"] += 1
        if name(c)=="DeskGame":
            draw(b,1)
        if name(c)=="LittleGreen":
            adjacent = [d for d in b["buildings"] if building_fx(b,d)&NEGATIVE and area(d)&border(area(c))]
            if adjacent:
                d = self.rng.choice(adjacent)
                if blind_effect(b,d) is not None:
                    d.setdefault("BlindCleansedBossDebuffs",[]).append(BLIND_DEBUFFS[b["boss"]][0])
                d["AttachEffects"] = [f for f in d["AttachEffects"] if f not in NEGATIVE]
                d["BlindCleanseCapacityBonus"] = d.get("BlindCleanseCapacityBonus",0)+10
        for owner,src in abilities(b["rack"]):
            if owner.get("theme") in themes(c):
                b["Money"] += cfg(src)["BlindThemePlacementMoney"]
        resolve(b,"OnPlaced",self.rng,event={"themes":themes(c)})

    def discard(self,b,cards):
        s = self.s
        was_first = not s["used_discards"]
        effect = None
        c = cards[0]
        if was_first and len(cards)==1 and kind(c)=="Building":
            owned = next((d for d in s["deck"] if d["id"]==c["InstanceID"]),None)
            if owned:
                effect = self._weighted(DISCARD_EFFECTS)
                owned["effects"] = [effect]
                b["permanent"] = [object_card(d) for d in s["deck"]]
        income = sum(name(d)=="StreetShop" for d in b["buildings"])
        b["Money"] += income - 10*(b["boss"]=="DisposalFee")
        b["commercial_income"] += income
        for d in b["buildings"]:
            if name(d)=="LoanCenter":
                d["OwnFlow"] += 15*len(cards)
                d["RoundMultBonus"] = d.get("RoundMultBonus",0)+.2*len(cards)
        for owner,src in abilities(b["rack"]):
            b["Money"] += cfg(src)["BlindThemeDiscardMoney"] * sum(owner.get("theme") in themes(card) for card in cards)
        if not (was_first and any(cfg(src)["bFirstDiscardFree"] for _,src in abilities(b["rack"]))):
            s["discards"] -= 1
        s["used_discards"] += 1
        b.update(DiscardsLeft=s["discards"],DiscardActions=s["used_discards"])
        count = 3 if b["boss"]=="FixedSupply" else min(max(0,self._hand_size()-len(b["hand"])),len(cards))
        draw(b,count)
        resolve(b,"OnDiscard",self.rng,event={"amount":len(cards),"themes":set().union(*(themes(x) for x in cards))})
        return dict(added_effect=effect,discarded=c["InstanceID"] if len(cards)==1 else [x["InstanceID"] for x in cards])

    def empower(self,b,c,d):
        p = cfg(c)
        typ, amount = p["EmpowerType"],p["EmpowerAmount"]
        if typ.startswith("Traffic"):
            d["OwnFlow"] += amount
            for _,src in abilities(b["rack"]):
                ability = cfg(src)
                if typ in ability["EmpowerAdjacentFlowTypes"]:
                    for neighbor in b["buildings"]:
                        if cfg(neighbor)["BaseCapacity"] and area(neighbor)&border(area(d)):
                            neighbor["OwnFlow"] += ability["EmpowerAdjacentFlow"]
        elif typ=="Renovate":
            d["BlindUpgradeLevel"] = d.get("BlindUpgradeLevel",0)+1
        elif typ=="Demolish":
            b["buildings"].remove(d)
            if "Transport" not in themes(d):
                b["DemolishedNonTrafficCells"] += len(area(d))
            resolve(b,"OnBuildingDemolished",self.rng,event={"themes":themes(d)})
        elif typ=="RandomTraffic":
            recipients = [v for v in b["buildings"] if cfg(v)["BaseCapacity"]]
            for target in self.rng.choices(recipients,k=amount):
                target["OwnFlow"] += 1
        else:
            raise ValueError(typ)
        if not b["used_empower"] and 22 not in fx(c):
            for _,src in abilities(b["rack"]):
                if cfg(src)["bCopyFirstEffectCard"]:
                    clone = dict(deepcopy(c),InstanceID=self._id())
                    b["draw"].append(clone)
                    self.rng.shuffle(b["draw"])
            b["used_empower"] = True
        b["EffectCardsUsedSinceSettlement"] += 1
        resolve(b,"OnEmpowerUsed",self.rng,event={"empower":typ})

    def cleared(self,b):
        s = self.s
        base = RULES["blinds"][(min(8,s["act"])-1)*3+s["blind"]]["clear_reward"]
        starting = b["Money"]
        investment = 25*self._consume("tag_investment") if s["blind"]==2 else 0
        b["Money"] += investment+sum((1 if name(c)=="Takoyaki" else 3 if name(c)=="InvestCenter" else 0)-2*(19 in building_fx(b,c)) for c in b["buildings"])
        resolve(b,"OnBlindCleared",self.rng)
        limit = 8 if "CouponInterest" in s["coupons"] else 5
        mult = 1
        for _,src in abilities(b["rack"]):
            p = cfg(src)
            limit += p["InterestCapPerCommercialBuilding"]*sum("Consumption" in themes(v) for v in b["buildings"])
            mult *= p["InterestMultiplier"]
        interest = int(mult*(limit if "CouponInterestPlus" in s["coupons"] else min(limit,max(0,b["Money"])//5)))
        b["Money"] += interest+base
        resolve(b,"OnInterestReceived",self.rng,event={"amount":interest})
        s["unused"] += s["discards"]
        s["total_score"] = min(INT32_MAX, s.get("total_score",0)+b["CurrentBlindScore"])
        s["phase"] = "reward"
        return dict(clear=base,interest=interest,other=b["Money"]-starting-interest-base)

    def _play(self,action):
        s,b = self.s,self.s["board"]
        op = action[0]
        info,points = {},0
        if op=="discard":
            ids = set(action[1:])
            cards = [c for c in b["hand"] if c["InstanceID"] in ids]
            b["hand"][:] = [c for c in b["hand"] if c["InstanceID"] not in ids]
            info = self.discard(b,cards)
        elif op=="move_building":
            c = next(d for d in b["buildings"] if d["InstanceID"]==action[1])
            c.update(GridX=action[2],GridY=action[3])
            if len(action)==5:
                c["bPlacementRotated"] = action[4]
        elif op in ("place","use","flow"):
            c = next(c for c in b["hand"] if c["InstanceID"]==action[1])
            b["hand"].remove(c)
            if op=="place":
                if len(action)==5:
                    c["bPlacementRotated"] = action[4]
                self.place(b,c,action[2],action[3])
            else:
                d = next((d for d in b["buildings"] if len(action)>2 and d["InstanceID"]==action[2]),None)
                self.empower(b,c,d)
        if op=="settle":
            score_steps = []
            info = settlement(b,self.rng,score_steps=score_steps)
            info["score_steps"] = score_steps
            points = info["score"]
            b["CurrentBlindScore"] = blind_score_after(b["CurrentBlindScore"], points)
            b["PlaysLeft"] -= 1
            b["settlements"] += 1
            s["hands"] += 1
            removed = set(info["removed_from_deck"])
            if removed:
                s["deck"][:] = [c for c in s["deck"] if c["id"] not in removed]
                b["permanent"] = [object_card(c) for c in s["deck"]]
            if b["PlaysLeft"]>0:
                n = max(0,self._hand_size()-len(b["hand"]))
                draw(b,3 if b["boss"]=="FixedSupply" else n)
        if op=="finish" or op=="settle" and b["PlaysLeft"]==0:
            won = b["CurrentBlindScore"]>=b["BlindTargetScore"]
            if not won:
                for owner,src in abilities(b["rack"]):
                    ratio = cfg(src)["FailureSaveScoreRatio"]
                    if ratio and b["CurrentBlindScore"]>=ratio*b["BlindTargetScore"]:
                        uid = owner["InstanceID"]
                        s["rack"][:] = [c for c in s["rack"] if c["id"]!=uid]
                        b["rack"].remove(owner)
                        won = True
                        break
            if won:
                info["payout"] = self.cleared(b)
            else:
                s["phase"] = "failed"
        self.sync(b)
        return points,dict(info,end=s["phase"])
