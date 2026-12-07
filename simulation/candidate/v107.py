"""Use spare discards at a paying street shop independently of the die."""
from copy import copy

from card_model import abilities, kind
from dice_exchange import scores
from v90 import effects, identity, name
from v91 import active_building, affordable_discards
from v94 import known_pile, trial_after
from v106 import Policy as PreviousPolicy, TRAINER_PROFILE


def cash_exchange(state, moves, proposed, finish):
    b = state["board"]
    bank, target = b["CurrentBlindScore"], b["BlindTargetScore"]
    booked = bank >= target and finish
    ending = booked and proposed == ("finish",)
    if proposed[0] not in ("finish", "settle", "place", "flow"):
        return None
    if proposed[0] in ("place", "flow"):
        if len(moves) != 1 or moves[0][1] != proposed[1]:
            return None
    if proposed == ("finish",) and not booked:
        return None
    pile = known_pile(b)
    if pile is None or len(pile) != b.get("draw_count"):
        return None
    hand = {identity(c): c for c in b["hand"]}
    die = any(name(src) == "ViralHit" for _,src in abilities(b["rack"]))
    if not ending:
        direct = b if proposed == ("settle",) else trial_after(state, pile, proposed).s["board"]
        old = scores(direct, die)
        need = max(0, target-bank)
        if not booked and (old.low < max(1, 2*need) or not b["buildings"]):
            return None
        # Keep a reachable scoring milestone when the original play continues.
        contest = any(bank < mark <= bank + max(0, old.high)*b["PlaysLeft"]
                      for mark in (100_000_000, 1_100_000_000))
    best = None
    for move in moves:
        card = hand[move[1]]
        if not b.get("DiscardActions") and kind(card) == "Building" and effects(card):
            continue
        if not ending and (name(card) == "StreetShop" or effects(card)):
            continue
        swapped = trial_after(state, pile, move).s["board"]
        gain = swapped["Money"] - (b["Money"] if ending else direct["Money"])
        if gain <= 0:
            continue
        if not ending:
            # Only count retained instances and the publicly declared top card.
            seen = set(hand) - {move[1]}
            if pile:
                seen.add(identity(pile[0]))
            public = dict(swapped, hand=[c for c in swapped["hand"] if identity(c) in seen])
            alt = scores(public, die)
            if not booked and (alt.low < max(1, 2*need) or alt.low < scores(b, die).low):
                continue
            if (contest and alt.low < old.low) or alt.high < 0:
                continue
        rank = (gain, not effects(card), kind(card) != "Building" or not b.get("DiscardActions"))
        if best is None or rank > best[0]:
            best = rank, move
    return best[1] if best else None


class Policy(PreviousPolicy):
    def choose(self, state, legal):
        if state.get("phase") != "play" or not legal:
            return super().choose(state, legal)
        b = state["board"]
        moves = [a for a in legal if a[0] == "discard" and len(a) == 2]
        if (not moves or not b["DiscardsLeft"] or b["CurrentBlindScore"] >= 1_100_000_000
                or b["BlindTargetScore"] == 2_147_483_647 or not affordable_discards(b)
                or not any(name(c) == "StreetShop" and active_building(c) for c in b["buildings"])):
            return super().choose(state, legal)
        probe = copy(self)
        if getattr(self, "record", None):
            probe.record = (self.record[0], list(self.record[1]))
        action = super(Policy, probe).choose(state, legal)
        alternate = cash_exchange(state, moves, action, ("finish",) in legal)
        if alternate is None:
            self.__dict__.update(probe.__dict__)
            return action
        self.remember(state)
        self.closing = self.after_exchange = self.exchange_follow = None
        self.score_range = None
        return alternate
