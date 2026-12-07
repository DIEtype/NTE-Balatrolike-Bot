"""Configuration and geometric facts shared by the provisional evaluator."""
import json
from math import prod
from simulator import HERE
from planner import border, distribute
from building_rules import clockwise_flow_routes

CARDS = json.loads((HERE / "data/card_rules.json").read_bytes())
NAMES = {name.casefold(): name for name in CARDS}
ALL_THEMES = {"Dining", "Entertainment", "Consumption", "Nature", "Transport", "Special"}
POSITIVE = {0, 1, 2, 3, 4, 6, 7, 10, 11, 13, 15}
NEGATIVE = {5, 8, 9, 16, 17, 18, 19, 20}


def name(card):
    return NAMES[card["CardID"].casefold()]


def cfg(card):
    return CARDS[name(card)]["props"]


def kind(card):
    return CARDS[name(card)]["kind"]


def fx(card):
    return set(card.get("AttachEffects", []))


# (boss debuff ordinal in the capture, effective building edition)
BLIND_DEBUFFS = {"RelocationBan": (16,16), "PollutionIncident": (17,17), "SectorDebt": (18,19)}


def blind_effect(board, card):
    boss = board.get("boss")
    if boss not in BLIND_DEBUFFS or kind(card) != "Building":
        return None
    debuff, effect = BLIND_DEBUFFS[boss]
    if debuff in card.get("BlindCleansedBossDebuffs", ()):
        return None
    if boss == "SectorDebt" and cfg(card)["BldType"] != board.get("debt_theme"):
        return None
    # Older projections retained the cleanse bonus but dropped the list of cleansed boss debuffs.
    if boss == "PollutionIncident" and "BlindCleansedBossDebuffs" not in card and card.get("BlindCleanseCapacityBonus"):
        return None
    return effect


def building_fx(board, card):
    effect = blind_effect(board, card)
    return fx(card) if effect is None else fx(card) | {effect}


def plot_cells(plots, types):
    cells = set()
    for plot in plots or ():
        if plot.get("PlotType", plot.get("Type")) in types:
            x, y = plot.get("GridX", plot.get("X")), plot.get("GridY", plot.get("Y"))
            if isinstance(x, int) and isinstance(y, int):
                cells.add((x, y))
    return cells


def area(card, x=None, y=None):
    p = cfg(card)
    w, h = p["BuildWidth"], p["BuildHeight"]
    if card.get("bPlacementRotated"):
        w, h = h, w
    if x is None:
        x, y = card["GridX"], card["GridY"]
    return frozenset((x+i, y+j) for i in range(w) for j in range(h))


def themes(card):
    if kind(card) != "Building":
        return set()
    p = cfg(card)
    return ALL_THEMES.copy() if 6 in fx(card) else {p["BldType"], *p["BldTags"]}


def abilities(rack):
    """Return each active body or its direct copy. Editions belong to their owner."""
    for i, owner in enumerate(rack):
        if owner.get("boss_sealed"):
            continue
        mode = cfg(owner)["CopyMode"]
        if mode == "None":
            yield owner, owner
            continue
        target = i + 1 if mode == "RightAdjacent" else 0
        if target >= len(rack) or target == i:
            continue
        source = rack[target]
        props = cfg(source)
        if not source.get("boss_sealed") and props["CopyMode"] == "None" and props["bCanAbilityCopy"]:
            yield owner, source


def restore_seal(board):
    if board.get("boss")=="LicenseInspection" and board.get("SealedJokerID"):
        for card in board["rack"]:
            if card["InstanceID"]==board["SealedJokerID"]:
                card["boss_sealed"] = True


