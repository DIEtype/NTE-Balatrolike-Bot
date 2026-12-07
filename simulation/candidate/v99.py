"""Keep the optional last action for income or an improvement in immediate survival."""
from copy import copy

from v90 import TRAINER_PROFILE, effects, identity, name
from v94 import points
from v98 import Policy as CurrentPolicy, spare_action


class Policy(CurrentPolicy):
    def choose(self, state, legal):
        if state.get("phase") != "play" or not legal:
            return super().choose(state, legal)
        b = state["board"]
        if not any(name(c) == "GreenJoker" for c in b["rack"]) or not b["hand"]:
            return super().choose(state, legal)
        probe = copy(self)
        if getattr(self, "record", None):
            probe.record = self.record[0], list(self.record[1])
        chosen = super(CurrentPolicy, probe).choose(state, legal)
        if chosen[0] in ("settle", "finish"):
            options = legal
            if b["CurrentBlindScore"] + points(b) >= b["BlindTargetScore"]:
                # Only the speculative extra placement for Green Joker is removed.
                # A paying stall and an upstream decision to play a card still stand.
                stalls = {identity(c) for c in b["hand"] if name(c) == "Takoyaki" and 19 not in effects(c)}
                options = [a for a in legal if a[0] != "place" or a[1] in stalls]
            alternative = spare_action(state, options)
            if alternative:
                return alternative
        self.__dict__.update(probe.__dict__)
        return chosen

