"""Evaluate card events against pre-action board facts, retaining growth on the owning instance."""
from collections import Counter
from copy import deepcopy
from random import Random

from simulator import INT32_MAX, Unsupported, rounded
from planner import border
from card_model import CARDS, POSITIVE, abilities, cfg, fx, geometry, kind, name, plot_cells, restore_seal, sell_value, themes


def condition(rule, board, geo, owner, event):
    cond, param = rule["Condition"], rule["ConditionParam"]
    number = board.get("settlements",0)+1
    amount = rule["ConditionValue"]
    parts, tags, adj = geo["parts"], geo["tags"], geo["adj"]
    names, areas, land = geo["names"], geo["areas"], geo["land"]
    rack, hand = board["rack"], board["hand"]
    selected = [i for i,t in enumerate(tags) if param=="None" or param in t]
    chosen = [parts[i] for i in selected]
    hits = [i for i in selected if any(j in selected and names[j]!=names[i] for j in adj[i])]
    match cond:
        case "None": return 1
        case "Money": return board.get("Money",0)
        case "SettlementNumberEquals": return number==amount
        case "LastSettlement": return board["PlaysLeft"]==1
        case "NoDiscardsRemaining": return board.get("DiscardsLeft",2)==0
        case "UnusedDiscardCount": return 0 if board.get("DiscardActions") else board.get("DiscardsLeft",2)
        case "DiscardedCardCount" | "EventAmount": return event.get("amount",1)
        case "EventEmpowerType": return event.get("empower") in param.split("|")
        case "EventBuildingType": return param in event.get("themes",set())
        case "BlindPlacedBuildingCount": return board.get("PlacedBuildings",len(parts))
        case "BlindDemolishedNonTrafficCells": return board.get("DemolishedNonTrafficCells",0)
        case "EffectCardsUsedSinceSettlement": return board.get("EffectCardsUsedSinceSettlement",0)
        case "JokerCount": return len(rack)
        case "EndJokerRarityMatch": return len(rack)>=3 and CARDS[name(rack[0])]["rarity"]==CARDS[name(rack[-1])]["rarity"]
        case "OtherJokerSellValue": return sum(sell_value(c) for c in rack if c is not owner)
        case "HandBuildingCardCount" | "HandEffectCardCount":
            group = "Building" if cond=="HandBuildingCardCount" else "Empower"
            return sum(kind(c)==group for c in hand)
        case "PermanentEffectCardCount" | "EnhancedPermanentBuildingCount":
            deck = board.get("permanent")
            if deck is None:
                ids = set(board.get("deck_ids",[]))
                deck = list({c["InstanceID"]:c for c in hand+board["buildings"]+(board.get("draw") or [])
                             if c["InstanceID"] in ids}.values())
            if cond=="PermanentEffectCardCount":
                return sum(kind(c)=="Empower" for c in deck)
            return sum(kind(c)=="Building" and bool(fx(c)&POSITIVE) for c in deck)
        case "BuildingTypeCount" | "TotalBuildingCount": return len(chosen)
        case "TotalFlow": return sum(p["flow"] for p in parts)
        case "Surrounded": return sum((border(a)&land)<=geo["occupied"] for a in areas)
        case "AdjacentDifferentBuildingNames": return len({names[i] for i in hits})
        case "AdjacentDifferentBuildingCount": return len(hits)
        case "AdjacentWaterOrPark":
            water = plot_cells(board.get("Plots"), ("Riverside","Park",1,3))
            return sum(bool(water & border(a)) for a in areas)
        case "RepeatedBuildingNames": return sum(n>=2 for n in Counter(names[i] for i in selected).values())
        case "DistinctBuildingCards": return len({names[i] for i in selected})
        case "DominantBuildingType":
            freq = Counter(t for ts in tags for t in ts)
            return bool(freq) and freq[param]==max(freq.values())
        case "DistinctBuildingAttachEffects": return len(set().union(*(fx(c)&POSITIVE for c in board["buildings"])))
        case "NatureSourceTypePairCount": return len(geo["nature_pairs"])
        case "NatureBeneficiaryCount": return len(geo["beneficiaries"])
        case "NatureBeneficiaryNames": return len({names[i] for i in geo["beneficiaries"]})
        case "FullTrafficBuildingNames": return len({p["card"] for i,p in enumerate(parts) if geo["traffic"][i] and p["flow"]>=p["capacity"]})
        case "TrafficAffectedBuildingCount": return sum(bool(t) for t in geo["traffic"])
        case "TrafficReceivingBuildingCount": return sum(p["received"] for p in parts)
        case "TrafficProvidingBuildingCount": return len({j for sources in geo["traffic"] for j in sources})
        case "TrafficProvidedFlow": return sum(sum(s.values()) for s in geo["traffic"])
        case "AdjacentTransportPair": return any("Transport" in tags[i] and any("Transport" in tags[j] for j in adj[i]) for i in selected)
        case "SmallBuildingCount": return sum(len(a)==1 for a in areas)
        case "LargeBuildingCount": return sum(len(a)>=2 for a in areas)
        case "EmptyBuildableCells": return len(land-geo["occupied"])
        case "FullBuildableBoard": return bool(land) and land<=geo["occupied"]
        case "EdgeBuildingCount": return sum(bool(border(a)-land) for a in areas)
        case "SynergyTriggerCount": return geo["synergies"]
        case "TotalSettlementCount" | "BuildingTypeSettlementCount": return sum(p["triggers"] for p in chosen)
        case "BuildingSettlementThreshold": return sum(p["triggers"]>=amount for p in chosen)
        case "BuildingScoreThreshold": return sum(p["chips"]>=amount for p in chosen)
        case "MaxBuildingSettlementCountInBlind": return max((board["buildings"][i].get("SettlementCountThisRound",0) for i in selected),default=0)
        case _: raise ValueError(f"unknown strategy condition {cond}")


