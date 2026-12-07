"""Black Feather's shop comparisons. Values are ordinal policy weights, not scores."""
from collections import Counter
from math import isfinite, prod
import re

from strategy_contract import action_request


STRATEGY_PACKS = {"PackJokerStandard": (2, 1), "PackJokerLarge": (4, 1), "PackJokerSuper": (4, 2)}
POSITIVE_BUILDING_EFFECTS = frozenset((0, 1, 2, 3, 4, 6, 7, 11, 15, 21))


def supported_pack_choices(config, picks, count):
    size, limit = STRATEGY_PACKS.get(config, (0, 0))
    return type(picks) is int and 1 <= picks <= limit and size - (limit - picks) <= count <= size


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-fA-F0-9]{32}", value) is not None and int(value, 16) != 0


def price(value):
    return type(value) is int and value >= 0


def room_for(board, card=None):
    rack, limit = board.get("jokers"), board.get("joker_limit")
    return (isinstance(rack, list) and type(limit) is int and limit >= 0
            and (_slotless(card or {}) or sum(not _slotless(row) for row in rack) < limit))


def _num(value):
    return value if type(value) in (int, float) and isfinite(value) else 0


def _buildings(board):
    return [c for c in (board.get("permanent_deck") or []) if c.get("kind") == "建筑"]


def _area(card):
    return _num(card.get("width")) * _num(card.get("height"))


def _slotless(card):
    return 10 in (card.get("effects") or [])


def free_slotless_pick(card, view):
    if not _slotless(card) or card.get("price") != 0:
        return False
    if card.get("card") in {"OniWarrior", "FirstCharge", "OnePunch", "PickySelection"}:
        return False
    rack = view["board"].get("jokers") or []
    if len(rack) == 4 and any(c.get("card") == "CoreTeam" for c in rack):
        return False
    return True


def score_bases(view):
    actual = view["level"].get("last_scoring_board") or {}
    rack = view["board"].get("jokers") or []
    picky = any(c.get("card") == "PickySelection" for c in rack)
    additive = _num(actual.get("additive_basis"))
    mult = additive if additive > 0 else max(2., _num(actual.get("mult")))
    return max(200., _num(actual.get("chips")), 350. if picky else 0.), mult


def _cash(view):
    quoted = view.get("shop", {}).get("money")
    return _num(view["board"].get("money") if quoted is None else quoted)


def _owned_coupons(view):
    return {c.get("id") for c in view.get("shop", {}).get("owned") or []}


def free_refresh_engine(view):
    return ("CouponRerollPlus" in _owned_coupons(view)
            or any(c.get("card") == "ComparisonShopper" for c in view["board"].get("jokers") or []))


