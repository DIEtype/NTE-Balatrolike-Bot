"""Read a few completed v103 comparisons during the original choose() call."""
import sys
from pathlib import Path
from policy_panel import V103, V108


def card_id(card):
    return card.get("card") or card.get("CardID")


def evidence(source, data, action):
    op = action[0]
    if source == "exchange":
        move, follow = action
        known = [card_id(c) for c in data["pile"][:len(move)-1]]
        return move, dict(kind="rescue" if data["urgent"] else "reach", known=known,
                          before=data["start"], estimate=data["best"], bank=data["bank"],
                          target=data["target"], milestone=data["milestone"], follow=follow,
                          alternative=data["proposed"])
    if source == "steel_exchange":
        return action, dict(kind="steel", count=len(action)-1, held=data["held"],
                            projected_held=data["best_count"], estimate=data["best_score"])
    if source == "v91.choose":
        if action == data.get("discard") and action != data.get("proposed"):
            return action, dict(kind="street" if op == "discard" else "open_street",
                                estimate=data["points"], bank=data["have"], target=data["target"],
                                alternative=data["proposed"])
        if op == "settle" and data.get("prediction"):
            if data.get("op") != "settle" and (data.get("repeat_shiny") or data.get("early_shiny")):
                return action, dict(kind="shiny", estimate=data["points"], bank=data["have"],
                                    target=data["target"], income=data["prediction"]["building_income"])
            return action, dict(kind="settle", estimate=data["points"],
                                bank=data["have"], target=data["target"])
    if source == "spare_action" and action == data.get("move"):
        return action, dict(kind="salvage", before=data["held"], estimate=data["best"],
                            need=data["need"])
    if source == "classic_action" and op == "flow" and action[2] == data.get("target"):
        name = data["first_flow"] if not data["turn"] else data["second_flow"]
        return action, dict(kind="flow_plan", card=name)
    if source == "play":
        if op == "place" and action == data.get("a") and data.get("options"):
            return action, dict(kind="place", before=data["current"], estimate=data["pts"],
                                compared=len(data["options"]), cell=list(action[2:4]))
        if op == "discard" and action == data.get("low") and "w" in data and "current" in data and isinstance(data["current"], dict):
            return action, dict(kind="draw", incoming=card_id(data["future"]),
                                outgoing=card_id(data["current"]), before=data["v"], after=data["w"])
    if source == "classic_action" or source == "play":
        if op == "move_building":
            score = next((score for score, move in data.get("opts", ()) if move == action), None)
            if score is not None:
                return action, dict(kind="move", before=data["current"], estimate=score, cell=list(action[2:4]))
    if source == "v90.market" and op == "reroll" and "reserve" in data:
        return action, dict(kind="reroll", cash=data["cash"], price=data["quote"], reserve=data["reserve"])
    if source == "v100.market" and op == "skip_shop" and data.get("net") and "limit" in data:
        return action, dict(kind="save", cash=data["cash"], net=data["net"], limit=data["limit"])
    if source == "v98.market" and op == "reroll" and data.get("chosen", (None,))[0] in ("skip_shop", "move_joker"):
        return action, dict(kind="grow_refresh", price=data["quote"])
    if source == "v100.market" and op == "sell_joker" and data["self"].pending_card:
        return action, dict(kind="replacement", incoming=card_id(data["c"]))
    if source == "harvest" and op in ("discard","place"):
        return action, dict(kind="harvest", shops=data["count"], remaining=data["b"]["DiscardsLeft"])
    if source == "payout_move" and action == data.get("move"):
        from card_model import abilities
        rack = list(data["rack"])
        def interest_copies(cards):
            return sum(card_id(src) == "ImportantCustomer" and card_id(owner) in ("Blueprint","Brainstorm")
                       for owner, src in abilities(cards))
        previous = interest_copies(rack)
        rack.insert(action[2], rack.pop(data["by_id"][action[1]]))
        return action, dict(kind="payout", before=data["current"], after=data["best"][0],
                            interest_copy=interest_copies(rack)>previous, finishing=data["finishing"])


class DecisionReader:
    """Enable return events only on these functions. Never evaluate another move."""
    def __init__(self, choose, policy_path):
        self.choose = choose
        self.codes = {}
        root = Path(__file__).resolve().parents[2]
        if Path(policy_path).resolve() not in (root / V103, root / V108):
            return
        methods = {"v90": {"play": "play", "classic_action": "classic_action", "market": "v90.market"},
                   "v91": {"choose": "v91.choose"}, "v98": {"market":"v98.market"},
                   "v100": {"market": "v100.market"}}
        for cls in type(choose.__self__).__mro__:
            for name, key in methods.get(cls.__module__, {}).items():
                method = cls.__dict__.get(name)
                if method:
                    self.codes[method.__code__] = key
        for module, name in (("known_draw_exchange", "exchange"), ("v100", "steel_exchange"), ("v98", "spare_action"),
                             ("v100", "payout_move"), ("v94","harvest")):
            fn = getattr(sys.modules.get(module), name, None)
            if fn:
                self.codes[fn.__code__] = name

    def decide(self, state, legal):
        monitor = getattr(sys, "monitoring", None)
        slot = next((i for i in (3, 4) if monitor and monitor.get_tool(i) is None), None)
        if not self.codes or slot is None:
            return self.choose(state, legal), None
        observations = {}

        def on_return(code, offset, value):
            if not isinstance(value, (tuple, list)) or not value:
                return
            frame = sys._getframe(1)
            try:
                if frame.f_code is code:
                    result = evidence(self.codes[code], frame.f_locals, value)
                    if result:
                        move, facts = result
                        observations[tuple(move)] = dict(facts, rule=frame.f_globals["__name__"] + "." + code.co_qualname)
            except (KeyError, IndexError, ValueError, TypeError, AttributeError):
                pass  # Missing evidence leaves the pet quiet.

        try:
            monitor.use_tool_id(slot, "Black Feather commentary")
        except ValueError:
            return self.choose(state, legal), None
        try:
            event = monitor.events.PY_RETURN
            monitor.register_callback(slot, event, on_return)
            for code in self.codes:
                monitor.set_local_events(slot, code, event)
            chosen = self.choose(state, legal)
        finally:
            for code in self.codes:
                monitor.set_local_events(slot, code, 0)
            monitor.register_callback(slot, monitor.events.PY_RETURN, None)
            monitor.free_tool_id(slot)
        return chosen, observations.get(tuple(chosen)) if isinstance(chosen, (list, tuple)) else None
