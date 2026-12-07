"""Compare prospective shop layouts to the scoring order the player already owns."""
from card_model import abilities
from v90 import ai_rack, identity, name
from v91 import estimate_payment
from v107 import Policy as Prior, TRAINER_PROFILE


class Policy(Prior):
    def _observe_shop_growth(self, state):
        shop = state["shop"]
        spent = shop.get("spent")
        if spent is None:
            return
        token = (state["act"], state["blind"])
        previous = getattr(self, "_refresh_progress", None)
        old_counts = previous[2] if previous and previous[0] == token and previous[1] <= spent else {}
        tracked = {}
        for card in state["rack"]:
            if name(card) != "WelcomeBack":
                continue
            uid = identity(card)
            saved = self.growth.get(uid, {})
            visible = card.get("value")
            if visible is None:
                visible = (card.get("PermanentMultBonus") or 0) + (card.get("PendingMultBonus") or 0)
            value = max(visible, saved.get("PermanentMultBonus", 0))
            if uid in old_counts:
                value = max(value, old_counts[uid] + .3 * (spent-previous[1]))
            self.growth[uid] = dict(saved, PermanentMultBonus=value)
            tracked[uid] = value
        self._refresh_progress = token, spent, tracked

    def market(self, state, groups, phase):
        if phase == "shop":
            self._observe_shop_growth(state)
        rack = state.get("rack") or []
        self._held_order = [identity(c) for c in rack]
        self._layout_cache = {}
        action = super().market(state, groups, phase)
        if (phase != "shop" or action[0] != "reroll" or not groups["skip_shop"]
                or not self.recent_board or not self.recent_board.get("buildings")):
            return action
        quote = state["shop"].get("quote")
        if not quote:
            return action
        hydrated = [dict(c, **self.growth.get(identity(c), {})) for c in rack]
        rebates = 2 * sum(name(source)=="Consumerism" for _,source in abilities(
            [ai_rack(c,i) for i,c in enumerate(hydrated)]))
        net = max(0, quote-rebates)
        if net and state["cash"]-net < 25:
            base_state = dict(state, rack=hydrated)
            _, margin = self.budget_value(hydrated, state["cash"], base_state)
            if margin >= 1:
                return groups["skip_shop"][0]
        return action

    def budget_value(self, items, cash, state):
        self._pricing_cash = cash
        try:
            return super().budget_value(items, cash, state)
        finally:
            self._pricing_cash = None

    def ordered(self, items, state):
        heuristic = super().ordered(items, state)
        cash = getattr(self, "_pricing_cash", None)
        board = self.recent_board
        if (cash is None or not board or not board.get("buildings")
                or not any(name(c) in ("Blueprint", "Brainstorm") for c in items)):
            return heuristic
        by_id = {identity(c):c for c in items}
        held = getattr(self, "_held_order", ())
        ids = [uid for uid in held if uid in by_id]
        ids.extend(uid for uid in by_id if uid not in held)
        if ids == [identity(c) for c in heuristic]:
            return heuristic
        # A sale followed by a buy appends the new card. All surviving cards keep
        # their observed order. Both layouts are available to the panel.
        actual = [by_id[uid] for uid in ids]
        key = (tuple(ids),cash)
        cache = self._layout_cache
        if key not in cache:
            sample = dict(board, Money=cash, CurrentBlindType=0, boss=None,
                          CurrentBlindScore=0, settlements=0, PlaysLeft=2)
            def power(order):
                value = estimate_payment(sample,[ai_rack(c,i) for i,c in enumerate(order)])[0]
                return value["chips"] * value["mult"]
            cache[key] = power(actual) >= power(heuristic)
        return actual if cache[key] else heuristic
