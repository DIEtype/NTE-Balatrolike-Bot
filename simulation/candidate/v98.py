"""Price a spare hand action, a refresh with Welcome Back, and a change of copy target."""
from copy import copy

from card_model import abilities, kind
from v90 import TRAINER_PROFILE, ai_rack, effects, identity, name
from v91 import active_building, estimate_payment
from v94 import GOAL, known_pile, points, trial_after
from v97 import Policy as PreviousPolicy


def projected_shop_scores(board, rack, cash, quote):
    current = [ai_rack(c, i) for i, c in enumerate(rack)]
    grown = [dict(c) for c in current]
    for c in grown:
        if name(c) == "WelcomeBack":
            c["PermanentMultBonus"] = (c.get("PermanentMultBonus") or 0) + .3
    # Use identical scoring geometry on both sides. Shop readouts for growth
    # carry the public pending bonuses even when the live multiplier is absent.
    before = estimate_payment(dict(board, Money=cash), current)[0]["score"]
    after = estimate_payment(dict(board, Money=cash - quote), grown)[0]["score"]
    return before, after


def spare_action(state, legal):
    b = state["board"]
    if not b["hand"] or not b["buildings"]:
        return None
    bank, target = b["CurrentBlindScore"], b["BlindTargetScore"]
    can_score = ("settle",) in legal
    if bank < target and not can_score:
        return None
    held = points(b) if can_score else 0
    need = max(0, target - bank)
    remaining = max(1, b["PlaysLeft"])
    pile = known_pile(b)
    if pile is None:
        return None
    if held < need:
        if remaining > 2 or held * remaining >= need:
            return None
        # When the current position is losing even across both remaining hands,
        # allow a retained steel card to move if its best location increases
        # the immediate payment. A visible replacement may also improve it.
        best, move = max(1, held * 1.06), None
        for a in legal:
            if a[0] not in ("place", "flow", "discard"):
                continue
            if a[0] == "discard" and (len(a) != 2 or not pile or not b.get("DiscardActions")
                                      or b.get("boss") == "DisposalFee"):
                continue
            score = points(trial_after(state, pile, a).s["board"])
            if score > best:
                best, move = score, a
        return move
    rack = {name(source) for _, source in abilities(b["rack"])}
    shops = sum(name(c) == "StreetShop" and active_building(c) for c in b["buildings"])
    if not shops and "GreenJoker" not in rack and not any(name(c) == "Takoyaki" for c in b["hand"]):
        return None
    # Preserve plausible high-score attempts while the next settlement matters.
    for level in (100_000_000, GOAL):
        if can_score and bank < level <= bank + held * remaining * 1.20:
            return None
    cards = {identity(c): c for c in b["hand"]}
    best, choice = (0, 0), None
    for a in legal:
        if a[0] not in ("place", "discard") or (a[0] == "discard" and len(a) != 2):
            continue
        card = cards[a[1]]
        if a[0] == "discard":
            if not shops or b.get("boss") == "DisposalFee":
                continue
            if not b.get("DiscardActions") and (kind(card) == "Building" and effects(card)
                                                or "DelayedGratification" in rack):
                continue
            # Distinguish a permanent x0.02 loss from a disposable action.
            # One coin alone seldom buys back two growth penalties.
            utility = shops - .65 * sum(n in rack for n in ("Ramen", "GreenJoker"))
        else:
            payout = int(name(card) == "Takoyaki") - 2 * (19 in effects(card))
            utility = payout + .65 * ("GreenJoker" in rack)
        if utility <= 0 or utility < best[0]:
            continue
        after = trial_after(state, pile, a).s["board"]
        score = points(after) if can_score else 0
        # Apply uncertainty to the amount still required, not the entire target.
        if need and score < need * 1.15 + 5:
            continue
        if can_score and not need and bank < GOAL and held * remaining >= 80_000_000 and score < .95 * held:
            continue
        rank = (utility, score)
        if rank > best:
            best, choice = rank, a
    return choice


class Policy(PreviousPolicy):
    def market(self, state, groups, phase):
        chosen = super().market(state, groups, phase)
        if phase != "shop" or chosen[0] not in ("skip_shop", "move_joker") or not groups["reroll"]:
            return chosen
        rack = state.get("rack") or []
        if not any(name(c) == "WelcomeBack" for c in rack):
            return chosen
        shop, cash = state["shop"], state["cash"]
        quote = shop.get("quote")
        if quote is None:
            return chosen
        if quote == 0:
            return groups["reroll"][0]
        # Keep an interest-producing wallet and enough cash for a good new offer.
        if (shop.get("spent") or 0) >= 2 or quote > 6 or cash - quote < 33:
            return chosen
        board = getattr(self, "recent_board", None)
        if board and board.get("buildings"):
            before, after = projected_shop_scores(board, rack, cash, quote)
            if before and after < before * .96:
                return chosen
        return groups["reroll"][0]

    def _rack_move(self, board, legal, payment, funding):
        rack = board["rack"]
        ids = tuple(identity(c) for c in rack)
        key = (board["BlindTargetScore"], board["CurrentBlindScore"], board["PlaysLeft"], ids)
        plan = getattr(self, "rack_followup", None)
        self.rack_followup = None
        if plan and plan[0] == key and plan[1] in legal:
            return plan[1]
        chosen = super()._rack_move(board, legal, payment, funding)
        names = {name(c) for c in rack}
        if not {"GreenJoker", "Brainstorm"} <= names or len(rack) < 3:
            return chosen
        moves = {a for a in legal if a[0] == "move_joker"}
        if not moves:
            return chosen
        def grade(order):
            pred, funded = estimate_payment(board, order)
            return (funded if not board.get("settlements") and board["PlaysLeft"] > 1 else (0, 0),
                    pred["score"])
        incumbent = list(rack)
        if chosen:
            incumbent.insert(chosen[2], incumbent.pop(ids.index(chosen[1])))
        base_funding, best = grade(incumbent)
        grade_floor = best * 1.02
        selected = None
        for i in range(2, len(rack)):
            if name(rack[i]) in ("Brainstorm", "Blueprint"):
                continue
            first, second = ("move_joker", ids[i], 0), ("move_joker", ids[0], i)
            if first not in moves or second not in moves:
                continue
            final = list(rack)
            final[0], final[i] = final[i], final[0]
            funded, score = grade(final)
            if funded != base_funding or score <= best or score < grade_floor:
                continue
            middle = (ids[i],) + ids[:i] + ids[i+1:]
            best, selected = score, (first, (key[:3] + (middle,), second))
        if selected:
            action, self.rack_followup = selected
            return action
        return chosen

    def choose(self, state, legal):
        if state.get("phase") != "play" or not legal:
            return super().choose(state, legal)
        probe = copy(self)
        if getattr(self, "record", None):
            probe.record = self.record[0], list(self.record[1])
        chosen = super(Policy, probe).choose(state, legal)
        if chosen[0] in ("settle", "finish"):
            alternative = spare_action(state, legal)
            if alternative:
                return alternative
        self.__dict__.update(probe.__dict__)
        return chosen

