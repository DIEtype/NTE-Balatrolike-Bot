"""Retain productive scoring turns and open a hand slot when a visible swap earns it."""
from copy import copy

from card_model import kind
from v90 import TRAINER_PROFILE, effects, identity, name, sim_flow, sim_place
from v91 import affordable_discards
from v94 import Policy as EconomyPolicy, flow_exchange, hand_capacity, harvest, known_pile, points, trial_after, unclog


def tactical_slot(state, legal, pile):
    b = state["board"]
    if (not pile or b.get("boss") == "DisposalFee" or len(b["hand"]) < hand_capacity(state)
            or not all(7 in effects(c) and kind(c) == "Building" for c in b["hand"])):
        return None
    if 7 in effects(pile[0]) or not affordable_discards(b):
        return None
    # Rate the legal swap plus playing the visible replacement. If the untouched
    # hand already clears, keep its score. Avoid overwriting a unique steel edition.
    held_points = points(b)
    need = b["BlindTargetScore"] - b["CurrentBlindScore"]
    if held_points >= need or len(b["hand"]) > hand_capacity(state) and b.get("boss") != "FixedSupply":
        return None
    hand = {identity(c):c for c in b["hand"]}
    duplicates = {name(c) for c in hand.values() if sum(name(d) == name(c) for d in hand.values()) > 1}
    seen = set()
    best, chosen = held_points * 1.10, None
    for swap in legal:
        if swap[0] != "discard" or len(swap) != 2:
            continue
        c = hand[swap[1]]
        signature = name(c), tuple(effects(c))
        if signature in seen or (not b.get("DiscardActions") and name(c) not in duplicates):
            continue
        seen.add(signature)
        env = trial_after(state,pile,swap)
        after = env.s["board"]
        if not any(identity(d) == identity(pile[0]) for d in after["hand"]):
            continue
        for action in env.play_actions():
            if action[0] not in ("place","flow") or action[1] != identity(pile[0]):
                continue
            test = sim_place(after,action,pile[0]) if action[0] == "place" else sim_flow(after,action)
            score = points(test)
            if score > best:
                best, chosen = score, swap
    return chosen


class Policy(EconomyPolicy):
    def market(self, state, groups, phase):
        if phase == "shop" and self.stage >= 24:
            steel = sum(c.get("kind") == "Building" and 7 in effects(c) for c in state.get("deck") or [])
            if steel >= hand_capacity(state) - 1:
                allowed = {a[1]:a for a in groups["buy_coupon"]}
                for coupon in state["shop"].get("coupons") or []:
                    price = coupon.get("price")
                    if (name(coupon) in ("CouponHandSize","CouponHandSizePlus") and identity(coupon) in allowed
                            and price is not None and state["cash"] - price >= 25):
                        return allowed[identity(coupon)]
        return super().market(state,groups,phase)

    def choose(self,state,legal):
        if state.get("phase") != "play" or not legal:
            return super().choose(state,legal)
        b = state["board"]
        stage = (state["act"] - 1) * 3 + state["blind"] + 1
        pending = getattr(self, "incoming_play", None)
        if pending:
            self.incoming_play = None
            planned_stage, uid = pending
            card = next((c for c in b["hand"] if identity(c) == uid), None)
            if card and stage == planned_stage and b["CurrentBlindScore"] < b["BlindTargetScore"]:
                best, move = points(b), None
                for a in legal:
                    if a[0] not in ("place", "flow") or a[1] != uid:
                        continue
                    trial = sim_place(b,a,card) if a[0] == "place" else sim_flow(b,a)
                    score = points(trial)
                    if score > best:
                        best, move = score, a
                if move:
                    return move
        if stage < 24 and ("finish",) not in legal:
            return super().choose(state,legal)
        probe = copy(self)
        if getattr(self,"record",None):
            probe.record = self.record[0],list(self.record[1])
        proposed = super(EconomyPolicy, probe).choose(state,legal)
        if ("finish",) in legal and b["CurrentBlindScore"] >= b["BlindTargetScore"]:
            if ("settle",) not in legal or proposed[0] == "finish":
                economic = harvest(state,legal)
                if economic is not None:
                    if economic[0] == proposed[0] == "place" and economic[1] == proposed[1]:
                        economic = proposed
                    if economic != proposed:
                        return economic
        elif stage >= 24 and proposed[0] in ("flow","settle"):
            pile = known_pile(b)
            if proposed[0] == "flow":
                swap = flow_exchange(state,legal,proposed,pile)
                if swap:
                    return swap
            elif pile:
                swap = tactical_slot(state,legal,pile)
                if swap:
                    self.incoming_play = stage, identity(pile[0])
                    return swap
                move = unclog(state,legal,pile)
                if move:
                    return move
        self.__dict__.update(probe.__dict__)
        return proposed

