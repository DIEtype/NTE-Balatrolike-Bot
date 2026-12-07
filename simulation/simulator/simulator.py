"""Offline score environment. Only reset() accepts input, never an observed outcome."""
from collections import Counter
from copy import deepcopy
from math import floor
from pathlib import Path
from struct import pack, unpack
import sys


HERE = Path(__file__).resolve().parent
for model in (HERE/"model", (HERE/"../../../work/nte-board-research").resolve()):
    if (model/"planner.py").is_file():
        sys.path.insert(0, str(model))
        break
from building_rules import BUILDING_FX, RULES as BUILDINGS, Unsupported, building_parts, cells, key


NAMES = {"OneCafe":"一咖舍", "Gacha":"扭蛋店", "Arcade":"电玩店", "StreetShop":"街边小铺",
         "LittleGreen":"小绿化带", "Takoyaki":"丸子小摊", "BikeStation":"共享骑车站"}
RACK = {"PlayJoker", "ComboMeal", "PickySelection", "StrengthInNumbers", "LessIsMore", "SpareRoom",
        "ArrivalTraffic", "SignboardStreet", "BustlingAtmosphere", "DelayedGratification",
        "CentralHub", "TurnoverSpecialist", "BigIsGood", "ImportantCustomer", "GrandOpening",
        "LevelUp", "EarlyShowing", "Greenway", "ShootTheMoon", "Swashbuckler", "GreenJoker"}
PASSIVE_BOSSES = {"RelocationBan","FixedSupply","TightDeadline","DisposalFee","HeightLimit"}


def check(ok, reason):
    if not ok:
        raise Unsupported(reason)


def checked_effects(c, allowed):
    effects = c.get("AttachEffects")
    check(isinstance(effects,list), "missing_effects")
    check(set(effects) <= allowed, f"effects:{c.get('CardID')}:{effects}")
    return effects


INT32_MAX = (1 << 31) - 1
HALF_INT32_MIN = -(1 << 30)


def blind_score_after(before, payment):
    return min(INT32_MAX, max(0, before + payment))


def rounded(value, *, legacy_half_range=False):
    """Book positive int32 payments; replay the older half-range conversion on request."""
    if legacy_half_range and value >= -HALF_INT32_MIN:
        return HALF_INT32_MIN
    if value >= INT32_MAX + .5 or value <= HALF_INT32_MIN:
        # Beyond signed range the recent captures provide no conversion example.
        # Keep the historical adverse outcome for that part of the training model.
        return HALF_INT32_MIN
    result = floor(value + .5)
    return min(result, -HALF_INT32_MIN - 1) if legacy_half_range else result


