"""Value known replacement prefixes and the option to play an incoming card."""
from copy import copy
from card_model import kind
from v90 import effects, identity, name, sim_flow, sim_place
from v94 import GOAL, known_pile, points, trial_after

LIMIT = 2_147_483_647


def next_play(board, legal, allowed):
    hand = {identity(c): c for c in board["hand"]}
    best, action = points(board), None
    for move in legal:
        if move[0] not in ("place", "flow") or move[1] not in allowed:
            continue
        trial = sim_place(board, move, hand[move[1]]) if move[0] == "place" else sim_flow(board, move)
        score = points(trial)
        if score > best:
            best, action = score, move
    return best, action


def exchange(state, legal, proposed, early, after_clear, decisive=False):
    board = state["board"]
    bank, target = board["CurrentBlindScore"], board["BlindTargetScore"]
    left = board["PlaysLeft"]
    if (not board["buildings"] or board.get("boss") == "DisposalFee" or left < 1
            or bank >= GOAL or not board.get("DiscardsLeft") or ("settle",) not in legal):
        return None
    ids = {m[1] for m in legal if m[0] == "discard" and len(m) == 2}
    if not ids or not board.get("draw_sequence"):
        return None
    stage = 3*(state["act"]-1)+state["blind"]+1
    early = early and stage <= 24 and bank < target and proposed[0] in ("settle", "discard")
    if decisive:
        early = early and left == 1 and proposed == ("settle",)
    after_clear = after_clear and bank >= target and stage >= 24
    if not (early or after_clear):
        return None
    start = points(board)
    urgent = early and start*left < target-bank
    reach = after_clear
    if not (urgent or reach):
        return None
    pile = known_pile(board)
    if not pile:
        return None
    hand = [c for c in board["hand"] if identity(c) in ids]
    width = min(16, len(hand), len(pile))
    if not width:
        return None
    milestone = 100_000_000 if bank < 100_000_000 else GOAL
    steel_count = sum(7 in effects(c) for c in pile[:width])
    if reach and (not steel_count or bank + start*left*1.5**steel_count < milestone*.9):
        return None
    # Prefer retaining scoring buildings and cash sources. A second ordering
    # separates hand multipliers from a card that could still be played.
    def keep(card):
        return (7 in effects(card), name(card) in ("StreetShop","Takoyaki"),
                kind(card) == "Building" and bool(effects(card)), kind(card) == "Building")
    by_cost = sorted(hand,key=keep)
    first = list(by_cost)
    if proposed[0] in ("place","flow"):
        first.sort(key=lambda c: identity(c)==proposed[1])
    orders = [by_cost,first]
    base, _ = next_play(board, legal, ids)
    if proposed[0] == "discard":
        existing = trial_after(state, pile, proposed)
        actual = existing.s["board"]
        visible = {identity(c) for c in hand+pile[:len(proposed)-1]}
        public = dict(actual,hand=[c for c in actual["hand"] if identity(c) in visible])
        base=max(base,next_play(public,existing.play_actions(),{identity(c) for c in public["hand"]})[0])
    best = base * (1.04 if urgent else 1.08)
    result = None
    seen = set()
    for n in range(1,width+1):
        if reach and 7 not in effects(pile[n-1]):
            continue
        for order in orders:
            move = ("discard",*(identity(c) for c in order[:n]))
            key = frozenset(move[1:])
            if key in seen or move == proposed:
                continue
            seen.add(key)
            env = trial_after(state,pile,move)
            after = env.s["board"]
            # Generated extras may depend on card effects. Credit only the
            # named public prefix and cards actually retained by this swap.
            expected = {identity(c) for c in pile[:n]}
            retained = {identity(c) for c in board["hand"]} - key
            public = dict(after,hand=[c for c in after["hand"] if identity(c) in expected|retained])
            incoming = {identity(c) for c in public["hand"] if identity(c) in expected}
            if not incoming:
                continue
            score, follow = (next_play(public,env.play_actions(),incoming) if urgent
                             else (points(public), None))
            if reach and (bank + score > LIMIT or bank + score*left < milestone):
                continue
            if urgent and decisive and bank + score < target:
                continue
            if score > best:
                best = score
                result = (move,follow)
    return result


class KnownDrawExchange:
    early_rescue = True
    pursue_milestone = True
    decisive_only = False

    def choose(self, state, legal):
        if state.get("phase") != "play" or not legal:
            self.exchange_follow = None
            return super().choose(state,legal)
        board=state["board"]
        token=(state["act"],state["blind"],board.get("settlements"),board["CurrentBlindScore"])
        follow=getattr(self,"exchange_follow",None)
        self.exchange_follow=None
        if follow and follow[0]==token and follow[1] in legal:
            score,move=next_play(board,legal,{follow[1][1]})
            if move and score>points(board):
                self.remember(state)
                return move
        probe=copy(self)
        if getattr(self,"record",None):
            probe.record=(self.record[0],list(self.record[1]))
        proposed=super(KnownDrawExchange,probe).choose(state,legal)
        if proposed[0] in ("settle","finish","discard","place","flow"):
            plan=exchange(state,legal,proposed,self.early_rescue,self.pursue_milestone,self.decisive_only)
            if plan:
                self.remember(state)
                if plan[1]:
                    self.exchange_follow=(token,plan[1])
                return plan[0]
        self.__dict__.update(probe.__dict__)
        return proposed

