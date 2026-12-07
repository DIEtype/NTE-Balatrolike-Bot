"""Live-informed play policy for Black Feather. The frozen v90 supplies shop and layout decisions."""
from copy import copy
from card_model import abilities, cfg, kind, building_fx
from v90 import Policy as FrozenPolicy, TRAINER_PROFILE, BRANCH, rule_settlement, name, identity, effects, sim_place


def active_building(card):
    return not card.get("bGlassDestroyed") and not card.get("BlockedSettlementsRemaining", 0)


def estimate_payment(board, rack=None):
    """Price one visible position without mutating inventory, cash or investment flags."""
    trial = dict(board, draw=[], draw_sequence=[])
    for key in ("hand", "buildings", "permanent"):
        trial[key] = [dict(item) for item in board.get(key) or []]
    trial["rack"] = [dict(item, SlotIndex=i) for i, item in enumerate(board["rack"] if rack is None else rack)]
    cash = trial["Money"]
    owner_funded = copy_charges = 0
    first = not trial.get("settlements")
    for owner, source in abilities(trial["rack"]):
        if name(source) != "BigSpender":
            continue
        params = cfg(source)
        if not first and (source.get("bBlindInvestmentActive") or source.get("invested") or source.get("BlindXMultBonus", 0) > 0):
            # A later copy reads the funded original. Setting the flag only on this
            # private forecast also works with rule runtimes that test the copy's flag.
            owner["bBlindInvestmentActive"] = True
        if first and not owner.get("bBlindInvestmentActive", owner.get("invested")) and cash >= params["FirstSettlementInvestmentThreshold"]:
            cash -= params["FirstSettlementInvestmentCost"]
            if owner is source:
                owner_funded += 1
            else:
                copy_charges += 1
    payment = rule_settlement(trial, BRANCH)
    return payment, (owner_funded, -copy_charges)


def affordable_discards(board):
    rack = {name(source) for _, source in abilities(board["rack"])}
    if board.get("boss") == "DisposalFee" or rack.intersection(("GreenJoker", "Ramen")):
        return False
    return "DelayedGratification" not in rack or bool(board.get("DiscardActions"))


def street_action(board, legal, proposed, covered, safe, points):
    buildings = board["buildings"]
    shops = [card for card in buildings if name(card) == "StreetShop" and active_building(card)]
    hand = {identity(card): card for card in board["hand"]}
    if not shops:
        if proposed[0] != "discard":
            return None
        spots = [a for a in legal if a[0] == "place" and name(hand[a[1]]) == "StreetShop"]
        if not spots:
            return None
        def placement_score(action):
            placed = sim_place(board, action, hand[action[1]])
            geometry_score = estimate_payment(placed)[0]["score"]
            x, y = action[2:4]
            # Keep central squares open for traffic when several placements score alike.
            return geometry_score, abs(x - 3) + abs(y - 3)
        return max(spots, key=placement_score)
    if not (covered or safe):
        return None
    first = not board.get("DiscardActions")
    candidates = []
    for action in legal:
        if action[0] != "discard" or len(action) != 2:
            continue
        card = hand[action[1]]
        fx = set(effects(card))
        if first and kind(card) == "Building" and fx:
            continue
        if fx.intersection((1, 7, 11, 13)) and not covered:
            continue
        if name(card) == "StreetShop" and not covered:
            continue
        if not covered:
            after = dict(board, hand=[c for c in board["hand"] if identity(c) != action[1]])
            expected = estimate_payment(after)[0]["score"]
            if expected < points * 0.94 or board["CurrentBlindScore"] + expected < board["BlindTargetScore"]:
                continue
        value = (kind(card) == "Building" and not fx and first, not fx, name(card) not in ("Takoyaki", "StreetShop"))
        candidates.append((value, action))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


