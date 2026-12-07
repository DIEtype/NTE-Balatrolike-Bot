"""Ordinary 3x3 starting-deck experiment. No client, network, or input devices."""
from dataclasses import dataclass, replace
from functools import lru_cache
from random import Random

from planner import BUILD, FLOW, Piece, Rules, evaluate


NAMES = {
    "StreetShop": "街边小铺", "LittleGreen": "小绿化带", "Gacha": "扭蛋店",
    "Takoyaki": "丸子小摊", "OneCafe": "一咖舍", "BikeStation": "共享骑车站",
    "FlowMid": "小批客流", "Arcade": "电玩店",
}
GRID = tuple((x, y) for x in range(3) for y in range(3))
RULES = Rules(buildable=frozenset(GRID))


@dataclass(frozen=True)
class Card:
    uid: str
    row: str


@dataclass(frozen=True)
class Building:
    card: Card
    cell: tuple
    flow: int = 0

    def piece(self):
        return Piece(NAMES[self.card.row], *self.cell, flow=self.flow)


@dataclass(frozen=True)
class Observation:
    hand: tuple
    board: tuple
    score: int
    plays: int
    target: int
    deck_count: int

    @property
    def done(self):
        return self.plays == 0


@lru_cache(maxsize=32768)
def score_pieces(pieces):
    # This edition-free subset has integral points and multiplier 1.
    points = evaluate(pieces, RULES)
    if points != int(points):
        raise ValueError(f"Unexpected fractional score in this slice: {points}")
    return int(points)


def preview(board):
    return score_pieces(tuple(b.piece() for b in board))


@dataclass(frozen=True)
class Action:
    kind: str
    uid: str = ""
    cell: tuple = ()


SETTLE = Action("settle")


def legal_actions(obs):
    if obs.done:
        return ()
    occupied = {b.cell: b for b in obs.board}
    actions = []
    for card in obs.hand:
        if card.row == "FlowMid":
            for cell, b in occupied.items():
                if BUILD[NAMES[b.card.row]][2] > 0:
                    actions.append(Action("flow", card.uid, cell))
        else:
            actions.extend(Action("place", card.uid, xy) for xy in GRID if xy not in occupied)
    return (*actions, SETTLE)


def project_board(board, card, cell):
    if card.row == "FlowMid":
        return tuple(replace(b, flow=b.flow + FLOW[NAMES[card.row]]) if b.cell == cell else b for b in board)
    return (*board, Building(card, cell))


class Blind:
    hand_limit = 5

    def __init__(self, hand, deck, target=50, plays=2):
        cards = (*hand, *deck)
        if len({c.uid for c in cards}) != len(cards) or any(not c.uid or c.row not in NAMES for c in cards):
            raise ValueError("Unsupported row or invalid card identity")
        if len(hand) > self.hand_limit or target <= 0 or plays < 1:
            raise ValueError("Invalid blind configuration")
        self._deck = list(deck)
        self._obs = Observation(tuple(hand), (), 0, plays, target, len(deck))

    @classmethod
    def deal(cls, seed, target=50):
        rows = list(NAMES)
        Random(seed).shuffle(rows)
        cards = [Card(f"c{i}", row) for i, row in enumerate(rows)]
        return cls(cards[:cls.hand_limit], cards[cls.hand_limit:], target)

    def observe(self):
        return self._obs

    def step(self, action):
        obs = self._obs
        if action not in legal_actions(obs):
            raise ValueError(f"Illegal action: {action}")
        if action == SETTLE:
            points = preview(obs.board)
            n = min(self.hand_limit - len(obs.hand), len(self._deck))
            hand = obs.hand + tuple(self._deck[:n])
            board = tuple(replace(b, flow=0) if b.flow else b for b in obs.board)
            del self._deck[:n]
            self._obs = replace(obs, hand=hand, board=board, score=obs.score + points,
                                plays=obs.plays - 1, deck_count=len(self._deck))
        else:
            card = next(c for c in obs.hand if c.uid == action.uid)
            self._obs = replace(obs, hand=tuple(c for c in obs.hand if c != card),
                                board=project_board(obs.board, card, action.cell))
        return self._obs