def _working_chips(card, cash):
    # The galaxy retrigger is a 25% roll. Its expected value includes one
    # quarter of the extra effect; a copy does not inherit the material.
    return 25. * (max(0, cash) // 10) * (1.25 if 24 in (card.get("effects") or []) else 1.)


def interest_lost(view, spent):
    coupons = _owned_coupons(view)
    if spent <= 0 or "CouponInterestPlus" in coupons:
        return 0
    limit = 8 if "CouponInterest" in coupons else 5
    cash = _cash(view)
    return min(limit, cash // 5) - min(limit, max(0, cash - spent) // 5)


def spending_score_cost(view, spent):
    """Charge purchases for lost interest and scoring at cash thresholds."""
    if spent <= 0:
        return 0.
    rack = view["board"].get("jokers") or []
    cash = _cash(view)
    chips, mult = score_bases(view)
    lost = sum(_working_chips(c, cash) - _working_chips(c, cash - spent)
               for c in rack if c.get("card") == "WorkingCapital")
    interest = interest_lost(view, spent)
    advisor = sum(c.get("card") == "FinancialAdvisor" for c in rack)
    return 10 * lost / chips + interest * (.3 + 10 * .06 * advisor / mult)


def maintain_interest(view, price):
    rack = view["board"].get("jokers") or []
    return (price > 0 and "CouponInterestPlus" not in _owned_coupons(view)
            and any(c.get("card") == "FinancialAdvisor" for c in rack)
            and (interest_lost(view, price) > 0 or _cash(view) - price <= 20))


def refresh_growth(view, cost, reserve):
    """Permitted paid reroll when an owned growth card has funding."""
    rack = view["board"].get("jokers") or []
    if not price(cost) or cost <= 0 or not any(c.get("card") == "WelcomeBack" for c in rack):
        return False
    level = view["level"]
    last = level.get("last_result") or {}
    score, target = _num(last.get("after")), _num(level.get("target"))
    if last.get("passed") is not True or target <= 0 or score < target * 1.25:
        return False
    cash = _cash(view)
    floor = max(reserve + 8, 70 if any(c.get("card") == "WorkingCapital" for c in rack) else 35,
                60 if any(c.get("card") == "BigSpender" for c in rack) else 0)
    return cost <= min(12, cash / 12) and cash - cost >= floor


def guaranteed_settlement_xmult(card):
    return prod(effect["Value"] for effect in card.get("static_effects") or ()
                if str(effect.get("Trigger", "")).endswith("::OnSettlement")
                and str(effect.get("Op", "")).endswith("::XMult")
                and str(effect.get("Condition", "")).endswith("::None")
                and not effect.get("AdditionalConditions")
                and not effect.get("bOnlyOnFirstSettlement")
                and not effect.get("bScaleValueWithUnitCount")
                and not effect.get("bAddBaseOneForXMult")
                and not effect.get("bDestroyOnTrigger")
                and effect.get("Probability") == 1 and _num(effect.get("Value")) > 0)


def copy_scoring_value(card, view):
    if card.get("can_copy") is not True or card.get("copy_mode") in ("RightAdjacent", "Leftmost"):
        return None
    chips, mult = score_bases(view)
    actual = view["level"].get("last_scoring_board") or {}
    additions = actual.get("joker_additions") or {}
    copied = [fields for c in view["board"].get("jokers") or []
              if c.get("copy_mode") in ("RightAdjacent", "Leftmost")
              for source, fields in additions.get(c.get("id"), {}).items() if source != c.get("card")]
    chips = max(100., chips - sum(_num(fields.get("chips")) for fields in copied))
    if actual.get("additive_basis"):
        mult = max(2., _num(actual["additive_basis"]) - sum(_num(fields.get("mult")) for fields in copied))
    deck = _buildings(view["board"])
    key = card.get("card")
    if key == "PickySelection":
        return 10 * 250 / chips
    if key == "LessIsMore":
        return 10 * 2 / mult if 0 < len(deck) <= 8 else 0.
    if key == "BigSpender":
        return 15. if card.get("bBlindInvestmentActive") is True else 0.
    if key == "RefinedLifestyle":
        return 2. * sum(bool(POSITIVE_BUILDING_EFFECTS.intersection(c.get("effects") or [])) for c in deck)
    if key == "ImportantCustomer":
        return 0.
    if key == "SmallThingsAddUp" and type(view["board"].get("placed_buildings")) is int:
        return .6 * view["board"]["placed_buildings"]
    points = _num(card.get("base_chips")) + _num(card.get("PermanentChipsBonus"))
    added = _num(card.get("base_mult")) + _num(card.get("PermanentMultBonus"))
    multiplied = _xmult(card) * guaranteed_settlement_xmult(card) - 1.
    if key == "WorkingCapital":
        points += _working_chips({}, _cash(view))
    if key in {"HologramProjection", "SmallThingsAddUp"} and card.get("PermanentXMultBonus") is None:
        measured = (actual.get("joker_factors") or {}).get(card.get("id")) or {}
        if measured.get("card") == key:
            multiplied = max(multiplied, _num(measured.get("factor")) - 1.)
    if key == "PlayJoker":
        points += 10 * (min(len(deck), len(view["board"].get("cells") or []) or 9) + 1)
    if key == "RoadsideShops":
        points += 12 * min(6, len(deck))
    value = 10 * (max(0., points) / chips + max(0., added) / mult + max(0., multiplied))
    return value if value > 0 else None


def _copy_market_value(card, view):
    rack = view["board"].get("jokers") or []
    values = [value for c in rack if (value := copy_scoring_value(c, view)) is not None and value > 0]
    if not values:
        return 0.
    # A second copier needs more than a single useful anchor. Different
    # anchors let the copies cover points, multiplier and interest in turn.
    existing = sum(c.get("id") != card.get("id") and c.get("copy_mode") in ("RightAdjacent", "Leftmost") for c in rack)
    if existing and len(values) == 1:
        return .65 * values[0]
    return max(values) + (1.5 if len(values) >= 2 else .5)


def _district_chips(view, placements, one_cell, effect_cards, cash, transit, deck):
    return {
        "pickyselection": 250., "playjoker": 10. * placements,
        "roadsideshops": 12. * min(6, placements), "microdistrict": 12. * min(one_cell, placements),
        "cityobserver": 10. * min(placements, len({c.get("card") for c in deck})),
        "toolkitjoker": 40. * effect_cards, "workingcapital": 25. * (cash // 10),
        "arrivaltraffic": 15. * min(5, max(0, len(deck) - transit)) if transit else 0.,
        "spareroom": 100. if len(view["board"].get("permanent_deck") or []) > placements else 0.,
        "earlyshowing": 10. * min(12, 2 * sum(c.get("building_type") == "Entertainment" for c in deck)),
    }


def _xmult(card):
    return (_num(card.get("base_xmult")) or 1.) + _num(card.get("PermanentXMultBonus"))


def purchase_reserve(card, default):
    # The recurring multiplier is worth using interest money when it costs no slot.
    if card.get("card") == "OnePunch" and _slotless(card):
        return 0
    if (card.get("card") == "Ramen" and _slotless(card) and _xmult(card) - 2 * .02 >= 1.75):
        return 0
    if card.get("card") == "LastStand":
        return min(default, 4)
    return default


def _nature_support(deck, board):
    sources = [c for c in deck if c.get("card") in {"RainGarden", "GreenHall", "WishFountain"}]
    if not sources:
        return 0
    names = {c.get("card") for c in deck if c.get("building_type") != "Nature"
             and 6 not in (c.get("effects") or []) and _num(c.get("base_capacity")) > 0}
    cells = len(board.get("cells") or []) or 9
    return min(len(names), max(0, cells - min(max(1, _area(c)) for c in sources)))


def _merch_sales(deck, rack):
    # Count repeatable supply. A single FlowMid can trigger the payout on its
    # own hand but is a poor reason to buy a joker for a recurring condition.
    counts = Counter(c.get("card") for c in deck)
    bikes = counts["BikeStation"]
    flow = 10 * bikes + 5 * min(bikes, counts["LittleGreen"])
    support = min(counts["Arcade"], 4) + 2 * sum(c.get("card") == "OneMoreRound" for c in rack)
    repeats = (
        min(_num(c.get("base_capacity")), flow) // (15 if c["card"] == "Gacha" else 20) + support
        for c in deck if c.get("card") in ("Gacha", "ThemePark")
    )
    return 2.2 if max(repeats, default=0) >= 3 else 0.


def one_punch_projection(view):
    level = view["level"]
    last = level.get("last_result") or {}
    target = _num(level.get("next_playable_target"))
    repeat = _num(last.get("score"))
    if last.get("passed") is not True or target <= 0 or repeat <= 0 or len(_buildings(view["board"])) < 5:
        return None
    # Start with the actual last settlement and discount it for rebuilding
    # in one hand. The +2 hand size supports the switch but adds no score here.
    return int(3 * repeat), target


def _scoring_value(card, view):
    """Model effects we can relate to this deck. Unmodelled owned jokers are protected."""
    board = view["board"]
    deck = _buildings(board)
    theme = Counter()
    for building in deck:
        if building.get("card") == "TempStore" or 6 in (building.get("effects") or []):
            theme.update(("Dining", "Entertainment", "Consumption", "Nature", "Transport", "Special"))
        else:
            theme[building.get("building_type")] += 1
    dining, transit = theme["Dining"], theme["Transport"]
    cash = _cash(view)
    limit = board.get("joker_limit")
    rack = board.get("jokers") or []
    count = len(rack) + int(card.get("id") not in {c.get("id") for c in rack})
    if type(limit) is int:
        count = min(count, limit + sum(_slotless(row) for row in rack)
                    + int(_slotless(card) and card.get("id") not in {row.get("id") for row in rack}))
    effect_cards = sum(c.get("kind") == "特效卡" for c in (board.get("permanent_deck") or []))
    key = str(card.get("card", "")).casefold()
    rack_names = {c.get("card") for c in rack}
    deck_names = {c.get("card") for c in deck}
    nature_support = _nature_support(deck, board)
    dining_names = {c.get("card") for c in deck if c.get("building_type") == "Dining"
                    or "ForestRestaurant" in rack_names and c.get("building_type") == "Nature"}
    consumption_names = {c.get("card") for c in deck
                         if c.get("building_type") == "Consumption" or 6 in (c.get("effects") or [])}
    forest_use = bool(theme["Nature"] and (
        dining_names == {"OneCafe"}
        or rack_names & {"ComboMeal", "GluttonJoker", "SignboardStreet", "GourmetFrenzy", "GreedyJoker"}
    ))
    punch = one_punch_projection(view) if key == "onepunch" else None
    if key == "onepunch" and (not punch or punch[0] < punch[1]):
        return 0., True
    renovations = sum(c.get("card") == "EmpowerUpgrade" for c in board.get("permanent_deck") or [])
    one_cell = sum(c.get("width") == c.get("height") == 1 for c in deck)
    placements = min(len(deck), len(board.get("cells") or []) or 9)
    held = any(row.get("id") == card.get("id") for row in rack)
    affordable_cash = cash - (0 if held else _num(card.get("price")))
    other_sales = sum(max(0, _num(c.get("sell_price"))) for c in rack if c.get("id") != card.get("id"))
    chip_base, mult_base = score_bases(view)
    chip_value = _district_chips(view, placements, one_cell, effect_cards, cash, transit, deck)
    coupons = _owned_coupons(view)
    welcome_growth = min(6., 1. + .04 * max(0, affordable_cash)
                         + .85 * len(coupons & {"CouponDiscount", "CouponDiscountPlus"}))
    if key == "welcomeback" and free_refresh_engine(view):
        # Discount a six-shop growth horizon for held-slot comparisons. The
        # pair also leaves cash for upgrades when its refreshes trigger rebates.
        welcome_growth += 10 * (.3 * 6) / mult_base
        if "Consumerism" in rack_names:
            welcome_growth += .8
    # Compare known conditions on common shop cards, crediting capacity for a
    # future settlement without assuming that the entire deck will be placed.
    broad = {
        "pickyselection": -1.4, "icecream": 0., "popupcraze": 0., "ramen": 0.,
        "gardenrenewal": 0.,  # The policy does not take demolition actions.
        "signboardstreet": min(4., 1.2 * dining),
        "bustlingatmosphere": min(4., 1.25 * max(0, dining - 1)),
        "centralhub": 7. if transit >= 3 else 0.,
        "delayedgratification": (1.3 if cash < 12 else .45) if not any(c.get("effects") == [] for c in deck) else .2,
        "goldenjoker": (3. if cash < 15 else 1.8) if held else (
            2.6 if (_num(view["level"].get("act")) or 1) <= 3 else 1.15),
        "financialadvisor": min(6., 1.0 + .13 * cash),
        "welcomeback": welcome_growth,
        "comparisonshopper": 5. if "WelcomeBack" in rack_names else 3.2,
        "merchsales": _merch_sales(deck, rack),
        "livablecity": 4. if nature_support >= 8 else 0.,
        "forestrestaurant": 2.8 if forest_use else 0.,
        "greencredit": min(2., .5 * (nature_support // 2)),
        "combomeal": min(5., 1.5 * len(dining_names)) if len(dining_names) >= 2 else 0.,
        "onemoreround": 4.5 if {"Gacha", "ThemePark"} & deck_names and "Arcade" in deck_names else 0.,
        "onepunch": min(14., 8. + 4 * (punch[0] / punch[1] - 1.)) if punch and punch[0] >= punch[1] else 0.,
        "levelup": min(4., 1.8 * renovations) if deck else 0.,
        "gluttonjoker": min(5., .7 * dining),
        "strengthinnumbers": 1.15 * count,
        "mysticsummit": 3.0, "consumerism": 3. if cash < 30 else 1.8,
        "commercialempire": 6. if len(consumption_names) >= 4 else 0.,
        "brandfranchise": 3.2 * sum(n >= 2 for n in Counter(c["card"] for c in deck if c.get("building_type") == "Dining").values()),
        "demolitionoffice": .5 + 1.1 * sum(c.get("card") == "Demolish" for c in (board.get("permanent_deck") or [])),
        "refinedlifestyle": 1. + 1.35 * sum(bool(POSITIVE_BUILDING_EFFECTS.intersection(c.get("effects") or [])) for c in deck),
        "crowdfrenzy": min(7., 1.25 + transit),
        "econetwork": min(3., .5 * nature_support),
        "stationpartnership": min(7., 2.3 * transit), "busprioritylane": min(6., 2. * transit),
        "coreteam": 10. if count <= 4 else 0., "tycoon": min(15., 2.5 * (cash // 10)),
        "emptyland": .4 * max(0, len(board.get("cells") or []) - min(len(deck), 6)),
        "greenway": min(5., .8 * min(placements-1, 4) + .55 * theme["Nature"])
                    if theme["Nature"] and placements >= 2 else 0.,
        "shootthemoon": min(4., 1.5 * effect_cards),
        "swashbuckler": min(6., other_sales / mult_base),
        "smallthingsaddup": min(5.5, .58 * placements),
        "mrbones": (6. if held else 3.5) if affordable_cash >= 5 else 1.8,
        "importantcustomer": min(6., 1.3 * max(0, affordable_cash // 5)),
        "bigspender": 8. if affordable_cash >= 50 else 2.5 if affordable_cash >= 35 else 0.,
        "citylightshow": 1.85 * min(5, len({i for c in deck for i in (c.get("effects") or []) if i in (0,1,2,3,4,6,7,11,15,21)})),
        "wrathfuljoker": 4. if deck and theme["Consumption"] == max(theme.values()) else 1.2 if theme["Consumption"] else 0.,
        "lessismore": 7., "greenjoker": 5., "hologramprojection": 4.,
        "brandexpansion": 0., "laststand": 8., "tenantsubsidy": 1.5,
        "membershippass": 3.8 if deck_names & {"Gacha", "ThemePark"} else 0.,
    }
    score = broad.get(key, 0.)
    if key in {"blueprint", "brainstorm"}:
        score = _copy_market_value(card, view)
    elif key in chip_value:
        points = _working_chips(card, affordable_cash) if key == "workingcapital" else chip_value[key]
        if key == "playjoker" and "PickySelection" in rack_names:
            actual = view["level"].get("last_scoring_board") or {}
            measured = (actual.get("joker_additions") or {}).get(card.get("id"), {}).get("PlayJoker", {})
            if _num(measured.get("chips")) > 0:
                points = measured["chips"]
        score += 10 * points / chip_base
        if key == "pickyselection" and any(c.get("id") == card.get("id") for c in rack) and (
                {"Blueprint", "Brainstorm"} & rack_names):
            score += 8 * chip_value[key] / chip_base
    chips = _num(card.get("base_chips")) + _num(card.get("PermanentChipsBonus"))
    mult = _num(card.get("base_mult")) + _num(card.get("PermanentMultBonus"))
    if key == "popupcraze":
        mult = max(0., mult - .5)
    xmult = _xmult(card) - (2 * .02 if key == "ramen" else 0.)
    effects = card.get("effects") or []
    guaranteed = 10*max(0., chips)/chip_base + 10*max(0., mult)/mult_base + 6.*max(0., xmult - 1.)
    guaranteed += sum({2: 10/mult_base, 11: 500/chip_base, 13: 3.}.get(i, 0.) for i in effects)
    known = guaranteed > 0 or (key in broad or key in chip_value or key in {"blueprint", "brainstorm"}) and isinstance(board.get("permanent_deck"), list)
    score += guaranteed + (1.8 if key != "workingcapital" and 24 in effects and score + guaranteed > 0 else 0.)
    return score, known


def joker_value(card, view):
    return _scoring_value(card, view)[0]


def replacement_value(card, view):
    score, known = _scoring_value(card, view)
    return score if known else None


def replacement_gain(card, old, view):
    value = replacement_value(card, view)
    if value is None:
        return None
    held, old_value = old
    effects = card.get("effects") or []
    immediate_mult = (any(effect in effects for effect in (2, 13))
                      or _num(card.get("base_mult")) + _num(card.get("PermanentMultBonus")) > 0
                      or _xmult(card) - (.04 if card.get("card") == "Ramen" else 0.) > 1.)
    chips_redundant = (held.get("card") == "PlayJoker"
                       and any(c.get("card") == "PickySelection" for c in view["board"].get("jokers") or []))
    gain = value - old_value
    minimum = .65 if chips_redundant and immediate_mult else 1.5
    return gain if gain >= minimum else None


def _replaceable_instance(row):
    effects = row.get("effects")
    return (valid_id(row.get("id")) and isinstance(effects, list)
            and all(i in (2, 11, 12, 13, 24) for i in effects)
            and row.get("copy_mode") not in ("Leftmost", "RightAdjacent"))


def weakest_sale(view):
    choices = []
    for row in view["board"].get("jokers") or []:
        if (row.get("card") == "OnePunch" or not _replaceable_instance(row) or row.get("can_sell") is not True
                or not price(row.get("sell_price"))):
            continue
        value, known = _scoring_value(row, view)
        if known:
            choices.append((row,value))
    return min(choices, key=lambda pair: (pair[1], -pair[0]["sell_price"], pair[0]["id"])) if choices else None


def one_punch_exchange(offer, view):
    rack = view["board"].get("jokers") or []
    punches = [c for c in rack if c.get("card") == "OnePunch"]
    level = view["level"]
    regular, upcoming, base_hand = (level.get(k) for k in
                                    ("regular_settlements", "next_uncapped_settlements", "base_hand_with_coupons"))
    if (len(punches) != 1 or offer.get("card") in {"OnePunch", "OniWarrior", "FirstCharge"}
            or type(upcoming) is not int or upcoming < 4
            or type(regular) is not int or regular < 1 or type(base_hand) is not int or base_hand < 1):
        return None
    held = punches[0]
    if (not _replaceable_instance(held) or set(held["effects"]) - {13}
            or held.get("can_sell") is not True or not price(held.get("sell_price"))):
        return None
    body_factor = _xmult(offer) * guaranteed_settlement_xmult(offer)
    if offer.get("card") == "Ramen":
        body_factor -= .02 * min(upcoming, 3)
    factor = body_factor * (1.5 if 13 in (offer.get("effects") or []) else 1.)
    if factor <= 1:
        return None
    copier = any(c.get("copy_mode") in ("RightAdjacent", "Leftmost") for c in rack)
    held_factor = _xmult(held) * guaranteed_settlement_xmult(held)
    if held_factor < 4:
        return None
    current = held_factor * (1.5 if 13 in (held.get("effects") or []) else 1.)
    if copier and held.get("can_copy") is True:
        current *= held_factor
    if copier and offer.get("can_copy") is True:
        factor *= body_factor
    hand = max(1., base_hand + sum(_num(c.get("extra_hand_size")) for c in rack if c is not held)
               + _num(offer.get("extra_hand_size")))
    first = min(1., hand / (hand + 2))
    recurring = factor * (first + .8 * (regular - 1))
    projected = factor * (first + .8 * (upcoming - 1))
    if recurring < current or projected < 1.1 * current:
        return None
    reason = (f"换下一锤定音可恢复{upcoming}次结算，常规{regular}次，少2个手牌位。"
              f"计入复制与后续结算折减，比较值{current:.1f}→{projected:.1f}。")
    return held, 10 * (projected / current - 1.), reason


def cash_engine_sale(view, offer, reserve):
    """Exchange equivalent chips for an additional hand slot."""
    if offer.get("card") != "WorkingCapital":
        return None
    rack = view["board"].get("jokers") or []
    if any(c.get("copy_mode") in ("Leftmost", "RightAdjacent") for c in rack):
        return None
    picky = next((c for c in rack if c.get("card") == "PickySelection" and c.get("effects") == []
                  and _replaceable_instance(c) and c.get("can_sell") is True and price(c.get("sell_price"))), None)
    if picky is None:
        return None
    cash = _cash(view) + picky["sell_price"] - offer["price"]
    if cash < reserve or _working_chips(offer, cash) < 250.:
        return None
    return picky, joker_value(picky, view) - 2.


def exhausted(card):
    if card.get("effects") != []:
        return False
    for name, initial, delta in (("icecream", "base_chips", "PermanentChipsBonus"),
                                 ("popupcraze", "base_mult", "PermanentMultBonus")):
        if str(card.get("card", "")).casefold() == name:
            base, grown = card.get(initial), card.get(delta)
            return type(base) in (int, float) and type(grown) in (int, float) and base > 0 and base + grown <= 0
    return False


def future_replacement(view):
    """A discount to a skip-tag opportunity, before the shop can quote a sale."""
    board = view["board"]
    weak = None
    for row in board.get("jokers") or []:
        if (row.get("card") == "OnePunch" or not _replaceable_instance(row) or row.get("kind") != "策略" or row["effects"]
                or row.get("can_sell") is False):
            continue
        if exhausted(row):
            return row, 3
        if (not board.get("permanent_deck") or any(type(row.get(k)) not in (int, float)
                for k in ("PermanentChipsBonus", "PermanentMultBonus", "PermanentXMultBonus"))):
            continue
        value, known = _scoring_value(row, view)
        if known and value <= 1. and (weak is None or value < weak[0]):
            weak = (value, row)
    return (weak[1], 4) if weak is not None else None


def building_value(card, view):
    """Reward repeatable capacity, theme coverage and fresh passive targets; penalize dilution."""
    board = view["board"]
    if not isinstance(board.get("permanent_deck"), list):
        return 0., ""
    deck = _buildings(board)
    width,height = card.get("width"),card.get("height")
    if type(width) is not int or type(height) is not int or min(width,height) < 1:
        return 0., ""
    if board.get("geometry_known") is True:
        cells = set(map(tuple, board.get("cells") or []))
        if not any(all((x+dx,y+dy) in cells for dx in range(w) for dy in range(h))
                   for x,y in cells for w,h in ((width,height),(height,width))):
            return 0., ""
    name, theme, effects = card.get("card"), card.get("building_type"), card.get("effects")
    if not theme:
        return 0., ""
    copies = sum(c.get("card") == name for c in deck)
    same_theme = sum(c.get("building_type") == theme for c in deck)
    fresh = sum(c.get("effects") == [] for c in deck)
    base = .9 + min(4., _num(card.get("base_capacity")) / 14.)
    if theme == "Transport":
        base = 4.8 if same_theme < 2 else 2.8
    if theme == "Nature" and name == "LittleGreen":
        base = 2.6 if any(set(c.get("effects") or []) & {8,9,16,17,18,19} for c in deck) else 1.6
    held = {c.get("card") for c in (board.get("jokers") or [])}
    if theme == "Dining" and held & {"SignboardStreet","BustlingAtmosphere","GluttonJoker","BrandFranchise"}:
        base += 1.8
    if theme == "Transport" and held & {"ArrivalTraffic","CentralHub","StationPartnership"}:
        base += 1.8
    if name in ("LargeStore","StreetShop"):
        base += 1.7
    if name == "RainGarden" and not copies:
        base += 1.3
    if effects == []:
        base += 2. if fresh < 2 else .6
        passive = "无附效，可作为黑羽首换目标"
    elif effects is None:
        passive = "附效未采集，按建筑本体估值"
    else:
        base += sum({0:1.8,1:2.,2:3.,7:2.,11:1.6,15:1.5,18:-1.5,19:-2.5}.get(i,0.) for i in effects)
        passive = "已附带材质，计入其现有效果"
    score = base + (1. if not same_theme else 0.) - 1.4*copies - .4*max(0,len(deck)-10)
    return score, passive


def building_upgrade(card, view):
    """Price deck dilution against a specific missing role or a dense scorer."""
    board = view["board"]
    roster = board.get("permanent_deck")
    effects = card.get("effects") or []
    if 7 in effects and isinstance(roster, list):
        steel = sum(7 in (row.get("effects") or []) for row in roster)
        rack = {row.get("card") for row in board.get("jokers") or []}
        coupon_ids = {row.get("id") for row in view["shop"].get("owned") or []}
        hand = 5 + int("CouponHandSize" in coupon_ids) + int("CouponHandSizePlus" in coupon_ids)
        hand -= int("PickySelection" in rack) + int("OnePunch" not in rack and steel >= 2)
        hand += 2 * int("OnePunch" in rack)
        reach = min(1., (hand + 2) / (len(roster) + 1))
        # The scoring role is held ×1.5, even on a building that would be
        # inferior on the board. Extra held cards cost draw and hand space.
        value = 5.5 * reach - .30 * max(0, len(roster) - 8) - 1.55 * steel
        value -= .35 * sum(i in effects for i in (18, 19))
        if value >= 2.1:
            return value, f"留手时每次结算×1.5，牌堆已有{steel}张钢铁，已折减抽牌和占手成本"
        return 0., ""
    value, note = building_value(card, view)
    if not value:
        return 0., ""
    deck = _buildings(board)
    name, theme = card["card"], card["building_type"]
    copies = [c for c in deck if c.get("card") == name]
    names = {c.get("card") for c in deck}
    effects = card.get("effects") or []
    area = card["width"] * card["height"]
    p = card["price"]
    if name == "StreetShop" and len(copies) == 1 and area == 1 and card.get("effects") is not None and 19 not in effects:
        last = view["level"].get("last_result") or {}
        target = _num(view["level"].get("target"))
        swaps = min(2, _num(board.get("discard_actions")))
        hand_coupons = _owned_coupons(view) & {"CouponHandSize", "CouponHandSizePlus"}
        draw_reach = min(1., (5 + len(hand_coupons) + swaps) / (len(roster) + 1))
        expected_cash = 3 * swaps * draw_reach
        if (last.get("passed") is True and target > 0 and _num(last.get("after")) >= 1.25 * target
                and swaps >= 1 and p <= expected_cash):
            return 2.3 + expected_cash - p, "低价补第二栋街边小铺，已有达标余量时让同一次换牌多赚1金币"
    if copies:
        # A duplicate must provide a concrete upgrade unavailable on that card.
        improves = bool(set(effects) & {1, 2, 7, 11, 13}) and all(not set(effects) <= set(c.get("effects") or []) for c in copies)
        if not improves or len(copies) >= 2 or area > 1:
            return 0., ""
    if len(deck) >= 10 or (area > 1 and any(
            _area(c) > 1 for c in deck)):
        return 0., ""
    if area > 1:
        # Capacity density has no value when the bigger footprint removes a
        # slot used by the current buildings. Shop boards have no occupied cells.
        cells = board.get("free_cells")
        if (board.get("geometry_known") is not True or not isinstance(cells, list)
                or any(_area(c) == 0 for c in deck) or area + sum(map(_area, deck)) > len(cells)):
            return 0., ""
    combo = (name == "Arcade" and bool(names & {"Gacha", "ThemePark"})
             or name in {"Gacha", "ThemePark"} and "Arcade" in names
             or name == "StreetShop" and name not in names
             or theme == "Transport" and not any(c.get("building_type") == "Transport" for c in deck))
    density = _num(card.get("base_capacity")) / area
    pool_density = sorted(_num(c.get("base_capacity")) /
                          max(1, _num(c.get("width")) * _num(c.get("height"))) for c in deck)
    median = pool_density[len(pool_density)//2] if pool_density else 0
    distinct_dining = (area == 1 and theme == "Dining" and name != "OneCafe"
                       and "OneCafe" in names and not any(c.get("building_type") == "Dining"
                           and c.get("card") != "OneCafe" for c in deck))
    if not (combo or distinct_dining or density >= max(20, 1.4*median)):
        return 0., ""
    if area > 1 and (density < 20 or (p > 8 and not (combo and density >= 25 and view["shop"]["money"] - p >= 8))):
        return 0., ""
    utility = (3.5 if combo or distinct_dining else 2.4) + min(1.8, density / 25) - .25*max(0, len(deck)-7)
    return utility, ("补齐现有联动或缺少的建筑职能" if combo or distinct_dining else "单位地块容量明显高于当前牌组") + f"，{note}"


def coupon_value(coupon, view):
    shop, board = view["shop"], view["board"]
    name = coupon.get("content")
    deck = board.get("permanent_deck") or []
    buildings = _buildings(board)
    if name in ("CouponHandSize", "CouponHandSizePlus", "CouponDiscardPlus"):
        return 7.6 if buildings else 0.
    if name == "CouponDiscard":
        return 5.8 if any(c.get("card") == "StreetShop" for c in buildings) else 4.8
    if name in ("CouponBonus", "CouponBonusPlus"):
        # The voucher raises the chance of generating an attachment. It does not
        # add one to an owned card or change the guaranteed first discard.
        return 5.2 if len(deck) >= 7 and shop["money"] >= 20 else 0.
    if name == "CouponInterest":
        left = shop["money"] - coupon["price"]
        if left >= 30:
            return 6.4
        return 4.8 if view["level"].get("act") == 1 and left >= 15 else 0.
    if name == "CouponInterestPlus":
        return 6.2
    if name in ("CouponDiscount", "CouponDiscountPlus"):
        left = shop["money"] - coupon["price"]
        if left < 12:
            return 0.
        chapter = _num(view["level"].get("act"))
        # With several shops ahead and enough cash to use the discount,
        # value it before further purchases from the current shelf.
        return 6.5 if 0 < chapter <= 5 and left >= 25 else 4.5
    if name in ("CouponSlot", "CouponSlotPlus"):
        return 3.7 if shop["money"] - coupon["price"] >= 12 else 0.
    if name in ("CouponReroll", "CouponRerollPlus"):
        return 3.2 if shop["money"] - coupon["price"] >= 12 else 0.
    return 0.


def buyable_offer(card):
    return (card.get("sold") is not True and valid_id(card.get("id")) and price(card.get("price"))
            and type(card.get("name_id")) is int and 0 < card["name_id"] < 2**32
            and type(card.get("number")) is int and 0 <= card["number"] < 2**32)


def supported_pack(pack):
    return (pack.get("content") in STRATEGY_PACKS and valid_id(pack.get("offer"))
            and pack.get("sold") is not True and price(pack.get("price")))


def reserved_purchase(view, target):
    """One pinned follow-up after a sale. Matching is by ID even if shelf indices changed."""
    def wait():
        return dict(status="wait",action=None,reason="预留的换入目标、报价或同店资格已变化，停止本次换入。",suggestion=None)
    if (not isinstance(target, dict) or not valid_id(target.get("id"))
            or not isinstance(target.get("card"), str) or not target["card"] or not price(target.get("price"))):
        return wait()
    shop, board = view["shop"], view["board"]
    if (view.get("identity",{}).get("phase") != 4 or not valid_id(target.get("generation"))
            or shop.get("generation") != target["generation"] or not price(shop.get("money"))
            or shop["money"] < target["price"]):
        return wait()
    kind = target.get("kind")
    if kind == "pack_candidate":
        pack = view["pack"]
        candidates = pack.get("candidates") or []
        if (pack.get("pending") is not True or pack.get("open") is not True or target["price"] != 0
                or not supported_pack_choices(pack.get("config"), pack.get("picks_left"), len(candidates))
                or not valid_id(target.get("pack_id")) or pack.get("id") != target.get("pack_id")):
            return wait()
        rows = [c for c in candidates if c.get("id")==target["id"] and c.get("card")==target["card"]]
        if len(rows)!=1 or not room_for(board,rows[0]) or not price(rows[0].get("index")):
            return wait()
        op, args = "pack_take", [rows[0]["index"]]
    else:
        if shop.get("ready") is not True or view.get("pack",{}).get("pending") is True:
            return wait()
        if kind == "pack":
            rows = [(i,c) for i,c in enumerate(shop.get("packs") or []) if c.get("offer")==target["id"]]
            if (len(rows)!=1 or not supported_pack(rows[0][1]) or not room_for(board)
                    or (rows[0][1]["content"],rows[0][1]["price"])!=(target["card"],target["price"])):
                return wait()
            op, args = "buy_pack", [rows[0][0]]
        elif kind == "card":
            rows = [c for c in shop.get("offers") or [] if c.get("id")==target["id"]]
            if (len(rows)!=1 or not buyable_offer(rows[0]) or (rows[0]["card"],rows[0]["price"])!=(target["card"],target["price"])
                    or rows[0].get("kind")!="策略" or not room_for(board,rows[0])):
                return wait()
            card = rows[0]
            op, args = "buy_card", [card["id"],card["name_id"],card["number"],card["price"]]
        else:
            return wait()
    if op not in view.get("capabilities",()):
        return wait()
    return dict(status="action",action=action_request(view,op,*args),reason=f"完成上次出售预留的换入目标{target['card']}。",suggestion=None)
