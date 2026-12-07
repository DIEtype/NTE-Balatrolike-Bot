"""Per-instance joker readings exposed at the policy boundary."""
from math import isclose, isfinite

JOKER_READINGS_VERSION = 2


def _live_readings(artifact):
    raw = artifact["state"]
    # The collector can extend its existing roster or supply a same-frame list.
    rows = raw.get("jokers", artifact.get("jokers", raw.get("Jokers")))
    readings = {}
    if not isinstance(rows, list):
        return readings
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            continue
        uid = row["id"].casefold()
        if uid in readings or not isinstance(row.get("card"), str):
            readings[uid] = None
            continue
        values = {}
        for key in ("value", "mult"):
            n = row.get(key)
            values[key] = n if type(n) is int or (type(n) is float and isfinite(n)) else None
        n = row.get("counter")
        values["counter"] = n if type(n) is int else None
        readings[uid] = (row["card"].casefold(), values)
    return readings


def _simulated_readings(rack):
    from card_model import cfg

    readings = {}
    for card in rack:
        rules = cfg(card)
        # These are the card's own additive and multiplicative values before
        # conditional settlement effects, editions and copying are resolved.
        value = max(0, rules["InitialMult"] + card.get("PermanentMultBonus", 0) + card.get("PendingMultBonus", 0))
        mult = max(1, rules["InitialXMult"] + card.get("PermanentXMultBonus", 0) + card.get("PendingXMultBonus", 0))
        readings[card["InstanceID"].casefold()] = (card["CardID"].casefold(), dict(value=value, mult=mult, counter=None))
    return readings


def _align_live_growth(readings, board_rack, rack):
    """Represent the observed intrinsic totals in the simulator's growth fields."""
    from card_model import CARDS, name

    by_id = {c["id"].casefold(): c for c in rack}
    for card in board_rack:
        uid = card["InstanceID"].casefold()
        row = readings.get(uid)
        stored = by_id.get(uid)
        if not row or not stored or row[0] != card["CardID"].casefold() or row[0] != stored["card"].casefold():
            continue
        if card.get("boss_sealed") or (row[1]["value"] is None and row[1]["mult"] is None):
            continue
        rule = CARDS[name(card)]
        props = rule["props"]
        growth = {effect["Op"] for effect in rule["effects"]}
        if props.get("BlindStartConsumeRightSellValueMult"):
            growth.add("GrowMult")
        for key, stat, floor in (("value", "Mult", 0), ("mult", "XMult", 1)):
            total = row[1][key]
            if "Grow" + stat not in growth or total is None or total < floor:
                continue
            permanent_key, pending_key = "Permanent" + stat + "Bonus", "Pending" + stat + "Bonus"
            pending = card.get(pending_key, stored.get(pending_key, 0))
            permanent = card.get(permanent_key, stored.get(permanent_key, 0))
            if not all(type(n) in (int, float) and isfinite(n) for n in (pending, permanent)):
                continue
            base = props["Initial" + stat]
            # Keep a known split (including latent decay below the displayed floor).
            # With a conflicting total at the floor, only its boundary is observable.
            if not isclose(max(floor, base + permanent + pending), total, rel_tol=1e-7, abs_tol=1e-7):
                permanent = total - base - pending
            row[1].update({pending_key: pending, permanent_key: permanent})


def publish_joker_readings(state, *, artifact=None, align_growth=True):
    """Annotate a detached policy observation. Engine state retains its growth."""
    from card_campaign import GROWTH

    board_rack = (state.get("board") or {}).get("rack") or []
    playing = state["phase"] == "play"
    readings = {}
    if playing:
        readings = _simulated_readings(board_rack) if artifact is None else _live_readings(artifact)
        if artifact is not None and readings and align_growth:
            _align_live_growth(readings, board_rack, state["rack"])
    unknown = dict(value=None, mult=None, counter=None)
    for rack, id_key, name_key in ((state["rack"], "id", "card"), (board_rack, "InstanceID", "CardID")):
        for card in rack:
            if not playing:
                for key in (*GROWTH, "PendingTriggerCount", "PermanentTriggerCount", "BlindXMultBonus"):
                    card.pop(key, None)
            row = readings.get(card[id_key].casefold())
            card.update(row[1] if row and row[0] == card[name_key].casefold() else unknown)
