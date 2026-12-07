"""Configuration-driven, offline strategy settlement hypotheses for the 608116 export."""
import argparse
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "正式版608116_策略卡规则索引.json"


def read(path):
    return json.loads(Path(path).read_bytes())


def short(value):
    return value.split("::")[-1]


class Missing(ValueError):
    """A required observation or an implementation is absent."""


def need(mapping, key):
    if key not in mapping:
        raise Missing(f"missing input: {key}")
    return mapping[key]


SPECIAL = {
    "identity": "JokerType bCanPhantomCopy bCanAbilityCopy",
    "initial_state": "InitialChips InitialMult InitialXMult",
    "scoring": "ZeroScoreOnSettlementNumber RandomSettlementMultMax",
    "shop_economy": "bFirstShopRerollFree InterestCapPerCommercialBuilding InterestMultiplier DebtLimit",
    "blind_hand": "bFirstDiscardFree ExtraDiscardsPerBlind SettlementLimitPerBlind ExtraHandSize FailureSaveScoreRatio",
    "building_repeat": "ExtraEntertainmentSettlements NormalEntertainmentPerExtraSettlement EntertainmentFlowThresholdReduction",
    "board_flow": "TrafficFlowMultiplier EmpowerAdjacentFlowTypes EmpowerAdjacentFlow BuildingNameFlowType FlowPerBuildingName BuildingNameFlowNameLimit",
    "board_conversion": "MinimumTrafficSourcesForConversion TrafficConversionMultiplier HighestBaseCapacityConversionMultiplier AdjacentConversionTargetType AdjacentConversionSourceType ConversionRatePerAdjacentBuilding",
    "board_type": "AdditionalTypeSource AdditionalTypeTarget bAllowNatureUpgrade",
    "other_score": "FirstSettlementInvestmentThreshold FirstSettlementInvestmentCost FirstSettlementInvestmentXMult HighestSettlementEntertainmentMult BlindPlacedBuildingXMult BlindStartConsumeRightSellValueMult",
    "deck_event": "bCopyFirstEffectCard BlindRandomThemePool BlindThemeDiscardMoney BlindThemePlacementMoney TemporaryTrafficCardOnDiscardID",
}
FAMILY = {key: family for family, keys in SPECIAL.items() for key in keys.split()}
EVENT_FIELDS = {"BlindStartConsumeRightSellValueMult", "HighestSettlementEntertainmentMult",
                "FirstSettlementInvestmentThreshold", "FirstSettlementInvestmentCost",
                "FirstSettlementInvestmentXMult"}
OPS = {"AddMult": "mult", "XMult": "mult", "AddChips": "chips", "AddMoney": "money",
       "GrowMult": "slot.Mult", "GrowXMult": "slot.XMult", "GrowChips": "slot.Chips",
       "GenerateTemporaryCard": "temporary_cards", "DrawCards": "draw_requests"}


def catalog():
    index = read(INDEX)
    if FAMILY.keys() != index["CardFieldBase"].keys():
        raise ValueError("Special-field coverage changed; review the export")
    cards = {}
    for key, row in index["Cards"].items():
        effects = []
        for diff in row["Effects"]:
            effect = index["EffectFieldBase"] | diff
            effect.update({k: short(effect[k]) for k in ("Op", "Condition", "Trigger")})
            if effect["Op"] not in OPS:
                raise ValueError(effect["Op"])
            effects.append(effect)
        cards[key] = dict(name=row["Name"], effects=effects, mode=short(row["CopyMode"]),
                          fields=index["CardFieldBase"] | row["Fields"], changes=row["Fields"])
    return cards


