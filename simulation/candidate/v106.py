"""Black Feather N10: dice-aware settlement and last-card exchange."""
from copy import copy

from card_model import abilities
from dice_exchange import compare_exchange, scores
from v90 import name
from v94 import known_pile, trial_after
from v105 import Policy as PreviousPolicy, TRAINER_PROFILE


class Policy(PreviousPolicy):
    require_active_die = True

    def choose(self, state, legal):
        self.score_range = None
        if state.get("phase") != "play" or not legal:
            self.after_exchange = None
            return super().choose(state, legal)

        b = state["board"]
        has_die = any(name(source) == "ViralHit" for _, source in abilities(b["rack"]))
        if self.require_active_die and not has_die:
            self.after_exchange = None
            return super().choose(state, legal)
        singles = [m for m in legal if m[0] == "discard" and len(m) == 2]
        last_card = len(singles) == 1
        token = (state["act"], state["blind"], b.get("settlements"), b["CurrentBlindScore"])
        pending = getattr(self, "after_exchange", None)
        self.after_exchange = None
        if pending and pending[0] == token and pending[1] in legal and ("finish",) not in legal:
            pile = known_pile(b)
            if pile is not None and len(pile) == b.get("draw_count"):
                after = trial_after(state, pile, pending[1]).s["board"]
                current, improved = scores(b, has_die), scores(after, has_die)
                needed = max(0, b["BlindTargetScore"] - b["CurrentBlindScore"])
                if improved.high >= 0 and improved.reach(needed) >= current.reach(needed) and improved.middle > current.middle:
                    self.remember(state)
                    return pending[1]
        if not has_die and not last_card:
            return super().choose(state, legal)

        # Keep settlement-specific memory only when the proposal actually runs.
        probe = copy(self)
        if getattr(self, "record", None):
            probe.record = (self.record[0], list(self.record[1]))
        proposed = super(Policy, probe).choose(state, legal)
        if has_die and proposed[0] in ("settle", "place", "flow"):
            current = scores(b, True)
            probe.score_range = current
            if proposed[0] == "settle" and current.high < 0 and ("finish",) in legal:
                self.remember(state)
                self.score_range = current
                return ("finish",)

        if last_card:
            choice = compare_exchange(state, legal, proposed, has_die)
            if choice is not None:
                swap, follow = choice
                self.remember(state)
                self.score_range = probe.score_range
                self.after_exchange = (token, follow) if follow else None
                return swap

        # When even a low die already clears, keep the layout policy's plan.
        # For a contested final settlement, compare the legal ways to use the
        # current card, including a placement the old point estimate skipped.
        needed = b["BlindTargetScore"] - b["CurrentBlindScore"]
        if (has_die and b["PlaysLeft"] == 1 and needed > 0 and b["hand"]
                and proposed[0] in ("settle", "place", "flow") and probe.score_range.low < needed):
            pile = known_pile(b)
            if pile is not None and len(pile) == b.get("draw_count"):
                def rank(value):
                    return value.high >= 0, value.reach(needed), value.middle
                best = probe.score_range if proposed[0] == "settle" else scores(trial_after(state, pile, proposed).s["board"], True)
                move = proposed
                for option in legal:
                    if option[0] not in ("place", "flow") or option == proposed:
                        continue
                    if proposed[0] != "settle" and option[1] != proposed[1]:
                        continue
                    value = scores(trial_after(state, pile, option).s["board"], True)
                    if rank(value) > rank(best) and value.reach(needed) > best.reach(needed):
                        best, move = value, option
                if move != proposed:
                    self.remember(state)
                    self.score_range = probe.score_range
                    return move
        self.__dict__.update(probe.__dict__)
        return proposed
