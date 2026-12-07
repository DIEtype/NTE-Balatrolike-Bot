"""Deck/rack mutations for the provisional target-selection window."""
from copy import deepcopy
from itertools import permutations
from campaign import FX, RULES, new_card, plain_candidates, price_at
from card_model import CARDS

CHOOSE_ONE = {"Transform","Mirror","Mirage","Recruit"}
RANDOM_TWO = {"Finance","Expand"}


def building_theme(card):
    return CARDS[card["card"]]["props"]["BldType"]


def eligible_builds(env):
    return [n for n,r in RULES["cards"].items() if r["kind"]=="Building" and (not r["locked"] or n in env.unlocked)]


def transformations(env, item):
    props = CARDS[item["card"]]["props"]
    shape = sorted([props["BuildWidth"],props["BuildHeight"]])
    return [n for n in eligible_builds(env) if CARDS[n]["props"]["BldType"]!=props["BldType"]
            and sorted([CARDS[n]["props"]["BuildWidth"],CARDS[n]["props"]["BuildHeight"]])==shape]


def candidates(env, items):
    allowed = env.s.get("phantom_candidate_ids")
    return list(items) if allowed is None else [c for c in items if c["id"] in allowed]


def targets(env, name):
    buildings = candidates(env,(c for c in env.s["deck"] if c["kind"]=="Building"))
    rack = env.s["rack"]
    if name in CHOOSE_ONE:
        return [(c["id"],) for c in buildings if name!="Transform" or transformations(env,c)]
    if name=="Scheme":
        return [(c["id"],) for c in rack if 10 not in c["effects"] and len(env.s["cells"])>=2]
    if name=="Inherit":
        return list(permutations([c["id"] for c in buildings],2))
    if name in RANDOM_TWO:
        return [()] if len(buildings)>=2 else []
    if name=="Upgrade":
        return [()] if buildings else []
    if name=="Rainbow":
        return [()] if any(13 not in c["effects"] for c in candidates(env,rack)) else []
    if name=="Sacrifice":
        return [()] if any(CARDS[c["card"]]["props"]["bCanPhantomCopy"] for c in rack) else []
    if name=="Trade":
        return [()] if any(r["kind"]=="Joker" and r["rarity"]=="Epic" and (not r["locked"] or n in env.unlocked)
                           for n,r in RULES["cards"].items()) else []
    raise ValueError(f"unknown phantom {name}")


def apply(env, name, ids):
    s,rng = env.s,env.rng
    buildings = candidates(env,(c for c in s["deck"] if c["kind"]=="Building"))
    rack = s["rack"]
    by_id = {c["id"]:c for c in buildings+rack}
    selected = [by_id[i] for i in ids]
    if name=="Upgrade":
        old = rng.choice(buildings)
        pool = [n for n in eligible_builds(env) if CARDS[n]["props"]["BldType"]==building_theme(old)] or [old["card"]]
        s["deck"].remove(old)
        for _ in range(2):
            card = rng.choice(pool)
            effects = CARDS[card]["props"]["PhantomGeneratedAttachEffects"]
            env._gain(new_card(card,env._id(),[FX[rng.choice(effects)]] if effects else []))
    elif name=="Transform":
        old = selected[0]
        old["card"] = rng.choice(transformations(env,old))
    elif name=="Mirror":
        old = selected[0]
        s["deck"].remove(old)
        for _ in range(2):
            env._gain(new_card(old["card"],env._id()))
    elif name=="Sacrifice":
        keep = rng.choice([c for c in rack if CARDS[c["card"]]["props"]["bCanPhantomCopy"]])
        rack[:] = [c for c in rack if c is keep or 14 in c["effects"]]
        copy = deepcopy(keep)
        copy["id"] = env._id()
        rack.append(copy)
    elif name=="Trade":
        s["cash"] = 0
        env._gain(new_card(env._sample_name(["Joker"],"Epic"),env._id()))
    elif name=="Scheme":
        selected[0]["effects"].append(10)
        for c in rng.sample(s["cells"],2):
            s["cells"].remove(c)
            s.setdefault("locked_cells",[]).append(c)
    elif name in RANDOM_TWO:
        for c in rng.sample(buildings,2):
            s["deck"].remove(c)
        if name=="Finance":
            s["cash"] += 20
        else:
            blocked = {(c["X"],c["Y"]) for c in s.get("locked_cells",[])}
            for _ in range(4):
                choices = [xy for xy in plain_candidates(s["cells"]) if xy not in blocked]
                if choices:
                    x,y = rng.choice(choices)
                    s["cells"].append(dict(X=x,Y=y))
    elif name=="Mirage":
        if 23 not in selected[0]["effects"]:
            selected[0]["effects"].append(23)
    elif name=="Rainbow":
        keep = rng.choice([c for c in candidates(env,rack) if 13 not in c["effects"]])
        keep["effects"].append(13)
        others = [c for c in rack if c is not keep and 14 not in c["effects"]]
        for c in rng.sample(others,min(2,len(others))):
            rack.remove(c)
    elif name=="Inherit":
        donor,receiver = selected
        receiver["effects"] = list(dict.fromkeys(receiver["effects"]+donor["effects"]))
        s["deck"].remove(donor)
    elif name=="Recruit":
        theme = building_theme(selected[0])
        pool = [n for n in eligible_builds(env) if CARDS[n]["props"]["BldType"]==theme]
        offers = []
        for _ in s["shop"]["offers"]:
            card = rng.choice(pool or [selected[0]["card"]])
            cost = RULES["cards"][card]["price"]
            item = new_card(card,env._id(),price=price_at(cost,env._discount()))
            item["base_price"] = cost
            offers.append(item)
        s["shop"]["offers"] = offers
        env.market_event("OnShopRerolled")
    else:
        raise ValueError(name)