@dataclass(frozen=True)
class Policy:
    order: str = "forward"             # forward, reverse, pooled (adds before factors)
    edition: str = "after"             # timing of Galaxy relative to its own body
    copy: str = "live"                 # live vs start-of-event ability state
    copy_edition: str = "none"         # candidate target attachments copied with body
    copy_write: str = "unknown"        # owner of copied growth writes
    repeat: str = "immediate"          # immediate or end of traversal, one body replay
    growth: str = "next"               # before own score, after own score, end of event
    leftmost_copy_edition: str | None = None  # None uses the common copy rule
    repeat_scope: str = "body"         # what a single GalaxyRetrigger hit dispatches
    copy_target_retrigger: bool = False  # test a separate roll at the copying slot
    investment_gate: str = "at_press"   # unresolved 50..59 boundary with a second payer
    investment_factor: str = "per_payer"  # alternative: one factor from the source

    def __post_init__(self):
        for k, allowed in dict(order=("forward","reverse","pooled"), edition=("before","after"),
                               copy=("live","snapshot"), copy_edition=("none","galaxy","silver","both"),
                               copy_write=("unknown","read_only","target"), repeat=("immediate","deferred"),
                               leftmost_copy_edition=(None,"none","galaxy","silver","both"),
                               repeat_scope=("body","slot","own_rows","score_ops","last_score_op"),
                               investment_gate=("at_press","per_charge"), investment_factor=("per_payer","per_source"),
                               growth=("before","after","next")).items():
            if getattr(self,k) not in allowed:
                raise ValueError(f"Invalid {k}: {getattr(self,k)}")
        if type(self.copy_target_retrigger) is not bool:
            raise ValueError("copy_target_retrigger must be a boolean")


def condition_key(condition, param, value):
    key = short(condition)
    if param != "None":
        key += "/" + param
    if value and short(condition) != "SettlementNumberEquals":
        key += "/" + format(value, "g")
    return key


def units(rule, inputs):
    condition = short(rule["Condition"])
    value = rule["ConditionValue"]
    if condition == "None":
        count = 1
    elif condition == "SettlementNumberEquals":
        count = int(need(inputs, "settlement_number") == value)
    else:
        count = need(inputs.get("counts", {}), condition_key(condition, rule["ConditionParam"], value))
    if not isinstance(count, (int, float)) or not math.isfinite(count):
        raise ValueError("A condition needs a finite measured count or a 0/1 predicate")
    threshold = rule.get("ConditionThreshold", rule.get("Threshold", 0))
    return math.floor(max(0, count) / rule["PerUnit"]) if count >= threshold else 0


def value_of(rule, scene, draw):
    quantity = units(rule, scene)
    if not quantity:
        return None
    for gate in rule["AdditionalConditions"]:
        if (units(gate, scene) > 0) == gate["bInvert"]:
            return None
    if rule["Probability"] < 1:
        per_unit = rule["bRollProbabilityPerUnit"]
        trials = quantity if per_unit else 1
        hits = draw("hits", trials)
        if type(hits) is not int:
            raise ValueError("hits must be an integer")
        if hits == 0:
            return None
        if per_unit:
            quantity = hits
    value = rule["Value"] * (quantity if rule["bScaleValueWithUnitCount"] else 1)
    if rule["MaxValue"] > 0:
        value = min(value, rule["MaxValue"])
    return value + int(rule["Op"] == "XMult" and rule["bAddBaseOneForXMult"])


def building_repeat_count(flow, per, extra, gate):
    if per <= 0 or min(flow, extra) < 0 or gate not in ("positive_base", "eligible"):
        raise ValueError("invalid building-repeat parameters")
    base = math.floor(flow / per)
    return base + (extra if base or gate == "eligible" else 0)


def building_events(buildings):
    """One row per building in this hand, after resolved type and flow modifiers."""
    rows = []
    ids = set()
    for b in buildings:
        uid = need(b,"id")
        if uid in ids:
            raise ValueError("duplicate building instance in one settlement")
        ids.add(uid)
        types = need(b,"types")
        if not isinstance(types,list) or not all(isinstance(t,str) for t in types):
            raise ValueError("types must list the effective building types")
        attachments = b.get("attach",[])
        if "GalaxyRetrigger" in attachments:
            raise ValueError("GalaxyRetrigger belongs to a strategy, not a building")
        if "settlements" in b:
            count = b["settlements"]
            if "extra_settlements" in b or "base_settlements" in b or "flow_per_repeat" in b:
                raise ValueError("use either the final building count or its inputs")
        else:
            extra = b.get("extra_settlements",0)
            if type(extra) is not int or extra < 0:
                raise ValueError("extra_settlements must be a nonnegative integer")
            if "flow_per_repeat" in b:
                if "base_settlements" in b:
                    raise ValueError("ambiguous base settlement count")
                count = building_repeat_count(need(b,"flow"),b["flow_per_repeat"],extra,"eligible")
            else:
                base_count = need(b,"base_settlements")
                if type(base_count) is not int or base_count < 0:
                    raise ValueError("base_settlements must be a nonnegative integer")
                count = base_count+extra
        if type(count) is not int or count < 0:
            raise ValueError("building settlements must be a nonnegative integer")
        rows.append(dict(id=uid,types=types,settlements=count,shiny_money=count if "Shiny" in attachments else 0))
    return rows


