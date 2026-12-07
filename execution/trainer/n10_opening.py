"""Two-settlement layout search for the unmodified black-feather opening deck."""
from functools import lru_cache
from itertools import permutations
from random import Random


BUILDINGS = ("StreetShop", "LittleGreen", "Gacha", "Takoyaki", "OneCafe", "BikeStation", "Arcade")
STARTERS = frozenset((*BUILDINGS, "FlowMid"))
GRID = tuple((x, y) for x in range(3) for y in range(3))


def plain_starter(view):
    board = view["board"]
    deck = board.get("permanent_deck") or []
    return (board.get("plain_opening_grid") is True and board.get("jokers") == []
            and view["shop"].get("owned") == [] and len(deck) == len(STARTERS)
            and {c.get("card") for c in deck} == STARTERS
            and all(c.get("effects") == [] and c.get("upgrade") == 0 and c.get("id") for c in deck))


def estimate_small_blind(view):
    level, board = view["level"], view["board"]
    if (level.get("act") != 1 or level.get("blind_type") != 0 or board.get("target") != 80
            or board.get("plain_opening_grid") is not True or board.get("jokers") != []
            or view["shop"].get("owned") != []):
        return None
    buildings = board.get("buildings")
    if not isinstance(buildings, list):
        return None
    if any(c.get("card") not in BUILDINGS or len(c.get("footprint") or []) != 1
           or c.get("upgrade") != 0 or c.get("BlindUpgradeLevel") not in (None, 0)
           or c.get("bGlassDestroyed") is not False or c.get("BlockedSettlementsRemaining") != 0
           or type(c.get("OwnFlow")) is not int or c["OwnFlow"] < 0
           or not isinstance(c.get("effects"), list) or not set(c["effects"]) <= {1, 11}
           for c in buildings):
        return None
    import trainer_core  # noqa: F401 -- supplies the installed model directory
    from blind_env import NAMES, RULES
    from planner import Piece, evaluate

    # From runtime GridX/GridY to the model's calibrated transposed grid.
    pieces = tuple(Piece(NAMES[c["card"]], c["GridY"] - 2, c["GridX"] - 2, flow=c["OwnFlow"])
                   for c in buildings)
    return int(evaluate(pieces, RULES)) + 50 * sum(11 in c["effects"] for c in buildings)


@lru_cache(maxsize=256)
def _layout(opening, fixed, remaining, booked, target):
    # The launcher's existing model bootstrap adds its installed model directory.
    import trainer_core  # noqa: F401
    from blind_env import NAMES, RULES
    from planner import Piece, evaluate

    fixed = dict(fixed)
    movable = tuple(name for name in BUILDINGS if name not in fixed)
    free = tuple(cell for cell in GRID if cell not in fixed.values())
    if remaining == 2:
        rng = Random(39017)
        # Keep the candidate order stable after each confirmed placement.
        layouts = (dict(zip(BUILDINGS, rng.sample(GRID, len(BUILDINGS)))) for _ in range(2048))
        candidates = (tuple(layout[name] for name in movable) for layout in layouts
                      if all(layout[name] == cell for name, cell in fixed.items()))
    else:
        candidates = permutations(free, len(movable))
    for cells in candidates:
        layout = {**fixed, **dict(zip(movable, cells))}
        board = tuple(Piece(NAMES[name], *layout[name]) for name in BUILDINGS)
        first = int(evaluate(tuple(p for name, p in zip(BUILDINGS, board) if name in opening), RULES)) if remaining == 2 else 0
        second = int(evaluate(board, RULES))
        if booked + first + second >= target:
            return tuple(layout.items()), first, second
    return None


def plan(view):
    level, board = view["level"], view["board"]
    if (level.get("act") != 1 or level.get("blind_type") != 1 or board.get("target") != 120
            or not plain_starter(view) or board.get("plays") not in (1, 2)):
        return None
    hand, built = board["hand"], board["buildings"]
    draw = view["information"].get("draw_sequence")
    if not isinstance(draw, list):
        return None
    if any(c.get("effects") != [] or c.get("upgrade") != 0 or not c.get("id") for c in (*hand, *built)):
        return None
    if any(c.get("OwnFlow") != 0 or c.get("BlockedSettlementsRemaining") != 0
           or c.get("bGlassDestroyed") is not False or len(c.get("footprint") or []) != 1 for c in built):
        return None
    # A discard removes a building from this blind and invalidates the full layout.
    available = [c["card"] for c in (*hand, *built, *draw)]
    if any(available.count(name) != 1 for name in BUILDINGS):
        return None
    plays, booked = board["plays"], board.get("blind_score")
    if type(booked) is not int or not 0 <= booked < board["target"]:
        return None
    if plays == 1 and draw:
        return None
    opening = tuple(sorted(c["card"] for c in (*hand, *built) if c["card"] != "FlowMid"))
    if plays == 2 and len(draw) > len(opening):
        return None
    fixed = tuple(sorted((c["card"], (c["GridY"] - 2, c["GridX"] - 2)) for c in built))
    found = _layout(opening, fixed, plays, booked, board["target"])
    if (found is None and plays == 2 and draw and draw[0]["card"] in BUILDINGS
            and view["legal"].get("CanDiscardHandCards") is True
            and type(board.get("discards")) is int and board["discards"] > 0):
        traffic = next((card for card in hand if card["card"] == "FlowMid"), None)
        if traffic:
            exchanged = tuple(sorted((*opening, draw[0]["card"])))
            trial = _layout(exchanged, fixed, plays, booked, board["target"])
            if trial:
                layout, first, second = trial
                shop = next((card for card in hand if card["card"] == "StreetShop"), None)
                if shop:
                    x, y = dict(layout)["StreetShop"]
                    return ("place", (shop["id"], y + 2, x + 2, 0), first, second)
                return ("discard", (traffic["id"],), first, second)
    if found is None:
        return None
    layout, first, second = found
    hand_buildings = {c["card"]: c["id"] for c in hand if c["card"] in BUILDINGS}
    for name, (x, y) in layout:
        if name in hand_buildings:
            return ("place", (hand_buildings[name], y + 2, x + 2, 0), first, second)
    return ("settle", (), first, second)
