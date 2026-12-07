"""Forecast a single settlement's building contributions from its decision-time state."""
import json
from functools import lru_cache
from math import atan2, tau
from pathlib import Path

from planner import CLOCKWISE, border, distribute, flow_routes


RULES=json.loads((Path(__file__).parent/"data/building_rules.json").read_bytes())
IDS={k.casefold():k for k in RULES}
BUILDING_FX={0,1,2,3,4,6,7,10,11,13,15,16,17,18,19,22}


class Unsupported(ValueError):
    """A necessary rule or pre-action input is unavailable."""


def key(name):
    return IDS.get(name.casefold(),name)


def cells(card,x,y,turned=False):
    """Native (GridX, GridY) coordinates, with each building owning its entire footprint."""
    rule=RULES[key(card)]
    w,h=rule["width"],rule["height"]
    if turned:
        w,h=h,w
    return frozenset((x+dx,y+dy) for dx in range(w) for dy in range(h))


@lru_cache(maxsize=4096)
def clockwise_flow_routes(footprints):
    """Visit shared-edge neighbors clockwise from screen upper-right; keep source order."""
    # In planner coordinates screen upper-right is (0,-1), lower-right is (1,0).
    centres=[(sum(x for x,y in area)/len(area),sum(y for x,y in area)/len(area)) for area in footprints]
    routes=[]
    for source,neighbors in flow_routes(footprints,CLOCKWISE):
        x,y=centres[source]
        def angle(target):
            tx,ty=centres[target]
            return atan2(tx-x,y-ty)%tau
        routes.append((source,tuple(sorted(neighbors,key=angle))))
    return tuple(routes)


def effect(card,op,condition):
    return next(e for e in RULES[card]["effects"] if e["op"]==op and e["condition"]==condition)


def site_candidates(buildings,site):
    adjacent=border(cells("BuildSite",site["GridX"],site["GridY"]))
    return [b for b in buildings if key(b["CardID"]) in RULES and key(b["CardID"])!="BuildSite"
            and RULES[key(b["CardID"])]["width"]==RULES[key(b["CardID"])]["height"]==1
            and (b["GridX"],b["GridY"]) in adjacent]


