"""Black Feather N10. Protect held steel and price optional shop spending."""
from copy import copy

from card_model import kind
from v90 import TRAINER_PROFILE, effects, identity, name, sim_place
from v91 import Policy as PreviousPolicy, affordable_discards, estimate_payment, street_action


class Policy(PreviousPolicy):
    def market(self, state, groups, phase):
        if phase != "shop":
            return super().market(state, groups, phase)
        shop = state.get("shop") or {}
        packs = {identity(card): card for card in shop.get("packs") or []}
        hologram = any(name(card) == "HologramProjection" for card in state.get("rack") or [])
        offers = []
        for action in groups["buy_pack"]:
            card = packs.get(action[1], {})
            pack = name(card)
            price = card.get("price")
            if "Joker" in pack:
                offers.append(action)
            elif ("Building" in pack or pack.startswith("PackThemeBox")) and (
                price == 0 or hologram and price is not None and price <= 2
                and len(state.get("deck") or []) <= 10
            ):
                offers.append(action)
        groups = groups.copy()
        groups["buy_pack"] = offers
        proposed = super().market(state, groups, phase)
        if proposed[0] != "reroll" or not (shop.get("quote") or 0):
            return proposed
        # A paid search reveals real demand. Count at most one comparable search
        # per remaining shop before the boss and leave cash for the next face-up card.
        remaining_shops = max(0, 24 - self.stage)
        coupon_ids = {a[1]: a for a in groups["buy_coupon"]}
        for card in shop.get("coupons") or []:
            if name(card) != "CouponRerollPlus" or identity(card) not in coupon_ids:
                continue
            price = card.get("price")
            if price is None:
                continue
            current_base = shop.get("regular")
            if current_base is None:
                current_base = max(0, shop["quote"] - (shop.get("spent") or 0))
            saving = min(3, current_base)
            # A separate free-first-refresh ability already covers one search per shop.
            free_first = any(name(c) == "ComparisonShopper" for c in state.get("rack") or [])
            projected = saving * (1 + (0 if free_first else remaining_shops // 2))
            if projected >= price and state["cash"] - price >= 12:
                return coupon_ids[identity(card)]
        return proposed

    def choose(self, state, legal):
        if state.get("phase") != "play" or not legal:
            return super().choose(state, legal)
        board = state["board"]
        steel = {identity(c): c for c in board["hand"] if kind(c) == "Building" and 7 in effects(c)}
        retained = [a for a in legal if not (
            a[0] == "place" and a[1] in steel or a[0] == "discard" and any(uid in steel for uid in a[1:])
        )] if steel else legal
        if not retained:
            return super().choose(state, legal)

        last_chance = bool(steel and board["PlaysLeft"] == 1 and
                           board["CurrentBlindScore"] < board["BlindTargetScore"])
        probe = copy(self) if last_chance else self
        if last_chance and getattr(self, "record", None):
            probe.record = (self.record[0], list(self.record[1]))
        proposed = super(Policy, probe).choose(state, retained)

        if last_chance and proposed[0] == "settle":
            needed = board["BlindTargetScore"] - board["CurrentBlindScore"]
            if estimate_payment(board)[0]["score"] < needed:
                best_score, best = needed - 1, None
                for action in legal:
                    if action[0] == "place" and action[1] in steel:
                        trial = sim_place(board, action, steel[action[1]])
                        points = estimate_payment(trial)[0]["score"]
                        if points > best_score:
                            best_score, best = points, action
                if best is not None:
                    return best
        if last_chance:
            self.__dict__.update(probe.__dict__)

        # If a tactical swap is needed despite its scoring penalty, placing
        # StreetShop first collects the shop income on that same swap.
        if (proposed[0] == "discard" and not board["buildings"] and not board.get("DiscardActions")
                and board["PlaysLeft"] > 1 and not affordable_discards(board)
                and board.get("boss") != "DisposalFee"):
            placed = street_action(board, retained, proposed, False, False, 0)
            if placed:
                return placed
        return proposed

