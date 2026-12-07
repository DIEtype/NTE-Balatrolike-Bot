"""Recording policy for the seven-steel, maximum-target Sector Debt board."""
from difflib import SequenceMatcher
from itertools import combinations_with_replacement

from v90 import effects, identity, name
from v91 import estimate_payment
from v94 import hand_capacity, known_pile
from v103 import Policy as PreviousPolicy, TRAINER_PROFILE


TARGET = (1 << 31) - 1
SINGLE_LIMIT = 1 << 30

# These are card types. Rack and hand operations always use the current instance.
OPENING_ORDER = (
    "Tycoon StrengthInNumbers SpareRoom FullLoadLine PlayJoker GrandOpening "
    "InternalBidding WarmupShow ToolkitJoker TransitKing GluttonJoker MicroDistrict "
    "ParallelTransit MoreGuests GreedyJoker LustyJoker EcoNetwork EmptyLand "
    "GourmetFrenzy GoldenJoker ArrivalTraffic BigSpender WorkingCapital Blueprint "
    "RefinedLifestyle UrbanArtery EntertainmentSupremacy PuzzleGame HeadlineStar "
    "HologramProjection"
).split()

# Each row describes one complete arrangement relative to the starting rack.
# Each pair places its first card immediately before its second card in slot order.
LAYOUTS = (
    (("GrandOpening", "Blueprint"),),
    (("GrandOpening", "UrbanArtery"), ("BigSpender", "UrbanArtery")),
    (("SpareRoom", "UrbanArtery"), ("GrandOpening", "HeadlineStar")),
    (("SpareRoom", "UrbanArtery"), ("PlayJoker", "RefinedLifestyle")),
    (("RefinedLifestyle", "SpareRoom"), ("Blueprint", "RefinedLifestyle")),
)


def apply_layout(moves):
    order = OPENING_ORDER.copy()
    for card, following in moves:
        order.remove(card)
        order.insert(order.index(following), card)
    return order


ORDERS = [apply_layout(moves) for moves in LAYOUTS]


def next_reorder(current, desired, cards, legal):
    matches = SequenceMatcher(None, current, desired, autojunk=False).get_matching_blocks()
    keep = {card for _, start, count in matches for card in desired[start:start + count]}
    for j in reversed(range(len(desired))):
        card = desired[j]
        if card in keep:
            continue
        remaining = [item for item in current if item != card]
        slot = remaining.index(desired[j + 1]) if j + 1 < len(desired) else len(remaining)
        action = ("move_joker", identity(cards[card]), slot)
        if action in legal:
            return action
    return None


def collect_steel(state, legal):
    board = state["board"]
    hand = board["hand"]
    if not board["buildings"]:
        for card in hand:
            action = ("place", identity(card), 3, 3)
            if name(card) == "StreetShop" and 11 in effects(card) and action in legal:
                return action
    if not board["DiscardsLeft"] or sum(7 in effects(c) for c in hand) >= 7:
        return None
    pile = known_pile(board)
    if not pile or len(pile) != board.get("draw_count"):
        return None
    available = {a[1] for a in legal if a[0] == "discard" and len(a) == 2}
    fuel = [identity(card) for card in hand if identity(card) in available and 7 not in effects(card)]
    capacity = max(0, hand_capacity(state) - (len(hand) - len(fuel)))
    prefix = pile[:min(capacity, len(fuel), 16)]
    if fuel and len(fuel) <= 16 and any(7 in effects(card) for card in prefix):
        return ("discard", *fuel)
    return None


def layout_for_score(bank, left, scores):
    # The rehearsed path reaches the displayed target exactly. Reprice it
    # after every settlement so changes in money or the hand can redirect it.
    turn = len(ORDERS) - left
    if all(0 < score < SINGLE_LIMIT for score in scores[turn:]) and bank + sum(scores[turn:]) == TARGET:
        return turn
    safe = [i for i, score in enumerate(scores) if 0 < score < SINGLE_LIMIT]
    if not safe:
        return None
    # A changed live read may no longer admit an exact sum. Prefer the
    # smallest excess among clearing lines, then the smallest shortfall.
    lines = combinations_with_replacement(safe, left)
    def rank(line):
        excess = bank + sum(scores[i] for i in line) - TARGET
        return (excess < 0, abs(excess), len(set(line)), line)
    line = min(lines, key=rank)
    return turn if turn in line else line[0]


class Policy(PreviousPolicy):
    def choose(self, state, legal):
        board = state.get("board") or {}
        if (state.get("phase") != "play" or board.get("boss") != "SectorDebt"
                or board.get("BlindTargetScore") != TARGET):
            return super().choose(state, legal)
        if ("finish",) in legal:
            return ("finish",)
        rack = board["rack"]
        cards = {name(card): card for card in rack}
        if (len(rack) != len(OPENING_ORDER) or cards.keys() != set(OPENING_ORDER)
                or not 1 <= board["PlaysLeft"] <= len(ORDERS)):
            return super().choose(state, legal)
        bank = board["CurrentBlindScore"]
        if board["PlaysLeft"] == 5 and bank == 0:
            action = collect_steel(state, legal)
            if action is not None:
                return action
        scores = [estimate_payment(board, [cards[n] for n in order])[0]["score"] for order in ORDERS]
        index = layout_for_score(bank, board["PlaysLeft"], scores)
        if index is not None:
            current = [name(c) for c in rack]
            if current == ORDERS[index] and ("settle",) in legal:
                return ("settle",)
            move = next_reorder(current, ORDERS[index], cards, legal)
            if move is not None:
                return move
        return super().choose(state, legal)