def forecast(state):
    """Compute the next score using only the current board, hand and rack."""
    check(state.get("CurrentPhase") == 2, "inactive_phase")
    check(type(state.get("PlaysLeft")) is int and state["PlaysLeft"] > 0, "no_plays")
    check(state.get("Plots") == [], "special_or_unobserved_plots")
    boss = state.get("boss")
    check(state.get("CurrentBlindType") != 2 or bool(boss), "unknown_boss")
    check(boss in PASSIVE_BOSSES | {None,"BusinessTax","CongestionPenalty","PollutionIncident","OuterDecay","BusinessSuspension"}, f"boss:{boss}")
    buildings, rack, hand = (state.get(k) for k in ("buildings","rack","hand"))
    check(all(isinstance(v,list) for v in (buildings,rack,hand)), "missing_cards")
    check(all(type(state.get(k)) is int for k in ("CurrentBlindScore","BlindTargetScore","settlements")), "missing_blind_fields")
    check(all(isinstance(v,dict) and isinstance(v.get("CardID"),str) and v.get("InstanceID")
              for v in (*buildings,*rack,*hand)), "incomplete_card")
    ids=[v["InstanceID"] for v in (*buildings,*rack,*hand)]
    check(len(set(ids))==len(ids), "duplicate_instance")
    names = Counter()
    for v in rack:
        strategy = v["CardID"]
        check(strategy in RACK, f"strategy:{strategy}")
        checked_effects(v,{1,2,10,11,13,16,19})
        check(not any(v.get(f) for f in ("PermanentMultBonus","PendingMultBonus","PendingChipsBonus","BlindXMultBonus"))
              and (strategy=="GreenJoker" or not (v.get("PermanentXMultBonus") or v.get("PendingXMultBonus")))
              and (strategy=="LevelUp" or not v.get("PermanentChipsBonus")), "dynamic_strategy")
        names[strategy] += 1
    check([c.get("SlotIndex") for c in rack] == list(range(len(rack))), "unobserved_slot_order")
    for h in hand:
        check(key(h["CardID"]) in BUILDINGS or h["CardID"]=="FlowMid", f"held_card:{h['CardID']}")
        checked_effects(h,BUILDING_FX)
    parts,meal_count=building_parts(state,names)
    chips,mult=20*meal_count*names["ComboMeal"],1
    congested=sum(p["overflow"] for p in parts)
    entertainment=0
    for p in parts:
        fx=p["effects"] if not p["blocked"] else []
        triggers=p["triggers"]
        edition_triggers=triggers if p["repeated"] else 1
        chips+=p["own_chips"]+triggers*10*names["PlayJoker"]
        mult+=edition_triggers*(2 in fx)
        if p["entertainment"]:
            entertainment+=triggers
        check(13 not in fx or not triggers,"galaxy_building_order")
        chips+=15*names["ArrivalTraffic"]*p["arrival"]
    chips += min(12,entertainment)*10*names["EarlyShowing"]
    for v in rack:
        k, fx = v["CardID"],v["AttachEffects"]
        if k=="PickySelection":
            chips += 250
        elif k=="SpareRoom" and any(key(h["CardID"]) in BUILDINGS for h in hand):
            chips += 100
        elif k=="StrengthInNumbers":
            mult += .3*len(rack)
        elif k=="LessIsMore" and len(buildings)<=8:
            mult += 2
        elif k=="GrandOpening":
            mult += .5
        elif k=="LevelUp":
            chips += v.get("PermanentChipsBonus",0)
        elif k=="Swashbuckler":
            others=[c for c in rack if c is not v]
            check(all(type(c.get("ReferenceBuyPrice")) is int and c["ReferenceBuyPrice"]>=0 for c in others),
                  "missing strategy reference prices")
            mult+=.1*sum(max(1,c["ReferenceBuyPrice"]//2) for c in others)
        elif k=="GreenJoker":
            check(all(isinstance(v.get(f),(int,float)) for f in ("PermanentXMultBonus","PendingXMultBonus")),
                  "missing GreenJoker growth fields")
            mult*=1+v["PermanentXMultBonus"]+v["PendingXMultBonus"]
        elif k=="ShootTheMoon":
            mult += sum(c["CardID"]=="FlowMid" for c in hand)
        chips += 50*(11 in fx)
        mult = (mult + (2 in fx)) * (1.5 if 13 in fx else 1)
    mult *= 1.5**sum(key(h["CardID"]) in BUILDINGS and 7 in h["AttachEffects"] for h in hand)
    pts = chips*mult*(.75 if boss=="BusinessTax" else 1)
    cash = None
    if (not any(1 in v["AttachEffects"] for v in rack)
            and not any(key(b["CardID"]) in ("BikeStation","TrafficStation") and 1 in b["AttachEffects"] for b in buildings)):
        cash = sum(p["money"]+p["triggers"]*(1 in p["effects"]) for p in parts)
        if names["BigIsGood"] and any(BUILDINGS[key(b["CardID"])]["width"]*BUILDINGS[key(b["CardID"])]["height"]>=2 for b in buildings):
            cash=None
    commercial=sum(p["money"]+p["triggers"]*(1 in p["effects"]) for p in parts
                   if "Consumption" in BUILDINGS[key(p["card"])]["tags"])
    zeroed = boss == "CongestionPenalty" and congested
    return dict(score=0 if zeroed else rounded(pts, legacy_half_range=state.get("legacy_half_range", False)),
                unverified_score_overflow=not zeroed and pts >= INT32_MAX + .5,
                building_income=cash,commercial_income=commercial,
                chips=chips,mult=mult,congested=congested,buildings=parts)


class SettlementEnv:
    """One-hand planning; plain opening decks may continue across settlements."""
    def __init__(self, before):
        self.reset(before)

    def reset(self, before):
        forecast(before)
        self._state = deepcopy(before)
        self.done = False
        return self.observe()

    def observe(self):
        return deepcopy(self._state)

    def fork(self):
        return deepcopy(self)

    def legal_actions(self):
        if self.done:
            return []
        s = self._state
        options = [("settle",)]
        occupied = set().union(*(cells(b["CardID"],b["GridX"],b["GridY"],b.get("bPlacementRotated",False)) for b in s["buildings"]))
        free = {(p["X"],p["Y"]) for p in s.get("AvailableCells") or []} - occupied
        for c in s["hand"]:
            uid,k = c["InstanceID"],c["CardID"]
            if (c.get("bRecalledThisRound") or c.get("UpgradeLevel") or c.get("BlindUpgradeLevel")
                    or not set(c["AttachEffects"])<=BUILDING_FX-{13}
                    or s.get("boss") not in (None,"BusinessTax","CongestionPenalty","FixedSupply","DisposalFee","TightDeadline","HeightLimit")):
                continue
            if k=="InvestCenter" and "commercial_income" not in s:
                continue
            if key(k) in BUILDINGS and k!="BuildSite":
                # LittleGreen may cleanse a neighbor on placement.
                for x,y in sorted(free):
                    if not cells(k,x,y,c.get("bPlacementRotated",False))<=free:
                        continue
                    if k=="LittleGreen" and any(set(b["AttachEffects"]) & {16,17,18,19} and
                            any(abs(x-bx)+abs(y-by)==1 for bx,by in cells(b["CardID"],b["GridX"],b["GridY"],b.get("bPlacementRotated",False)))
                            for b in s["buildings"]):
                        continue
                    options.append(("place",uid,x,y))
            elif k=="FlowMid" and not c["AttachEffects"]:
                options.extend(("flow",uid,b["InstanceID"]) for b in s["buildings"] if BUILDINGS[key(b["CardID"])]["capacity"]>0)
        if s["CurrentBlindScore"] >= s["BlindTargetScore"]:
            options.append(("finish",))
        return options

    def step(self, action):
        action = tuple(action)
        if action not in self.legal_actions():
            raise ValueError(f"illegal or unmodeled action {action!r}")
        s = deepcopy(self._state)
        op, reward, done, info = action[0], 0, False, {}
        if op == "finish":
            done, info = True, {"end":"cleared"}
        elif op in ("place","flow"):
            c = next(c for c in s["hand"] if c["InstanceID"] == action[1])
            s["hand"].remove(c)
            if op == "place":
                s["buildings"].append(dict(c,GridX=action[2],GridY=action[3],OwnFlow=0,RoundMultBonus=0,
                                           SettlementRoundsOnBoard=0,SettlementCountThisRound=0))
                for j in s["rack"]:
                    if j["CardID"]=="GreenJoker":
                        j["PendingXMultBonus"]+=.02
            else:
                b = next(b for b in s["buildings"] if b["InstanceID"] == action[2])
                b["OwnFlow"] += 40
        else:
            info = forecast(s)
            reward = info["score"]
            if "commercial_income" in s:
                s["commercial_income"]+=info["commercial_income"]
            s["CurrentBlindScore"] = blind_score_after(s["CurrentBlindScore"], reward)
            s["PlaysLeft"] -= 1
            s["settlements"] += 1
            plain = (not s["rack"] and s.get("coupons") == [] and not s.get("boss")
                     and isinstance(s.get("draw"),list)
                     and all(c["AttachEffects"]==[] and c["CardID"] in {*NAMES,"FlowMid"} for c in (*s["buildings"],*s["hand"],*s["draw"])))
            if plain:
                n = min(max(0,5-len(s["hand"])), len(s["draw"]))
                s["hand"].extend(s["draw"][:n])
                del s["draw"][:n]
                for b, part in zip(s["buildings"], info["buildings"]):
                    b["OwnFlow"] = 0
                    b["SettlementCountThisRound"] = b.get("SettlementCountThisRound",0) + part["triggers"]
            if s.get("Money") is not None:
                inc = info["building_income"]
                s["Money"] = s["Money"]+inc if s["PlaysLeft"]>0 and inc is not None else None
            info["card_transition_modeled"] = plain and s["PlaysLeft"] > 0
            if s["PlaysLeft"] == 0:
                done = True
                info["end"] = "cleared" if s["CurrentBlindScore"] >= s["BlindTargetScore"] else "failed"
            elif not plain:
                done, info["end"] = True, "end_of_modeled_horizon"
            else:
                info["end"] = "playing"
        if done:
            s["CurrentPhase"] = None  # Terminal for this offline episode, including a truncated horizon.
            if op=="finish":
                s["Money"] = None
        self._state, self.done = s, done
        return self.observe(), reward, done, info


def replay_events(events, *, legacy_half_range=False):
    """Replay resolved operations in order. Reads no running totals or score labels."""
    def f32(value):
        return unpack("f",pack("f",value))[0]
    chips, mult, delta = 0., 1., 0.
    for e in events:
        op, v = e["Op"],f32(e["Value"])
        if op==1:
            chips = f32(chips + v)
        elif op==2:
            mult = f32(mult * v)
        elif op==3:
            mult = f32(mult + v)
        elif op==4:
            if e["bIsCongestion"] and v==0:
                chips,mult,delta=0.,1.,0.
            else:
                delta += v
        elif op!=5:
            raise Unsupported(f"operation:{op}")
    return rounded(chips*mult+delta, legacy_half_range=legacy_half_range)
