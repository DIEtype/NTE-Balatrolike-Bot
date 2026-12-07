"""Keep a scoring hand intact when a normal refill already reaches the visible pile."""
from card_model import abilities

from v90 import TRAINER_PROFILE, effects, identity, name
from v92 import Policy as PreviousPolicy


class Policy(PreviousPolicy):
    def choose(self, state, legal):
        if state.get("phase") == "play" and any(a[0] == "discard" for a in legal):
            b = state["board"]
            if any(name(source) == "GreenJoker" for _, source in abilities(b["rack"])):
                seq = b.get("draw_sequence")
                if seq is not None:
                    # A held steel card or an unusable card will still occupy a hand slot.
                    usable = {a[1] for a in legal if a[0] in ("place", "flow", "use")}
                    held = sum(identity(c) not in usable or 7 in effects(c) for c in b["hand"])
                    # Five is the ordinary refill size. Ignoring positive hand-size bonuses
                    # keeps this bound conservative. Fixed Supply draws three instead.
                    capacity = 3 if b.get("boss") == "FixedSupply" else max(0, 5 - held)
                    if not seq or b["PlaysLeft"] > 1 and len(seq) <= capacity:
                        legal = [a for a in legal if a[0] != "discard"] or legal
        return super().choose(state, legal)

