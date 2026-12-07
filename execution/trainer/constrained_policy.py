"""Shared action restrictions for the draw-aware Black Feather training profile."""

PROFILE = "black_feather_n10_draw_no_phantom_no_land_v1"


def permitted_actions(state, legal):
    from campaign import RULES

    shop, pack = state.get("shop") or {}, state.get("pack") or {}
    phantom_offers = {c["id"] for c in shop.get("offers", ()) if c["kind"] == "Phantom"}
    phantom_cards = {c["id"] for c in pack.get("candidates", ()) if c["kind"] == "Phantom"}
    if state.get("phase") == "pack" and RULES["packs"].get(pack.get("config"), {}).get("categories") == ["Phantom"]:
        yield from (a for a in legal if a == ("pack_skip",))
        return
    positions = {c["InstanceID"]: (c.get("GridX"), c.get("GridY"))
                 for c in (state.get("board") or {}).get("buildings", ())}
    for action in legal:
        op = action[0]
        if op == "move_building" and len(action) == 5 and positions.get(action[1]) != action[2:4]:
            continue
        if op in ("buy_plain_plot", "buy_high_value_plot"):
            continue
        if (op == "buy_card" and action[1] in phantom_offers
                or op == "pack_take" and action[1] in phantom_cards):
            continue
        yield action