def sell_value(card):
    return card.get("sell", max(1, card.get("ReferenceBuyPrice", 0)//2) + 10*(12 in fx(card)))


def neighbors(areas, cards):
    return [[j for j, other in enumerate(areas) if i != j and
             (border(a) & other or 23 in fx(cards[i]) or 23 in fx(cards[j]))]
            for i, a in enumerate(areas)]


def geometry(board, rng, transform=True):
    """Resolve a candidate snapshot before card listeners run. May transform a site on this fork."""
    bs = board["buildings"]
    areas = [area(b) for b in bs]
    adj = neighbors(areas, bs)
    if transform:
        for i, b in enumerate(bs):
            if name(b) == "BuildSite" and not b.get("SettlementRoundsOnBoard"):
                options = [bs[j] for j in adj[i] if name(bs[j]) != "BuildSite" and len(areas[j]) == len(areas[i])]
                target = board.get("transforms", {}).get(b["InstanceID"])
                if target is not None:
                    options = [c for c in options if c["InstanceID"] == target]
                if options:
                    c = rng.choice(options)
                    b.update(CardID=c["CardID"], AttachEffects=c["AttachEffects"][:])
    ps = [cfg(b) for b in bs]
    ns = [name(b) for b in bs]
    tags = [themes(b) for b in bs]
    active = [cfg(src) for _, src in abilities(board["rack"])]
    for p in active:
        for t in tags:
            if p["AdditionalTypeSource"] in t:
                t.add(p["AdditionalTypeTarget"])
    levels = [max(int(21 in fx(b)), b.get("UpgradeLevel",0) + b.get("BlindUpgradeLevel",0)) for b in bs]
    scoring = [i for i,p in enumerate(ps) if p["BaseCapacity"] > 0 and not bs[i].get("bGlassDestroyed")]
    land = {(c["X"],c["Y"]) for c in board.get("AvailableCells", [])}
    high_value = plot_cells(board.get("Plots"), (2, "HighValue"))
    occupied = set().union(*areas)
    flow, caps, rates, base_flow, traffic = [], [], [], [], [dict() for _ in bs]
    auras = [{} for _ in bs]
    nature_pairs, beneficiaries, synergies = set(), set(), 0
    for i in scoring:
        for j in adj[i]:
            for aura in ps[j]["Auras"]:
                if (aura["bExcludeNature"] and "Nature" in tags[i] or aura["bRequireAdjacentOtherNature"]
                        and not any(k != j and "Nature" in tags[k] for k in adj[i])):
                    continue
                typ, buff = aura["Type"], aura["BuffID"]
                strength = aura["Value"] * (2 if levels[j] and "Nature" in tags[j] and any(p["bAllowNatureUpgrade"] for p in active) else 1)
                group = auras[i].setdefault(typ, {})
                key = (buff, j) if aura["bStackSameBuff"] else buff
                if key not in group or strength > group[key][0]:
                    group[key] = (strength, j, aura["PerUnit"])
                if "Nature" in tags[j] and "Nature" not in tags[i]:
                    beneficiaries.add(i)
                    nature_pairs.update((buff, t) for t in tags[i])
        for j in range(len(bs)):
            for e in CARDS[ns[j]]["effects"]:
                reach = e["FlowTargetRange"]
                if not reach or i == j:
                    continue
                offsets = [(abs(x-u), abs(y-v)) for x,y in areas[i] for u,v in areas[j]]
                hit = (any(max(x,y)<=reach for x,y in offsets) if e["FlowShape"]=="SurroundingRing"
                       else any((x==0 or y==0) and x+y<=reach for x,y in offsets))
                if hit:
                    traffic[i][j] = e["Value"]*prod(p["TrafficFlowMultiplier"] for p in active)
    def aura_sum(i, typ):
        return sum(v for v,_,_ in auras[i].get(typ,{}).values())
    highest = max(scoring, key=lambda i: ps[i]["BaseCapacity"], default=None)
    for i,(b,p,k) in enumerate(zip(bs,ps,ns)):
        f = fx(b)
        cap = p["BaseCapacity"] + b.get("PermanentCapacityBonus",0) + b.get("BlindCleanseCapacityBonus",0)
        cap += 50*(0 in f) - 10*(17 in building_fx(board,b))
        cap += aura_sum(i,"Capacity") + aura_sum(i,"NatureBlessing")
        rate = p["ConversionRate"] + b.get("PermanentConversionRateBonus",0)/100 + .3*(4 in f) + .5*(15 in f)
        rate += aura_sum(i,"ConversionRate") + aura_sum(i,"NatureBlessing")/100
        high_tiles = len(areas[i] & high_value) if i in scoring else 0
        own = b.get("OwnFlow",0) + 30*(4 in f) + 15*high_tiles
        different = {ns[j] for j in adj[i] if "Dining" in tags[j] and ns[j]!=k}
        count_names = len(set(ns[j] for j in adj[i]))
        if k == "Bread":
            own += min(40,8*count_names)
        if k in ("OneCafe","BrandHotel"):
            own += 10*(bool(different) if k=="OneCafe" else len(different))
        if k == "BrandHotel":
            rate += .4*len(different)
        if k == "InvestCenter":
            rate += p["ConversionRatePerCommercialMoney"]*board.get("commercial_income",0)
        base_flow.append(own)
        for ability in active:
            theme = ability["BuildingNameFlowType"]
            if theme in tags[i]:
                own += ability["FlowPerBuildingName"] * len({n for n,t in zip(ns,tags) if theme in t})
            if ability["AdjacentConversionTargetType"] in tags[i] | {"Max"}:
                rate += ability["ConversionRatePerAdjacentBuilding"] * sum(ability["AdjacentConversionSourceType"] in tags[j] for j in adj[i])
            if p["ConversionRate"] and ability["MinimumTrafficSourcesForConversion"] and len(traffic[i]) >= ability["MinimumTrafficSourcesForConversion"]:
                rate += ability["TrafficConversionMultiplier"]-1
            if i == highest:
                rate *= ability["HighestBaseCapacityConversionMultiplier"]
        flow.append(own+sum(traffic[i].values()) if i in scoring else 0)
        caps.append(max(0,cap) if i in scoring else 0)
        rates.append(rate*(.75 if 8 in f else 1))
        synergies += int(bool(different) and k in ("OneCafe","BrandHotel")) + int(k=="Bread" and count_names>0) + sum(len(g) for g in auras[i].values()) + len(traffic[i])
    for j,k in enumerate(ns):
        if k != "CommuHouse":
            continue
        xs, ys = zip(*areas[j])
        if min(xs)==max(xs):
            ends = [(min(xs), min(ys)-1), (min(xs), max(ys)+1)]
        else:
            ends = [(min(xs)-1,min(ys)), (max(xs)+1,min(ys))]
        targets = [next((i for i in scoring if pt in areas[i] and traffic[i]),None) for pt in ends]
        if None not in targets:
            for i in set(targets):
                flow[i] += 50
                rates[i] += .5
            synergies += 1
    for i in scoring:
        rates[i] *= 1 + .15 * len(areas[i] & high_value)
    if any(v>cap for v,cap in zip(flow,caps)):
        footprints = tuple(frozenset((y,x) for x,y in a) for a in areas)
        distribute(flow,caps,clockwise_flow_routes(footprints))
    parts = []
    for i,(b,p,k) in enumerate(zip(bs,ps,ns)):
        cap, carried = caps[i], flow[i]
        f = fx(b)
        excess, usable = max(0,carried-cap), min(carried,cap)
        # A construction site can emit a zero-chip settlement, as can a holographic transport.
        triggers = int(not b.get("bGlassDestroyed") and (i in scoring or k=="BuildSite" or 2 in f))
        repeat = p["SettlementFlowPerRepeat"]
        points = (usable+.2*min(excess,cap))*rates[i]
        if repeat:
            threshold = max(1,repeat-sum(a["EntertainmentFlowThresholdReduction"] for a in active))
            normal = sum("Entertainment" in tags[j] and not ps[j]["SettlementFlowPerRepeat"] for j in scoring)
            extra = sum(a["ExtraEntertainmentSettlements"] + (normal//a["NormalEntertainmentPerExtraSettlement"] if a["NormalEntertainmentPerExtraSettlement"] else 0) for a in active)
            triggers = int(usable//threshold + aura_sum(i,"ExtraSpecialSettlement") + extra) if i in scoring else 0
            past = b.get("SettlementCountThisRound",0)
            points = triggers*(p["RepeatBaseChips"]+p["RepeatChipsIncrement"]*(past+(triggers-1)/2))
        if k=="Mcdonald":
            points *= 1+.5*sum(ns[j]==k for j in adj[i])
        if k=="LoanCenter":
            points *= 1+b.get("RoundMultBonus",0)
        if k=="CityGarden" and not b.get("SettlementRoundsOnBoard"):
            points += 20*len({ns[j] for j in adj[i]})
        points += sum((min(flow[j],caps[j])//unit)*v*triggers for v,j,unit in auras[i].get("ChipsPerSourceFlow",{}).values())
        points = (points+b.get("PendingChips",0)+b.get("PermanentChipsBonus",0))*(1+.5*levels[i])
        count = triggers if repeat else 1
        tall = board.get("boss")=="HeightLimit" and len(areas[i])>=2
        scale = .5 if tall or board.get("boss")=="OuterDecay" and border(areas[i])-land else 1
        if board.get("boss")=="SectorRivalry":
            same_theme_names = {n for n,t in zip(ns,tags) if t & tags[i]}
            scale *= max(0,1-.08*len(same_theme_names))
        blocked = b.get("BlockedSettlementsRemaining",0)>0 or 20 in f or b.get("bGlassDestroyed")
        if blocked:
            # A blocked building contributes zero, but still emits its settlement to rack listeners.
            count = scale = 0
        gain = (2*int(cap>0 and carried>=cap) if k=="LuxuryHall" else int(border(areas[i])<=occupied) if k=="Konbini"
                else (1 if b.get("SettlementRoundsOnBoard") else len(set(ns)-{k})//2) if k=="LargeStore" else 0)
        shiny_payouts = 0 if blocked else triggers or int(p["BaseCapacity"]==0)
        parts.append(dict(id=b["InstanceID"],card=k,flow=carried,capacity=cap,rate=rates[i],triggers=triggers,
                          overflow=excess,chips=scale*(points+count*50*(11 in f)),mult=count*(2 in f)*(.5 if tall else 1),
                          xmult=(1.25 if tall else 1.5)**(count*(13 in f)),income=gain*int(not blocked)+shiny_payouts*(1 in f),
                          received=bool(traffic[i] and cap>base_flow[i]),themes=sorted(tags[i])))
    return dict(parts=parts,areas=areas,adj=adj,tags=tags,names=ns,land=land,occupied=occupied,
                traffic=traffic,beneficiaries=beneficiaries,nature_pairs=nature_pairs,synergies=synergies)
