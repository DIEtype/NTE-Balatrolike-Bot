"""Spend a tactical discard when it changes the scoring objective or earns useful income."""
from copy import copy

from card_model import kind
from v90 import TRAINER_PROFILE, identity, name
from v91 import active_building, affordable_discards
from v94 import GOAL, Policy as EconomyPolicy, known_pile, points, trial_after
from v96 import Policy as PreviousPolicy


def two_payments(state, pile, action):
    env = trial_after(state, pile, action)
    first = points(env.s["board"])
    if env.s["board"]["PlaysLeft"] == 1:
        return first
    env.step(("settle",))
    return env.s["board"]["CurrentBlindScore"] - state["board"]["CurrentBlindScore"] + points(env.s["board"])


class Policy(PreviousPolicy):
    def choose(self, state, legal):
        chosen = super().choose(state, legal)
        if state.get("phase") != "play" or chosen[0] != "discard" or len(chosen) != 2:
            return chosen
        b = state["board"]
        if (state["act"] - 1) * 3 + state["blind"] + 1 < 24 or b["CurrentBlindScore"] >= b["BlindTargetScore"]:
            return chosen
        card = next((c for c in b["hand"] if identity(c) == chosen[1]), None)
        if card is None or kind(card) != "Empower" or not any(a[:2] == ("flow",chosen[1]) for a in legal):
            return chosen
        profitable = affordable_discards(b) and any(name(c) == "StreetShop" and active_building(c) for c in b["buildings"])
        if profitable:
            return chosen
        pile = known_pile(b)
        if not pile:
            return chosen
        probe = copy(self)
        if getattr(self,"record",None):
            probe.record = self.record[0],list(self.record[1])
        original = super(EconomyPolicy,probe).choose(state,legal)
        if original[:2] != ("flow",chosen[1]):
            return chosen
        normal = b["CurrentBlindScore"] + two_payments(state,pile,original)
        if normal < b["BlindTargetScore"]:
            return chosen
        # Preserve a chance to reach a genuinely higher score tier in this blind.
        exchanged = b["CurrentBlindScore"] + two_payments(state,pile,chosen)
        for threshold in (100_000_000, GOAL):
            if normal < threshold <= exchanged:
                return chosen
        self.__dict__.update(probe.__dict__)
        return original