def building_parts(state,names):
    buildings=list(state["buildings"])
    for i,b in enumerate(buildings):
        if key(b["CardID"])=="BuildSite":
            options=site_candidates(state["buildings"],b)
            target=state.get("transforms",{}).get(b["InstanceID"])
            if target is not None:
                options=[c for c in options if c["InstanceID"]==target]
            if len(options)!=1:
                raise Unsupported("BuildSite: requires an adjacent same-size target draw")
            buildings[i]=dict(b,CardID=options[0]["CardID"],AttachEffects=options[0]["AttachEffects"])
    keys=[key(b["CardID"]) for b in buildings]
    areas=[]
    for b,k in zip(buildings,keys):
        if k not in RULES:
            raise Unsupported("building:"+k)
        if (b.get("bGlassDestroyed") or any(b.get(f) for f in ("UpgradeLevel","BlindUpgradeLevel",
                "PendingChips","PendingMult","PermanentChipsBonus","PermanentMultBonus"))):
            raise Unsupported("building_state:"+k)
        if not all(type(b.get(f)) is int for f in ("OwnFlow","GridX","GridY","PermanentCapacityBonus","PermanentConversionRateBonus")):
            raise Unsupported("missing_building_fields")
        if not isinstance(b.get("AttachEffects"),list) or not set(b["AttachEffects"])<=BUILDING_FX:
            raise Unsupported(f"effects:{k}:{b.get('AttachEffects')}")
        areas.append(cells(k,b["GridX"],b["GridY"],b.get("bPlacementRotated",False)))
    if sum(map(len,areas))!=len(set().union(*areas)):
        raise Unsupported("overlapping_buildings")
    adj=[[j for j,a in enumerate(areas) if a & border(own)] for own in areas]
    near=[[j for j,a in enumerate(areas) if a & border(own,True) and j!=i] for i,own in enumerate(areas)]
    fxs=[set(b["AttachEffects"]) for b in buildings]
    def themed(i,theme):
        return theme in RULES[keys[i]]["tags"] or 6 in fxs[i]
    dining_types={k for i,k in enumerate(keys) if themed(i,"Dining")}
    boss=state.get("boss")
    own=[]; amounts=[]; caps=[]; rates=[]; received=[]
    meal_count=0
    for i,(b,k,fx) in enumerate(zip(buildings,keys,fxs)):
        cfg=RULES[k]
        neighbors=adj[i]
        other_dining={keys[j] for j in neighbors if themed(j,"Dining") and keys[j]!=k}
        cap=cfg["capacity"]+b["PermanentCapacityBonus"]+b.get("BlindCleanseCapacityBonus",0)+50*(0 in fx)
        cap-=10*(17 in fx or boss=="PollutionIncident" and not b.get("BlindCleanseCapacityBonus"))
        if cfg["capacity"]:
            cap+=max((RULES[keys[j]]["auras"].get("Capacity",{}).get("value",0) for j in neighbors),default=0)
        cap=max(0,cap)
        rate=cfg["rate"]+b["PermanentConversionRateBonus"]/100
        rate+=.3*(4 in fx)+.5*(15 in fx)
        flow=b["OwnFlow"]+30*(4 in fx)
        if k=="Bread":
            e=effect(k,"AddFlow","AdjacentDistinctCards")
            flow+=min(e["cap"],e["value"]*len({keys[j] for j in neighbors}))
        if k=="OneCafe" and other_dining:
            flow+=effect(k,"AddFlow","AdjacentDistinctCardsOfType")["value"]
        if k=="BrandHotel":
            flow+=len(other_dining)*effect(k,"AddFlow","AdjacentDistinctCardsOfType")["value"]
            rate+=len(other_dining)*effect(k,"AddConversionRate","AdjacentDistinctCardsOfType")["value"]
        arrival_flow=flow
        if themed(i,"Dining"):
            flow+=5*len(dining_types)*names["SignboardStreet"]
            rate+=.2*sum(themed(j,"Dining") for j in neighbors)*names["BustlingAtmosphere"]
            meal_count+=bool(other_dining)
        if k=="InvestCenter":
            if "commercial_income" in state:
                rate+=cfg["commercial_rate"]*state["commercial_income"]
            else:
                raise Unsupported("InvestCenter: missing cumulative commercial income")
        rate+=.3*sum(themed(j,"Nature") for j in neighbors)*names["Greenway"]
        sources=[j for j in near[i] if keys[j]=="BikeStation" and cfg["capacity"]]
        if len(sources)>=3 and cfg["rate"]:
            rate+=2*names["CentralHub"]
        received.append(sources)
        own.append(arrival_flow)
        supply=sum(effect(keys[j],"AddFlow","None")["value"] for j in sources)
        amounts.append(flow+supply if cfg["capacity"] else 0)
        caps.append(cap)
        rates.append(rate if cfg["capacity"] else 0)
    if any(v>cap for v,cap in zip(amounts,caps)):
        # flow_routes orders cells on screen; its first axis is native GridY.
        footprints=tuple(frozenset((y,x) for x,y in a) for a in areas)
        distribute(amounts,[cap if RULES[k]["capacity"] else 0 for k,cap in zip(keys,caps)],clockwise_flow_routes(footprints))
    land={(c["X"],c["Y"]) for c in state.get("AvailableCells") or []}
    if boss=="OuterDecay" and not land:
        raise Unsupported("OuterDecay: missing land boundary")
    parts=[]
    for i,(b,k,fx) in enumerate(zip(buildings,keys,fxs)):
        cfg=RULES[k]
        cap,carried=caps[i],amounts[i]
        flow=min(carried,cap)
        excess=max(0,carried-cap)
        triggers=int(cfg["capacity"]>0)
        points=(flow+.2*min(excess,cap))*rates[i]
        if cfg["repeat_flow"]:
            past=b.get("SettlementCountThisRound")
            if cfg["repeat_increment"] and type(past) is not int:
                raise Unsupported(k+": missing prior trigger count")
            triggers=int(flow//cfg["repeat_flow"])+int(sum(RULES[keys[j]]["auras"].get(
                "ExtraSpecialSettlement",{}).get("value",0) for j in adj[i]))
            points=triggers*(cfg["repeat_chips"]+cfg["repeat_increment"]*((past or 0)+(triggers-1)/2))
        if k=="Mcdonald":
            points*=1+effect(k,"AddMult","AdjacentSameCard")["value"]*sum(keys[j]==k for j in adj[i])
        if k=="LoanCenter":
            if "RoundMultBonus" not in b:
                raise Unsupported("LoanCenter: missing round multiplier")
            points*=1+b["RoundMultBonus"]
        cinema=0
        for j in adj[i]:
            aura=RULES[keys[j]]["auras"].get("ChipsPerSourceFlow")
            if aura:
                cinema+=(min(amounts[j],caps[j])//aura["unit"])*aura["value"]*triggers
        blocked=b.get("BlockedSettlementsRemaining",0)>0
        scale=1.
        if (boss=="HeightLimit" and len(areas[i])>=2) or (boss=="OuterDecay" and border(areas[i])-land):
            scale=.5
        if blocked:
            scale=0.
        repeats=triggers if cfg["repeat_flow"] else 1
        own_chips=scale*(points+cinema+50*repeats*(11 in fx))
        money=0
        if k=="LargeStore":
            rounds=b.get("SettlementRoundsOnBoard")
            if type(rounds) is not int:
                raise Unsupported("LargeStore: missing rounds on board")
            money=effect(k,"AddMoney","SelfAfterFirstSettlement")["value"] if rounds else (
                len(set(keys)-{k})//effect(k,"AddMoney","OtherDistinctCards")["unit"])
        elif k=="LuxuryHall" and carried>=cap:
            money=effect(k,"AddMoney","SelfFullCapacity")["value"]
        elif k=="Konbini" and border(areas[i])<=set().union(*areas):
            money=effect(k,"AddMoney","Surrounded")["value"]
        parts.append(dict(card=b["CardID"],id=b["InstanceID"],effects=b["AttachEffects"],flow=carried,capacity=cap,rate=rates[i],
                          overflow=excess,triggers=triggers,base_points=points*scale,cinema=cinema*scale,own_chips=own_chips,
                          blocked=blocked,money=int(money),
                          repeated=bool(cfg["repeat_flow"]),entertainment=themed(i,"Entertainment"),
                          arrival=bool(received[i] and cap>own[i])))
    return parts,meal_count
