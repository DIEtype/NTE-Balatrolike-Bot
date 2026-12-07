"""Recording policy for clearing the maximum-target Sector Debt blind with a play left."""
from v90 import effects, identity, name
from v94 import points
from v103 import Policy as StandardPolicy, TRAINER_PROFILE
from v104 import OPENING_ORDER, SINGLE_LIMIT, TARGET, collect_steel, next_reorder


class Policy(StandardPolicy):
    def choose(self, state, legal):
        board = state.get("board") or {}
        if (state.get("phase") != "play" or board.get("boss") != "SectorDebt"
                or board.get("BlindTargetScore") != TARGET):
            return super().choose(state, legal)
        if ("finish",) in legal:
            return ("finish",)

        rack = board["rack"]
        cards = {name(card): card for card in rack}
        if len(rack) != len(OPENING_ORDER) or cards.keys() != set(OPENING_ORDER):
            return super().choose(state, legal)

        # The recording ends at the finish control. Without it, leave the
        # last play untouched and let the panel report the missing action.
        from policy_bridge_state import Unavailable

        if board["CurrentBlindScore"] >= TARGET or board["PlaysLeft"] <= 1:
            raise Unavailable("本关已到目标或仅余一次结算，当前快照没有可用的提前通关动作。")

        if board["PlaysLeft"] == 5 and board["CurrentBlindScore"] == 0:
            buildings = board["buildings"]
            if len(buildings) == 1 and name(buildings[0]) == "StreetShop" and 11 in effects(buildings[0]):
                # With the opening hand intact, the foil arcade gives more
                # headroom. After v104's first swap, use the newly drawn shop.
                fresh = board.get("DiscardActions") == 0
                for card in board["hand"]:
                    move = ("place", identity(card), 3, 2)
                    if move not in legal:
                        continue
                    if fresh and name(card) == "Arcade" and {11, 19}.issubset(effects(card)):
                        return move
                    if not fresh and name(card) == "StreetShop" and 2 in effects(card):
                        return move
            move = collect_steel(state, legal)
            if move is not None:
                return move

        current = [name(c) for c in rack]
        if current != OPENING_ORDER:
            move = next_reorder(current, OPENING_ORDER, cards, legal)
            if move is not None:
                return move
        if ("settle",) in legal and 0 < points(board) < SINGLE_LIMIT:
            return ("settle",)
        raise Unavailable("本帧没有可核对的正分结算，暂停录制策略。")
