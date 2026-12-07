"""Stop adding paid steel to a deck that can already fill a whole hand with it."""
from v90 import TRAINER_PROFILE, effects, identity, name
from v95 import Policy as PreviousPolicy, hand_capacity


class Policy(PreviousPolicy):
    def market(self, state, groups, phase):
        deck = state.get("deck") or []
        steel = sum(c.get("kind") == "Building" and 7 in effects(c) for c in deck)
        if phase == "shop" and steel >= hand_capacity(state) and 2 * steel >= len(deck):
            has_shop = any(name(c) == "StreetShop" for c in deck)
            skip = {
                identity(c) for c in state["shop"].get("offers") or []
                if c.get("kind") == "Building" and 7 in effects(c) and (c.get("price") or 0) > 0
                and (name(c) != "StreetShop" or has_shop)
            }
            if skip:
                groups = groups.copy()
                groups["buy_card"] = [a for a in groups["buy_card"] if a[1] not in skip]
        return super().market(state, groups, phase)

