"""Score visible discard alternatives before the hand is exhausted."""
from typing import NamedTuple

from card_model import abilities, kind
from v90 import CentralBranch, effects, identity, name, rule_settlement
from v91 import estimate_payment
from v94 import known_pile, trial_after


class Roll(CentralBranch):
    def __init__(self, fraction):
        self.fraction = fraction

    def randint(self, low, high):
        # Older panel runtimes request the die through randint.
        if (low, high) == (0, 3):
            return low + self.fraction * (high - low)
        return super().randint(low, high)

    def uniform(self, low, high):
        if (low, high) == (0, 3):
            return low + self.fraction * (high - low)
        return super().uniform(low, high)


ROLLS = (Roll(0), Roll(.5), Roll(1))


class Scores(NamedTuple):
    low: int
    middle: int
    high: int

    def reach(self, needed):
        # Relative position in the die interval, not a measured probability.
        if self.high < 0:
            return 0.
        if self.low >= needed:
            return 1.
        if self.high <= needed:
            return 0.
        return (self.high - needed) / (self.high - self.low)


def scores(board, has_die):
    if not has_die:
        central = estimate_payment(board)[0]["score"]
        return Scores(central, central, central)
    values = []
    for branch in ROLLS:
        trial = dict(board, draw=[], draw_sequence=[])
        for zone in ("buildings", "hand", "permanent", "rack"):
            trial[zone] = [dict(card) for card in board[zone]]
        if board.get("settlements"):
            for owner, source in abilities(trial["rack"]):
                if name(source) == "BigSpender" and (source.get("bBlindInvestmentActive")
                        or source.get("invested") or source.get("BlindXMultBonus", 0) > 0):
                    owner["bBlindInvestmentActive"] = True
        values.append(rule_settlement(trial, branch)["score"])
    return Scores(*values)


def score_goal(board, direct):
    bank = board["CurrentBlindScore"]
    needed = board["BlindTargetScore"] - bank
    if needed > 0:
        return needed
    for mark in (100_000_000, 1_100_000_000):
        if bank < mark <= bank + max(0, direct.high) * board["PlaysLeft"]:
            return mark - bank
    return 0


def compare_exchange(state, legal, proposed, has_die):
    b = state["board"]
    if b.get("boss") == "DisposalFee" or not b["DiscardsLeft"]:
        return None
    singles = [m for m in legal if m[0] == "discard" and len(m) == 2]
    if len(singles) != 1 or proposed[0] not in ("place", "flow", "settle"):
        return None
    swap = singles[0]
    if proposed[0] != "settle" and proposed[1] != swap[1]:
        return None
    last = next((c for c in b["hand"] if identity(c) == swap[1]), None)
    if last is None:
        return None
    pile = known_pile(b)
    if pile is None or len(pile) != b.get("draw_count"):
        return None
    # The first single-building swap can replace a permanent edition at random.
    # Preserve an existing edition rather than pricing an unknown replacement.
    if not b.get("DiscardActions") and kind(last) == "Building" and effects(last):
        return None

    direct = b if proposed[0] == "settle" else trial_after(state, pile, proposed).s["board"]
    before = scores(direct, has_die)
    needed = score_goal(b, before)
    env = trial_after(state, pile, swap)
    swapped = env.s["board"]
    incoming = identity(pile[0]) if pile else None
    visible_ids = {identity(c) for c in b["hand"] if identity(c) != swap[1]}
    if incoming is not None:
        visible_ids.add(incoming)
    original = None
    if not b.get("DiscardActions") and kind(last) == "Building":
        original = next((c for c in b["permanent"] if identity(c) == swap[1]), None)

    def visible(board):
        # Unknown generated or randomized cards are priced on the next real frame.
        return dict(board, hand=[c for c in board["hand"] if identity(c) in visible_ids],
                    permanent=[original if original is not None and identity(c) == swap[1] else c
                               for c in board["permanent"]])

    def rank(value):
        return value.high >= 0, value.reach(needed), value.middle, value.low

    best = scores(visible(swapped), has_die)
    best_board, follow = swapped, None
    for move in env.play_actions():
        if move[0] not in ("place", "flow") or move[1] != incoming:
            continue
        branch = env.fork()
        branch.step(move)
        trial = branch.s["board"]
        value = scores(visible(trial), has_die)
        if rank(value) > rank(best):
            best, best_board, follow = value, trial, move
    if best.high < 0 or best.reach(needed) < before.reach(needed):
        return None

    rack = {name(src) for _, src in abilities(b["rack"])}
    costly = bool(rack & {"GreenJoker", "Ramen"}) or (
        "DelayedGratification" in rack and not b.get("DiscardActions"))
    cash_gain = best_board["Money"] - direct["Money"]
    rescues = needed > 0 and best.reach(needed) > before.reach(needed) + .03
    stronger = best.middle > max(1, before.middle) * (1.08 if costly else 1.04)
    # A permanent debuff needs a scoring benefit as well as a coin. Once the
    # floor clears, a cost-free swap may instead collect the shop payout.
    both_clear = before.low >= needed and best.low >= needed
    economy = cash_gain > 0 and both_clear and (
        best.middle > before.middle * 1.04 if costly else best.middle >= before.middle * .95)
    if rescues or economy or (stronger and (not both_clear or not costly)):
        return swap, follow
    return None
