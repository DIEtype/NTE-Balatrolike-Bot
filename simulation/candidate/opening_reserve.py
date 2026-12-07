"""Protect an earning wallet when an early purchase has no visible scoring upgrade."""
from v90 import effects, identity, name


class OpeningReserve:
    protect_duplicates = True
    protect_packs = True

    def market(self, state, groups, phase):
        if phase != "shop" or self.stage > 24:
            return super().market(state, groups, phase)
        rack = state["rack"]
        held = {name(c) for c in rack}
        cash = state["cash"]
        shop = state["shop"]
        blocked_cards = {identity(c) for c in shop.get("offers") or []
                         if self.protect_duplicates and c.get("kind") == "Joker" and name(c) in held and not effects(c)
                         and c.get("price", 0) > 0 and cash - c["price"] < 25}
        blocked_packs = set()
        if self.protect_packs and held & {"WorkingCapital", "Tycoon"} and len(rack) >= state.get("base_slots", 6):
            for box in shop.get("packs") or []:
                price = box.get("price") or 0
                if price > 0 and cash - price < 50 and "Joker" in name(box):
                    blocked_packs.add(identity(box))
        if blocked_cards or blocked_packs:
            shop = dict(shop, offers=[c for c in shop.get("offers") or [] if identity(c) not in blocked_cards],
                        packs=[c for c in shop.get("packs") or [] if identity(c) not in blocked_packs])
            state = dict(state, shop=shop)
        return super().market(state, groups, phase)