class Policy(FrozenPolicy):
    def _rack_move(self, board, legal, payment, funding):
        moves = [a for a in legal if a[0] == "move_joker"]
        if not moves or len(board["rack"]) < 2 or not board["buildings"]:
            return None
        rack = board["rack"]
        score = payment["score"]
        index = {identity(c): i for i, c in enumerate(rack)}
        first = not board.get("settlements") and board["PlaysLeft"] > 1
        def grade(result, investment):
            return (investment if first else (0, 0)), max(0, result["score"])
        current = grade(payment, funding)
        best, selected, tie = current, None, -1
        for a in moves:
            obj = index.get(a[1])
            if obj is None or not 0 <= a[2] < len(rack):
                continue
            order = list(rack)
            order.insert(a[2], order.pop(obj))
            pred, charges = estimate_payment(board, order)
            rank = grade(pred, charges)
            if rank <= current:
                continue
            # Ignore forecast rounding, and avoid forfeiting an already reachable blind for a cash saving.
            if rank[0] == current[0] and rank[1] - current[1] < max(1, current[1] * 0.002):
                continue
            if first and rank[0] > current[0] and score > 0 and pred["score"] <= 0:
                continue
            prefer = 2 if name(rack[obj]) in ("Blueprint", "Brainstorm") else int(10 in effects(rack[obj]))
            if rank > best or rank == best and prefer > tie:
                best, selected, tie = rank, a, prefer
        return selected

    def choose(self, state, legal):
        if state.get("phase") != "play" or not legal:
            return super().choose(state, legal)
        b = state["board"]
        safe_discards = affordable_discards(b)
        has_shop = any(name(c) == "StreetShop" and active_building(c) for c in b["buildings"])
        excess = b["CurrentBlindScore"] >= b["BlindTargetScore"]
        # A fee or permanent debuff suppresses optional discards. Keep access to
        # tactical discards when the position is losing, except for the explicit disposal tax.
        if not safe_discards and (excess or b.get("boss") == "DisposalFee"):
            legal = [a for a in legal if a[0] != "discard"] or legal
        # v90 records a board when it decides to settle. Commit those changes only
        # if a settlement actually leaves the policy, not when a rack move replaces it.
        probe = copy(self)
        if getattr(self, "record", None):
            probe.record = (self.record[0], list(self.record[1]))
        proposed = super(Policy, probe).choose(state, legal)
        op = proposed[0]
        settle = next((a for a in legal if a[0] == "settle"), None)
        has_shiny = any(1 in building_fx(b, c) and active_building(c) for c in b["buildings"]) or any(
            1 in effects(c) and not c.get("boss_sealed") for c in b["rack"])
        need_price = ((op in ("settle", "finish") and bool(b["buildings"])) or
                      has_shop and safe_discards or has_shiny and settle and b["PlaysLeft"] >= 2)
        prediction, funding = estimate_payment(b) if need_price else (None, (0, 0))
        points = prediction["score"] if prediction else 0
        have, target = b["CurrentBlindScore"], b["BlindTargetScore"]
        if safe_discards and any(a[0] == "discard" for a in legal):
            can_cover = points > 0 and have + points >= target * 1.12
            discard = street_action(b, legal, proposed, excess, can_cover, points)
            if discard is not None and discard != proposed:
                return discard
        early_shiny = (has_shiny and settle and prediction and prediction["building_income"] > 0 and points > 0
                       and have + points < target and b["PlaysLeft"] >= 2
                       and have + points * b["PlaysLeft"] >= target * 1.15
                       and not any(building_fx(b, c).intersection((4, 18, 22, 23)) for c in b["buildings"])
                       and b.get("boss") not in ("BusinessSuspension", "AnomalySurge"))
        repeat_shiny = (has_shiny and excess and settle and points > 0 and prediction
                        and prediction["building_income"] > 0 and have + points < 2_147_483_647)
        if (op == "settle" or early_shiny or repeat_shiny) and prediction:
            move = self._rack_move(b, legal, prediction, funding)
            if move:
                return move
            if op != "settle" and (early_shiny or repeat_shiny):
                self.stage_score = have + points
                self.recent_board = b
                self.recent_stage = (state["act"] - 1) * 3 + state["blind"] + 1
                self.max_round = max(self.max_round, points) if self.at_stage == self.recent_stage else points
                if not getattr(self, "record", None) or self.record[0] != self.recent_stage:
                    self.record = (self.recent_stage, [])
                self.record[1].append(b)
                return settle
        self.__dict__.update(probe.__dict__)
        return proposed