def ability_slot(cards,rack,i):
    mode = cards[rack[i]["card"]]["mode"]
    if mode == "Leftmost":
        return 0
    if mode == "RightAdjacent":
        return i+1
    return i


def enter_blind(cards,rack,states,blind,events):
    """Apply a genuine blind entry once, in bottom-to-top order, on private lists."""
    removed = []
    i = 0
    while i < len(rack):
        state = states[i]
        if state.get("entered_blind") != blind:
            state["entered_blind"] = blind
            state.pop("investment",None)
            src = ability_slot(cards,rack,i)
            if src < len(rack):
                rate = cards[rack[src]["card"]]["fields"]["BlindStartConsumeRightSellValueMult"]
                if rate and src != i:
                    raise Missing("copying OniWarrior's blind-entry removal is unresolved")
                if rate and i+1 < len(rack):
                    victim = rack[i+1]
                    if (i+2 < len(rack) and states[i+1].get("entered_blind") != blind and
                            cards[victim["card"]]["fields"]["BlindStartConsumeRightSellValueMult"]):
                        raise Missing("competing blind-entry removals have unresolved priority")
                    price = need(victim,"sell_value")
                    if type(price) is not int or price < 0:
                        raise ValueError("OniWarrior requires the instance's current nonnegative sell value")
                    delta = price*rate
                    state["Mult"] += delta
                    removed.append(dict(slot=i+1,instance_id=victim.get("instance_id"),card=victim["card"],sell_value=price))
                    events.append(dict(slot=i,op="ConsumeRight",target=removed[-1],mult_growth=delta))
                    del rack[i+1], states[i+1]
        i += 1
    return removed


def investment_on_press(cards,rack,states,scene,policy,events):
    """Return per-holder factors and payment. The scene and its input wallet are immutable."""
    factors = {}
    paid = 0
    factored = set()
    for i in range(len(rack)):
        src = ability_slot(cards,rack,i)
        fields = cards[rack[src]["card"]]["fields"] if src < len(rack) else {}
        threshold = fields.get("FirstSettlementInvestmentThreshold",0)
        record = states[i].get("investment")
        if not threshold and not record:
            continue
        blind = need(scene,"blind_id")
        if not blind:
            raise ValueError("blind_id must identify a single blind")
        if record and record["blind"] != blind:
            record = None
        if not threshold and not record:
            continue
        target = rack[src].get("instance_id",rack[src]["card"]) if src < len(rack) else None
        if record and (not threshold or record["target"] != target):
            raise Missing("investment holder changed targets during the blind")
        if src != i and not fields.get("bCanAbilityCopy",False):
            continue
        number = need(scene,"settlement_number")
        if not record:
            if number != 1:
                raise Missing("prior first-hand investment decision required for this instance")
            wallet = need(scene,"wallet")
            balance = wallet-paid
            eligible = (wallet if policy.investment_gate=="at_press" else balance) >= threshold
            record = {"blind":blind,"target":target,"active":eligible}
            states[i]["investment"] = record
            if eligible:
                cost = fields["FirstSettlementInvestmentCost"]
                if balance < cost:
                    raise Missing("funding additional investments with debt is unresolved")
                paid += cost
                events.append(dict(slot=i,source_slot=src,op="Invest",paid=cost))
        if record["active"] and (policy.investment_factor=="per_payer" or src not in factored):
            factors[i] = fields["FirstSettlementInvestmentXMult"]
            factored.add(src)
    return factors,paid