def effect_value(e, board, geo, owner, event, rng):
    def units(rule):
        value = condition(rule,board,geo,owner,event)
        threshold = rule.get("ConditionThreshold",rule.get("Threshold",0))
        return int(max(0,value)//rule["PerUnit"]) if value>=threshold else 0
    n = units(e)
    if not n or any(bool(units(g))==g["bInvert"] for g in e["AdditionalConditions"]):
        return None
    if e["Probability"]<1:
        hits = sum(rng.random()<e["Probability"] for _ in range(n if e["bRollProbabilityPerUnit"] else 1))
        if not hits:
            return None
        if e["bRollProbabilityPerUnit"]:
            n = hits
    value = e["Value"]*(n if e["bScaleValueWithUnitCount"] else 1)
    if e["MaxValue"]>0:
        value = min(value,e["MaxValue"])
    return value + (e["Op"]=="XMult" and e["bAddBaseOneForXMult"])


def draw(board, n):
    pile = board["draw"]
    board["hand"].extend(pile[:n])
    del pile[:n]


def temporary(board, card, rng):
    board["hand"].append(dict(CardID=card,InstanceID=f"{rng.getrandbits(128):032x}",AttachEffects=[22],temporary=True))


def resolve(board, trigger, rng, *, event=None, geo=None, score_steps=None):
    event = event or {}
    geo = geo if geo is not None else geometry(board,rng,False)
    score = trigger=="OnSettlement"
    parts = geo["parts"]
    chips = sum(p["chips"] for p in parts) if score else 0
    mult = 1.
    if score:
        for p in parts:
            mult = (mult+p["mult"])*p["xmult"]
    trace = []
    slots = {c["InstanceID"]:i for i,c in enumerate(board["rack"])} if score_steps is not None else {}
    def record(owner, src, op, value, running):
        if score_steps is not None and value != (1 if op==2 else 0):
            score_steps.append(dict(SourceID=name(src),HighlightJokerInstanceID=owner["InstanceID"],
                                    HighlightJokerSlot=slots[owner["InstanceID"]],Op=op,Value=value,RunningMult=running))
    if score_steps is not None:
        score_steps.append(dict(RunningMult=mult))
    sources = {o["InstanceID"]:s for o,s in abilities(board["rack"])}
    # These bodies emit per-building entries before the ordered rack pass in the recordings.
    spatial = {"ArrivalTraffic","EarlyShowing","StreetPerformance","NightEconomy","ComboMeal",
               "StationPartnership","PlayJoker","MicroDistrict","RoadsideShops","NailHouse",
               "GourmetFrenzy","GluttonJoker"}
    if score:
        for owner,src in abilities(board["rack"]):
            if name(src) in spatial:
                for e in CARDS[name(src)]["effects"]:
                    v = effect_value(e,board,geo,owner,event,rng)
                    if v is None:
                        continue
                    if e["Op"]=="AddChips": chips += v
                    elif e["Op"]=="AddMult": mult += v
                    else: raise ValueError(e["Op"])
                    record(owner,src,1 if e["Op"]=="AddChips" else 3,v,mult)
                    trace.append([owner["InstanceID"],name(src),e["Op"],v])
    for owner in board["rack"]:
        if owner.get("boss_sealed"):
            continue
        src = sources.get(owner["InstanceID"])
        repeats = 1 + int(score and 24 in fx(owner) and rng.random()<.25)
        for iteration in range(repeats if src else 0):
            p = cfg(src)
            if score:
                base_chips = max(0,p["InitialChips"]+src.get("PermanentChipsBonus",0)+src.get("PendingChipsBonus",0))
                base_mult = max(0,p["InitialMult"]+src.get("PermanentMultBonus",0)+src.get("PendingMultBonus",0))
                base_factor = max(1,p["InitialXMult"]+src.get("PermanentXMultBonus",0)+src.get("PendingXMultBonus",0))
                chips += base_chips
                record(owner,src,1,base_chips,mult)
                mult += base_mult
                record(owner,src,3,base_mult,mult)
                mult *= base_factor
                record(owner,src,2,base_factor,mult)
                before_extra = mult
                mult += p["HighestSettlementEntertainmentMult"]*max((r["triggers"] for r in parts if "Entertainment" in r["themes"]),default=0)
                if p["RandomSettlementMultMax"]:
                    mult += rng.uniform(0, p["RandomSettlementMultMax"])
                record(owner,src,3,mult-before_extra,mult)
                if p["FirstSettlementInvestmentCost"]:
                    source_funded = board.get("settlements", 0) > 0 and src.get("bBlindInvestmentActive", src.get("invested"))
                    if source_funded or owner.get("bBlindInvestmentActive", owner.get("invested")) or src.get("BlindXMultBonus",0)>0:
                        mult *= p["FirstSettlementInvestmentXMult"]
                        record(owner,src,2,p["FirstSettlementInvestmentXMult"],mult)
            for e in CARDS[name(src)]["effects"]:
                if e["Trigger"] != trigger or score and iteration==0 and name(src) in spatial:
                    continue
                v = effect_value(e,board,geo,owner,event,rng)
                if v is None:
                    continue
                op = e["Op"]
                if op=="AddChips": chips += v
                elif op=="AddMult": mult += v
                elif op=="XMult": mult *= v
                elif op=="AddMoney": board["Money"] += int(v)
                elif op.startswith("Grow"):
                    # A copied ability uses the source's current growth; only the source accumulates it.
                    if src is not owner:
                        continue
                    prefix = "Pending" if trigger=="OnShopRerolled" and name(src)=="WelcomeBack" else "Permanent"
                    field = prefix+op[4:]+"Bonus"
                    owner[field] = owner.get(field,0)+v
                elif op=="DrawCards": draw(board,int(v))
                elif op=="GenerateTemporaryCard": temporary(board,e["GeneratedCardID"],rng)
                else: raise ValueError(f"unhandled strategy op {op}")
                if score and op in ("AddChips","AddMult","XMult"):
                    record(owner,src,{"AddChips":1,"AddMult":3,"XMult":2}[op],v,mult)
                trace.append([owner["InstanceID"],name(src),op,v])
        if score:
            chips += 50*(11 in fx(owner))
            record(owner,owner,1,50*(11 in fx(owner)),mult)
            record(owner,owner,3,int(2 in fx(owner)),mult+(2 in fx(owner)))
            mult = (mult+(2 in fx(owner)))*(1.5 if 13 in fx(owner) else 1)
            record(owner,owner,2,1.5 if 13 in fx(owner) else 1,mult)
            board["Money"] += int(1 in fx(owner))
    return chips,mult,trace


def settlement(board, rng, *, score_steps=None):
    """Mutates one hypothetical branch; forecast() below isolates input and random stream."""
    geo = geometry(board,rng)
    parts = geo["parts"]
    cash = board["Money"]
    if not board.get("settlements"):
        for owner, src in abilities(board["rack"]):
            p = cfg(src)
            if (p["FirstSettlementInvestmentCost"] and not owner.get("bBlindInvestmentActive", owner.get("invested"))
                    and board["Money"] >= p["FirstSettlementInvestmentThreshold"]):
                board["Money"] -= p["FirstSettlementInvestmentCost"]
                owner["bBlindInvestmentActive"] = True
    board["Money"] += sum(p["income"] for p in parts)
    chips,mult,trace = resolve(board,"OnSettlement",rng,geo=geo,score_steps=score_steps)
    mult *= 1.5**sum(kind(c)=="Building" and 7 in fx(c) for c in board["hand"])
    raw_score = chips*mult*(.75 if board.get("boss")=="BusinessTax" else 1)
    score = rounded(raw_score, legacy_half_range=board.get("legacy_half_range", False))
    unverified_overflow = raw_score >= INT32_MAX + .5
    if ((board.get("boss")=="CongestionPenalty" and any(p["overflow"] for p in parts))
            or any(cfg(src)["ZeroScoreOnSettlementNumber"]==board.get("settlements",0)+1 for _,src in abilities(board["rack"]))):
        score = 0
        unverified_overflow = False
    board["commercial_income"] = board.get("commercial_income",0)+sum(p["income"] for p in parts if "Consumption" in p["themes"])
    due_to_expire = {c["InstanceID"] for c in board["hand"] if 22 in fx(c)}
    _,_,after = resolve(board,"AfterSettlement",rng,geo=geo)
    board["hand"][:] = [c for c in board["hand"] if c["InstanceID"] not in due_to_expire]
    removed = set()
    for b,p in zip(board["buildings"],parts):
        b["SettlementCountThisRound"] = b.get("SettlementCountThisRound",0)+p["triggers"]
        b["SettlementRoundsOnBoard"] = b.get("SettlementRoundsOnBoard",0)+1
        if name(b)=="TrafficStation":
            temporary(board,"FlowMid",rng)
        if 23 in fx(b):
            removed.add(b["InstanceID"])
        if (23 in fx(b) or 22 in fx(b) or 18 in fx(b) and b["SettlementRoundsOnBoard"]>=2
                or 4 in fx(b) and rng.random()<.25):
            b["bGlassDestroyed"] = True
        if cfg(b)["bResetFlowAfterSettlement"]:
            b["OwnFlow"] = 0
        b["RoundMultBonus"] = 0
        blocked = b.get("BlockedSettlementsRemaining",0)
        b["BlockedSettlementsRemaining"] = (1 if board.get("boss")=="BusinessSuspension" and not blocked and p["triggers"]
                                            else max(0,blocked-1))
    board["buildings"][:] = [b for b in board["buildings"] if not b.get("bGlassDestroyed")]
    boss_changes = {}
    if board.get("boss")=="AnomalySurge" and board["buildings"]:
        victim = rng.choice(board["buildings"])
        board["buildings"].remove(victim)
        boss_changes["destroyed_by_boss"] = victim["InstanceID"]
    board["EffectCardsUsedSinceSettlement"] = 0
    return dict(score=score,chips=chips,mult=mult,unverified_score_overflow=unverified_overflow,building_income=board["Money"]-cash,
                buildings=parts,events=trace+after,removed_from_deck=sorted(removed),**boss_changes)


def forecast(board, seed=0):
    if board.get("CurrentPhase")!=2 or not isinstance(board.get("PlaysLeft"),int) or board["PlaysLeft"]<=0:
        raise Unsupported("expected an active play phase with at least one settlement left")
    if not all(isinstance(board.get(k),list) for k in ("hand","rack","buildings","draw","AvailableCells")):
        raise Unsupported("incomplete board or draw pile")
    b=deepcopy(board)
    restore_seal(b)
    ids=[c.get("InstanceID") for zone in ("rack","hand","buildings","draw") for c in b[zone]]
    if not all(ids) or len(set(ids))!=len(ids):
        raise Unsupported("missing or duplicate card identity")
    rack=b["rack"]
    if any("SlotIndex" in c for c in rack):
        if {c.get("SlotIndex") for c in rack}!=set(range(len(rack))):
            raise Unsupported("inconsistent rack slots")
        rack.sort(key=lambda c:c["SlotIndex"])
    result = settlement(b,Random(seed))
    result["missing_rack_detail_ids"] = [c["InstanceID"] for c in rack if c.get("missing_detail")]
    return result