def evaluate(cards, scene, policy=Policy(), trace=False):
    """One explicit event. Missing observations abort the projection; no RNG is sampled."""
    rack = list(scene["rack"])
    event = scene.get("event", "OnSettlement")
    if event != "BlindEntered" and event not in {e["Trigger"] for c in cards.values() for e in c["effects"]}:
        raise ValueError(f"unknown event {event}")
    action = scene.get("settlement_action","commit")
    if action not in ("commit","preview") or (action=="preview" and event!="OnSettlement"):
        raise ValueError("settlement_action is commit or a settlement preview")
    states, starting = [], []
    for i, slot in enumerate(rack):
        c = cards[slot["card"]]
        fresh = {k: c["fields"]["Initial"+k] for k in ("Mult","Chips","XMult")}
        state = slot.get("state", {})
        if c["fields"]["BlindStartConsumeRightSellValueMult"] and event == "OnSettlement":
            if scene.get("blind_id") is None or state.get("entered_blind") != scene["blind_id"]:
                raise Missing("OniWarrior needs the post-entry rack and growth state for this blind")
        if (any(e["Op"].startswith("Grow") for e in c["effects"]) or c["fields"]["BlindStartConsumeRightSellValueMult"]) and not (
                scene.get("fresh_instances") is True or fresh.keys() <= state.keys()):
            raise Missing(f"slot {i} requires Mult/Chips/XMult state or explicit fresh_instances")
        states.append(fresh | state)
        starting.append(states[-1].copy())
    out = dict(chips=scene["base_chips"], mult=scene["base_mult"], money_delta=0,
               temporary_cards=[], draw_requests=0, zero_score=False)
    events, deferred_growth, deferred_repeat, factors = [], [], [], []
    upstream = set()
    calls = {}
    settlement = event == "OnSettlement"
    cached = policy.repeat_scope in ("score_ops","last_score_op")
    saved_ops = {}
    recording = False
    if event=="BlindEntered":
        blind = need(scene,"blind_id")
        if not blind:
            raise ValueError("blind_id must identify a single blind")
        out["removed"] = enter_blind(cards,rack,states,blind,events)
    investments,paid = investment_on_press(cards,rack,states,scene,policy,events) if settlement else ({},0)
    out["money_delta"] -= paid
    buildings = None
    if settlement and "buildings" in scene:
        buildings = building_events(scene["buildings"])
        out["building_events"] = buildings
        out["money_delta"] += sum(b["shiny_money"] for b in buildings)
        counts = dict(scene.get("counts",{}))
        derived = {"TotalSettlementCount":sum(b["settlements"] for b in buildings)}
        for t in {t for b in buildings for t in b["types"]} | {"Entertainment"}:
            derived["BuildingTypeSettlementCount/"+t] = sum(b["settlements"] for b in buildings if t in b["types"])
        for slot in rack:
            for e in cards[slot["card"]]["effects"]:
                if e["Trigger"] == event and e["Condition"] == "BuildingSettlementThreshold":
                    kind, threshold = e["ConditionParam"], e["ConditionValue"]
                    key = condition_key(e["Condition"],kind,threshold)
                    derived[key] = sum(kind in b["types"] and b["settlements"] >= threshold for b in buildings)
        for key,v in derived.items():
            if key in counts and counts[key]!=v:
                raise ValueError(f"building event counts disagree with {key}")
        scene = scene | {"counts":counts | derived}

    def operation(i, src, op, amount, card_id=None, source_slot=None, origin="body"):
        if recording and op in ("AddChips","AddMult","XMult"):
            saved_ops[i].append((i,src,op,amount,card_id,source_slot,origin))
        if trace:
            events.append(dict(slot=i, source_slot=i if source_slot is None else source_slot,
                               origin=origin, ability=src, op=op, value=amount))
        if op == "AddMult":
            out["mult"] += amount
        elif op == "XMult":
            if policy.order == "pooled":
                factors.append(amount)
            else:
                out["mult"] *= amount
        elif op == "AddChips":
            out["chips"] += amount
        elif op == "AddMoney":
            out["money_delta"] += amount
        elif op == "DrawCards":
            out["draw_requests"] += int(amount)
        elif op == "GenerateTemporaryCard":
            out["temporary_cards"].extend([card_id] * int(amount))
        else:
            raise ValueError(op)

    def grow(i, op, delta):
        k = op[4:]
        # IceCream explicitly has a zero floor. Other negative persistent balances
        # have no established clamp; expose the boundary as unknown.
        new = states[i][k] + delta
        if new < 0 and rack[i]["card"] != "IceCream":
            raise Missing(f"unverified growth floor at slot {i} for {op}")
        states[i][k] = max(0, new)
        if trace:
            events.append(dict(slot=i, op=op, value=delta, state=states[i][k]))

    def draw(i, kind, maximum):
        key = f"{i}/{kind}"
        seq = need(scene.get("draws", {}), key)
        j = calls.get(key, 0)
        calls[key] = j+1
        if j >= len(seq):
            raise Missing(f"need recorded {key} draw at index {j} (range 0..{maximum})")
        v = seq[j]
        if not isinstance(v,(int,float)) or not math.isfinite(v) or not 0 <= v <= maximum:
            raise ValueError(f"{key} outside 0..{maximum}")
        return v

    def attachment(i, src, copied=False):
        scope = policy.copy_edition
        origin = "copied_attachment" if copied else "holder_attachment"
        if copied and cards[rack[i]["card"]]["mode"] == "Leftmost" and policy.leftmost_copy_edition is not None:
            scope = policy.leftmost_copy_edition
        for a in rack[src].get("attach", []):
            if copied and not (scope == a.lower() or (scope == "both" and a in ("Galaxy","Silver"))):
                continue
            if a == "Galaxy":
                operation(i, "Galaxy", "XMult", 1.5, source_slot=src, origin=origin)
            elif a == "Hologram":
                operation(i, "Hologram", "AddMult", 1, source_slot=src, origin=origin)
            elif a == "Silver":
                operation(i, "Silver", "AddChips", 50, source_slot=src, origin=origin)
            elif a not in ("NegativeFilm", "GalaxyRetrigger"):
                raise Missing(f"unimplemented attachment {a}")

    def run_body(i, own_rows_only=False):
        src = i
        card = cards[rack[i]["card"]]
        if card["mode"] != "None" and not own_rows_only:
            src = ability_slot(cards,rack,i)
            if src >= len(rack):
                return
            target = cards[rack[src]["card"]]
            if target["mode"] != "None":
                raise Missing("copy-of-copy or cycle requires separate dispatch evidence")
            if not target["fields"]["bCanAbilityCopy"]:
                return
            card = target
        copied = src != i
        origin = "copied_body" if copied else "body"
        src_id = rack[src]["card"]
        # Board/hand/economy modifiers are already reflected in declared input counts.
        # Intrinsically score-affecting unknown bodies cannot be skipped.
        blocked = {k for k in card["changes"] if FAMILY[k] == "other_score" and k not in EVENT_FIELDS}
        if blocked and not own_rows_only:
            raise Missing(f"{src_id} requires special handler for {sorted(blocked)}")
        for k in card["changes"]:
            if FAMILY[k] not in ("identity","initial_state","scoring","other_score"):
                if scene.get("board_and_hand_resolved") is not True:
                    raise Missing(f"{src_id}.{k}: requires pre-resolved board/hand/event inputs")
                upstream.add(f"{src_id}.{k}")
        if event != "OnSettlement" and set(card["changes"])-EVENT_FIELDS-{
                "JokerType","InitialMult","InitialXMult","InitialChips","ZeroScoreOnSettlementNumber",
                "RandomSettlementMultMax"}:
            raise Missing(f"{src_id}: special non-settlement event effects outside projection")
        if copied and settlement and policy.edition == "before":
            attachment(i, src, True)
        normal, changes = [], []
        for e in card["effects"]:
            if e["Trigger"] != event:
                continue
            inputs = scene
            if settlement and "wallet" in scene and (e["Condition"]=="Money" or any(short(g["Condition"])=="Money" for g in e["AdditionalConditions"])):
                inputs = scene | {"counts":scene.get("counts",{}) | {"Money":scene["wallet"]-paid}}
            v = value_of(e, inputs, lambda kind, maximum: draw(i,kind,maximum))
            if v is None:
                continue
            if e["Op"].startswith("Grow"):
                if copied and v and policy.copy_write == "unknown":
                    # Copying the accumulated bonus and duplicating its growth side effect
                    # are separate questions. No source for a copied persistent write.
                    raise Missing("copied growth write ownership is unresolved")
                if not copied or policy.copy_write == "target":
                    changes.append((src,e["Op"],v))
            else:
                normal.append((i,src_id,e["Op"],v,e["GeneratedCardID"],src,origin))
        if policy.growth == "before":
            for change in changes:
                grow(*change)
        if settlement and not own_rows_only:
            state = starting[src] if copied and policy.copy == "snapshot" else states[src]
            if i in investments:
                operation(i,src_id,"XMult",investments[i],source_slot=src,origin=origin)
            champion = card["fields"]["HighestSettlementEntertainmentMult"]
            if champion:
                if buildings is None:
                    raise Missing("BoxOfficeChampion requires this hand's per-building settlement counts")
                highest = max((b["settlements"] for b in buildings if "Entertainment" in b["types"]),default=0)
                if highest:
                    operation(i,src_id,"AddMult",highest*champion,source_slot=src,origin=origin)
            for k,op,neutral in (("Chips","AddChips",0),("Mult","AddMult",0),("XMult","XMult",1)):
                if state[k] != neutral:
                    operation(i,src_id,op,state[k],source_slot=src,origin=origin)
            cap = card["fields"]["RandomSettlementMultMax"]
            if cap:
                operation(i,src_id,"AddMult",draw(i,"random_mult",cap),source_slot=src,origin=origin)
            zero = card["fields"]["ZeroScoreOnSettlementNumber"]
            if zero and need(scene,"settlement_number") == zero:
                out["zero_score"] = True
        for args in normal:
            operation(*args)
        if policy.growth == "after" or (not settlement and policy.growth == "next"):
            for change in changes:
                grow(*change)
        elif policy.growth == "next":
            deferred_growth.extend(changes)
        if copied and settlement and policy.edition == "after":
            attachment(i,src,True)

    def replay(i,trigger_slot):
        if trace:
            events.append(dict(slot=i, source_slot=trigger_slot, op="GalaxyRetriggerReplay", scope=policy.repeat_scope))
        if cached:
            ops = saved_ops[i]
            if policy.repeat_scope == "last_score_op":
                ops = ops[-1:]
            for args in ops:
                operation(*args)
            return
        full_slot = policy.repeat_scope == "slot"
        if full_slot and policy.edition == "before":
            attachment(i,i)
        run_body(i,own_rows_only=policy.repeat_scope == "own_rows")
        if full_slot and policy.edition == "after":
            attachment(i,i)

    indices = range(len(rack)-1,-1,-1) if policy.order == "reverse" else range(len(rack))
    if event=="BlindEntered":
        indices = ()
    for i in indices:
        if settlement and policy.edition == "before":
            attachment(i,i)
        rolls = []
        if settlement and "GalaxyRetrigger" in rack[i].get("attach", []):
            rolls.append(("retrigger",i))
        if settlement and policy.copy_target_retrigger:
            target = ability_slot(cards,rack,i)
            if target != i and target < len(rack) and "GalaxyRetrigger" in rack[target].get("attach", []):
                if cards[rack[target]["card"]]["fields"]["bCanAbilityCopy"]:
                    rolls.append(("target_retrigger",target))
        recording = cached and bool(rolls)
        if recording:
            saved_ops[i] = []
        run_body(i)
        recording = False
        if settlement and policy.edition == "after":
            attachment(i,i)
        for kind,source_slot in rolls:
            hit = draw(i,kind,1)
            if hit not in (0,1):
                raise ValueError("retrigger must be 0 or 1")
            if trace:
                events.append(dict(slot=i, source_slot=source_slot, op="GalaxyRetriggerRoll", hit=hit))
            if hit:
                if states[i].get("investment",{}).get("active") and states[i]["investment"]["blind"]==scene.get("blind_id"):
                    raise Missing("GalaxyRetrigger on an active investment requires separate payment/replay evidence")
                if policy.repeat == "immediate":
                    replay(i,source_slot)
                else:
                    deferred_repeat.append((i,source_slot))
    for i,source_slot in deferred_repeat:
        replay(i,source_slot)
    for change in deferred_growth:
        grow(*change)
    for f in factors:
        out["mult"] *= f
    if settlement:
        steel = scene.get("held_steel",0)
        if type(steel) is not int or steel < 0:
            raise ValueError("held_steel must be a nonnegative count")
        out["mult"] *= 1.5**steel
        out["score_before_rounding"] = 0 if out["zero_score"] else out["chips"] * out["mult"]
    if action=="preview":
        out["projected_money_delta"] = out["money_delta"]
        out["money_delta"] = 0
        states = starting
    out["states"] = states
    out["rack_after"] = [slot | {"state":state} for slot,state in zip(rack,states)]
    if "wallet" in scene:
        out["wallet_after"] = scene["wallet"] + out["money_delta"]
    out["pre_resolved_fields"] = sorted(upstream)
    if trace:
        out["candidate_events"] = events
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario",type=Path)
    args = parser.parse_args()
    data = read(args.scenario)
    policy = Policy(**data.get("policy", {}))
    try:
        result = dict(status="candidate",policy=asdict(policy),result=evaluate(catalog(),data,policy,True))
    except Missing as exc:
        result = dict(status="underdetermined", reason=str(exc))
    print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
