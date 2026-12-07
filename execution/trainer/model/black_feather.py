"""Seeded Black Feather N1 chapter-one environment. See README for the supported pool."""
import argparse
from collections import Counter
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from itertools import combinations
import json
from math import ceil, floor
from random import Random

from blind_env import GRID
from endless_rules import (DISCOUNT_COUPONS, boss_pool, discounted_price, flow, lookup, reroll_quote, row_name,
                           rows, sample_direct_cards, shop, skip, targets, weighted)
from planner import BUILD, CLOCKWISE, FLOW, Piece, Rules, border, evaluate, footprint


CONFIG = flow(1)
BLINDS = targets(1, 1)
CHARACTER, = lookup("character", "黑羽").values()
STARTERS = tuple(c["CardID"] for c in CHARACTER["InitialCards"])
EXTRA_BUILDINGS = ("Mcdonald", "Bread", "DeskGame", "Metro", "CommuHouse", "CityGarden",
                   "RainGarden", "GreenHall", "Konbini", "LargeStore", "LuxuryHall")
BUILDINGS = {k: rows("BuildingCards")[k] for k in STARTERS + EXTRA_BUILDINGS if k in rows("BuildingCards")}
NAMES = {k: row_name(k, r) for k, r in BUILDINGS.items()}
TRAFFIC = {"FlowMid": FLOW["小批客流"], "FlowLarge": FLOW["大批客流"]}
FUNCTIONS = {*TRAFFIC, "EmpowerRemove"}
STARTER_JOKERS = (
    "RefinedLifestyle", "CityLightShow", "GrandOpening", "LessIsMore", "LastStand",
    "EmptyLand", "MicroDistrict", "GluttonJoker", "StreetPerformance", "ToolkitJoker",
    "TurnoverSpecialist", "DelayedGratification", "ComparisonShopper", "GoldenJoker",
)
JOKERS = STARTER_JOKERS + (
    "CommercialBank", "FinancialAdvisor", "WorkingCapital", "WelcomeBack", "MembershipPass",
    "HighRiseJoker", "BoxOfficeChampion", "SpareRoom", "MysticSummit", "StrengthInNumbers",
    "RoadsideShops", "GourmetFrenzy", "PuzzleGame", "CityObserver", "ShootTheMoon",
    "GardenRenewal", "DemolitionOffice", "FirstCharge", "EarlyShowing", "MerchSales",
    "BrandFranchise", "ComboMeal", "NightEconomy", "Consumerism", "GreenCredit", "EcoNetwork", "Greenway",
    "BusPriorityLane", "ArrivalTraffic", "StationPartnership",
)
POOLS = {"starter": set(STARTERS) | set(TRAFFIC) | set(STARTER_JOKERS),
         "expanded": set(BUILDINGS) | FUNCTIONS | set(JOKERS)}
SHOP_POOL = POOLS["expanded"]
JOKER_VALUE = {k: rows("JokerCards")[k]["Common"]["Effects"][0]["Value"]
               for k in JOKERS if rows("JokerCards")[k]["Common"]["Effects"]}
POSITIVE = ("Shiny", "Hologram", "Glass", "Digital", "Laser", "Energy", "Steel")
BUILDING_POSITIVE_EDITIONS = frozenset((*POSITIVE, "Silver", "Recyclable"))
SCORING_JOKERS = frozenset((*JOKERS, "Blueprint"))
SCORING_JOKER_EDITIONS = frozenset(("", "Galaxy", "Hologram", "Silver"))
TAGS = skip(1, 1, "Small")["eligible"]
BOSSES = boss_pool(1, 1)["candidate_weights"]
SHELF = shop(1)
PACKS = rows("CardPacks")
PACK_TABLE = {"Joker": "JokerCards", "Building": "BuildingCards", "Empower": "EmpowerCards"}
INTEREST_MODELS = ("entry-rounded", "clear-floor")
CHARACTERS = ("黑羽", "薄荷")


@dataclass(frozen=True)
class Card:
    uid: int
    row: str
    edition: str = ""
    growth: int = 0  # counts qualifying events/units since this strategy was bought
    pending_growth: int = 0  # shop refreshes not yet committed when leaving the shop


@dataclass(frozen=True)
class Placed:
    card: Card
    cell: tuple
    flow: int = 0
    cleansed: bool = False
    locked: bool = False
    turned: bool = False
    settlements: int = 0


@dataclass(frozen=True)
class Offer:
    slot: int
    row: str
    price: int
    edition: str = ""


@dataclass(frozen=True)
class Action:
    kind: str
    ids: tuple = ()
    cell: tuple = ()
    slot: int = -1
    turned: bool = False


@dataclass(frozen=True)
class View:
    phase: str
    blind: int
    target: int
    boss: str
    tags: tuple
    wallet: int
    roster: tuple
    jokers: tuple
    cells: tuple
    hand: tuple
    board: tuple
    discard: tuple
    deck_count: int
    score: int
    plays: int
    swaps: int
    swaps_used: int
    debt_theme: str
    offers: tuple
    reroll_price: int
    land_price: int
    pending_tags: tuple
    double_tags: int
    entry_wallet: int
    interest_model: str
    interest_cap: int
    pool: str
    packs: tuple
    open_pack: str
    pack_options: tuple
    picks_left: int
    character: str = "黑羽"
    rules_version: int = 2


@lru_cache(maxsize=None)
def pack_pool(pack, rules_version=2):
    """Eligible rows only; a theme-box choice is itself a pack, never a strategy."""
    rule = PACKS[pack]
    if rule["ThemePackIDs"]:
        if rules_version == 1:
            return tuple(rule["ThemePackIDs"])
        return tuple(child for child in rule["ThemePackIDs"]
                     if len(pack_pool(child)) >= PACKS[child]["CandidateCount"])
    category = rule["AllowCategories"][0].split("::")[-1]
    theme = rule["Theme"].split("::")[-1]
    eligible = []
    for k, card in rows(PACK_TABLE[category]).items():
        if k not in SHOP_POOL or card["Common"]["bRequiresUnlockForRandomPool"]:
            continue
        rarity = card["Common"]["Rarity"].split("::")[-1]
        if rules_version >= 2 and SHELF["direct_rarity_weights"]["Weight" + rarity] <= 0:
            continue
        if theme != "Max" and card.get("JokerType", card.get("BldType", "")).split("::")[-1] != theme:
            continue
        eligible.append(k)
    return tuple(eligible)


def pack_offers(rng, rules_version=2):
    allowed = [k for k in SHELF["rule"]["PackIDs"] if "Phantom" not in k
               and len(pack_pool(k, rules_version)) >= PACKS[k]["CandidateCount"]]
    # The N1 shelf lists the outer boxes through the base strategy packs' UpgradePackId.
    boxes = [PACKS[k]["UpgradePackId"] for k in allowed
             if "EHTBalatroCardCategory::Joker" in PACKS[k]["AllowCategories"]]
    allowed.extend(k for k in boxes if k in PACKS and PACKS[k]["ThemePackIDs"]
                   and len(pack_pool(k, rules_version)) >= PACKS[k]["CandidateCount"])
    offers = []
    for slot in range(SHELF["pack_slots"]):
        by_rarity = {}
        for k in allowed:
            rarity = PACKS[k]["Rarity"].split("::")[-1]
            by_rarity.setdefault(rarity, []).append(k)
        rarity = weighted(rng, {r: SHELF["rule"]["PackWeights"]["Weight" + r] for r in by_rarity})
        k = rng.choice(by_rarity[rarity])
        offers.append(Offer(slot, k, PACKS[k]["Cost"]))
        allowed.remove(k)
    return offers


def interest_quote(entry_wallet, before_reward, model, cap):
    if model == "entry-rounded":
        basis = max(0, entry_wallet)
        amount = (basis + 2) // 5  # nearest integer for a balance in whole coins
    elif model == "clear-floor":
        basis = max(0, before_reward)
        amount = basis // 5
    else:
        raise ValueError(f"Unknown interest model: {model}")
    return basis, min(amount, cap)


def neighbors(cell):
    x, y = cell
    return tuple((x + dx, y + dy) for dx, dy in CLOCKWISE)


def area(b):
    return footprint(NAMES[b.card.row], *b.cell, b.turned)


def orientations(row):
    w, h = BUILD[NAMES[row]][:2]
    return (False,) if w == h else (False, True)


def fits(row, cell, turned, free):
    return footprint(NAMES[row], *cell, turned) <= free


def has_theme(card, theme):
    return card.edition == "Digital" or BUILDINGS[card.row]["BldType"].endswith("::" + theme)


def negative(card, boss, debt_theme):
    if boss == "SectorDebt" and BUILDINGS[card.row]["BldType"] == debt_theme:
        return "Debt"
    return {"PollutionIncident": "Pollution", "RelocationBan": "Nail"}.get(boss, "")


@lru_cache(maxsize=32768)
def building_scores(board, boss, pass_held=False, bus_count=0, greenway_count=0):
    pieces = []
    for b in board:
        edition = b.card.edition
        cap = 50 * (edition == "Laser") + 10 * b.cleansed
        if boss == "PollutionIncident" and not b.cleansed:
            cap -= 10
        pieces.append(Piece(NAMES[b.card.row], *b.cell, turned=b.turned, past=b.settlements,
                            flow=b.flow + 30 * (edition == "Glass"),
                            capacity_bonus=cap, conversion_bonus={"Glass": .3, "Energy": .5}.get(edition, 0),
                            digital=edition == "Digital"))
    audit = {}
    effects = frozenset(("会员通票",)) if pass_held else frozenset()
    evaluate(tuple(pieces), Rules(effects=effects, traffic_multiplier=1.5**bus_count,
                                  nature_adjacent_bonus=.3*greenway_count), audit=audit)
    return tuple((p["base_points"], p["triggers"], p["flow"] > p["capacity"], p["scoring_flow"] == p["capacity"],
                  p["traffic_sources"])
                 for p in audit["pieces"])


@lru_cache(maxsize=8192)
def nature_beneficiaries(board):
    aura = frozenset().union(*(border(area(b)) for b in board if b.card.row in ("GreenHall", "RainGarden")))
    return sum(bool(area(b) & aura) and BUILDINGS[b.card.row]["BaseCapacity"] > 0 and
               not has_theme(b.card, "Nature") for b in board)


def _check_scoring_rack(jokers):
    for card in jokers:
        if card.row not in SCORING_JOKERS:
            raise NotImplementedError(f"Unmodeled chapter strategy: {card.row}")
        if card.edition not in SCORING_JOKER_EDITIONS:
            raise NotImplementedError(f"Unmodeled chapter strategy attachment: {card.row}/{card.edition}")


def settlement(v):
    """Project the chapter model from public inputs. Commit glass breakage separately."""
    _check_scoring_rack(v.jokers)
    boss = v.boss if v.blind == 2 else ""
    rack = tuple(c.row for c in v.jokers)
    parts = building_scores(v.board, boss, "MembershipPass" in rack, rack.count("BusPriorityLane"), rack.count("Greenway"))
    chips = sum(p[0] for p in parts)
    editions = [b.card.edition for b in v.board]
    chips += 50 * editions.count("Silver")
    mult = 1 + editions.count("Hologram")
    occupied = frozenset().union(*(area(b) for b in v.board))
    names = {b.card.row for b in v.board}
    large = sum(len(area(b)) >= 2 for b in v.board)
    entertainment = [p[1] for b, p in zip(v.board, parts) if has_theme(b.card, "Entertainment")]
    income = sum(p[1] for b, p in zip(v.board, parts) if b.card.edition == "Shiny")
    for b, p in zip(v.board, parts):
        if b.card.row == "Konbini":
            income += border(area(b)) <= occupied
        elif b.card.row == "LuxuryHall" and p[3]:
            income += 2
        elif b.card.row == "LargeStore":
            # Official condition OtherDistinctCards excludes the source instance.
            income += 1 if b.settlements else len({o.card.row for o in v.board if o != b}) // 2
    for slot, c in enumerate(v.jokers):
        ability = c
        if c.row == "Blueprint":
            # Both observed targets are adjacent to the copy. Apply their
            # scoring value here, leaving the edition on its physical card.
            target = v.jokers[slot + 1] if slot + 1 < len(v.jokers) else None
            if target and target.row not in ("FinancialAdvisor", "RefinedLifestyle"):
                raise NotImplementedError(f"Unverified Blueprint scoring target: {target.row}")
            ability = target
        row = ability.row if ability else ""
        value = JOKER_VALUE.get(row, 0)
        if row == "RefinedLifestyle":
            enhanced = sum(x.edition in BUILDING_POSITIVE_EDITIONS for x in v.roster if x.row in BUILDINGS)
            mult *= 1 + value * enhanced
        elif row == "GrandOpening" or (row == "LessIsMore" and len(v.board) <= 8):
            mult += value
        elif row == "LastStand" and v.plays == 1:
            mult *= value
        elif row == "CityLightShow":
            mult += value * len(BUILDING_POSITIVE_EDITIONS.intersection(editions))
        elif row == "MicroDistrict":
            chips += value * (len(v.board) - large)
        elif row == "EmptyLand":
            chips += value * (len(v.cells) - len(occupied))
        elif row == "ToolkitJoker":
            chips += value * sum(x.row in FUNCTIONS for x in v.roster)
        elif row == "GluttonJoker":
            chips += value * sum(has_theme(b.card, "Dining") for b in v.board)
        elif row == "StreetPerformance":
            chips += value * len(entertainment)
        elif row in ("FinancialAdvisor", "WelcomeBack", "DemolitionOffice"):
            mult += value * ability.growth
        elif row == "WorkingCapital":
            chips += value * (max(0, v.wallet) // 10)
        elif row == "HighRiseJoker":
            chips += value * large
            mult += rows("JokerCards")[row]["Common"]["Effects"][1]["Value"] * large
        elif row == "BoxOfficeChampion":
            mult += rows("JokerCards")[row]["HighestSettlementEntertainmentMult"] * max(entertainment, default=0)
        elif row == "SpareRoom" and any(x.row in BUILDINGS for x in v.hand):
            chips += value
        elif row == "MysticSummit" and v.swaps == 0:
            mult += value
        elif row == "StrengthInNumbers":
            mult += value * len(v.jokers)
        elif row == "RoadsideShops":
            chips += value * sum(not border(area(b)).issubset(v.cells) for b in v.board)
        elif row == "GourmetFrenzy":
            mult += value * sum(has_theme(b.card, "Dining") for b in v.board)
        elif row == "PuzzleGame" and len(occupied) == len(v.cells):
            mult *= value
        elif row == "CityObserver":
            chips += value * len(names)
        elif row == "ShootTheMoon":
            mult += value * sum(x.row in FUNCTIONS for x in v.hand)
        elif row == "FirstCharge":
            mult *= value if v.plays == CONFIG["HandsPerRound"] else 1
        elif row == "EarlyShowing":
            chips += value * min(12, sum(entertainment))
        elif row == "MerchSales" and max(entertainment, default=0) >= 3:
            income += int(value)
        elif row == "BrandFranchise":
            pairs = Counter(b.card.row for b in v.board if has_theme(b.card, "Dining"))
            mult += value * sum(n >= 2 for n in pairs.values())
        elif row == "ComboMeal":
            dining = [b for b in v.board if has_theme(b.card, "Dining")]
            chips += value * sum(any(b.card.row != other.card.row and border(area(b)) & area(other)
                                     for other in dining) for b in dining)
        elif row == "NightEconomy":
            mult += value * (2 if v.plays == 1 else 1) * sum(has_theme(b.card, "Consumption") for b in v.board)
        elif row == "EcoNetwork":
            chips += value * nature_beneficiaries(v.board)
        elif row == "ArrivalTraffic":
            chips += value * sum(bool(p[4]) for p in parts)
        elif row == "StationPartnership":
            mult += value * len(set().union(*(p[4] for p in parts)))
        if c.edition == "Galaxy":
            mult *= 1.5
        elif c.edition == "Hologram":
            mult += 1
        elif c.edition == "Silver":
            chips += 50
    mult *= 1.5 ** sum(c.edition == "Steel" for c in v.hand)
    raw = chips * mult * (.75 if boss == "BusinessTax" else 1)
    blocked = (boss == "CongestionPenalty" and any(p[2] for p in parts) or
               v.plays == 1 and any(c.row == "FirstCharge" for c in v.jokers))
    # Retail previews round to the nearest point. Keep historical lower ties
    # until a retail receipt distinguishes the two outcomes at exactly .5.
    points = floor(raw + 1e-9) if v.rules_version == 1 else ceil(raw - .5)
    return (0 if blocked else points), income


def play_card(hand, board, action):
    card = next(c for c in hand if c.uid == action.ids[0])
    hand = tuple(c for c in hand if c != card)
    if action.kind == "place":
        return hand, (*board, Placed(card, action.cell, turned=action.turned))
    if action.kind == "demolish":
        return hand, tuple(b for b in board if b.cell != action.cell)
    return hand, tuple(replace(b, flow=b.flow + TRAFFIC[card.row]) if b.cell == action.cell else b
                       for b in board)


def clear_reward(v):
    """Same wallet calculation for a committed clear and a public policy projection."""
    _check_scoring_rack(v.jokers)
    rack = tuple(c.row for c in v.jokers)
    cap = v.interest_cap + rack.count("CommercialBank") * sum(has_theme(b.card, "Consumption") for b in v.board)
    basis, interest = interest_quote(v.entry_wallet, v.wallet, v.interest_model, cap)
    board_reward = sum(b.card.row == "Takoyaki" for b in v.board)
    other = board_reward + int(JOKER_VALUE["GoldenJoker"]) * rack.count("GoldenJoker")
    if "GreenCredit" in rack:
        other += (nature_beneficiaries(v.board) // 2) * rack.count("GreenCredit")
    if not v.swaps_used:
        other += int(JOKER_VALUE["DelayedGratification"]) * v.swaps * rack.count("DelayedGratification")
    if v.blind == 2:
        other += sum(25 * n for tag, n in v.pending_tags if tag == "tag_investment")
        other -= 2 * sum(not b.cleansed and negative(b.card, v.boss, v.debt_theme) == "Debt" for b in v.board)
    reward = BLINDS[v.blind]["clear_reward"]
    return dict(reward=reward, interest=interest, entry_wallet=v.entry_wallet, wallet_before_reward=v.wallet,
                interest_base=basis, effective_interest_cap=cap, board_clear_income=board_reward,
                other_income=other, wallet=v.wallet + reward + interest + other)


class Chapter:
    def __init__(self, seed, *, interest_model="entry-rounded", interest_cap=5, pool="expanded",
                 character="黑羽", discount_coupon=None, rules_version=2):
        if interest_model not in INTEREST_MODELS or type(interest_cap) is not int or interest_cap < 0:
            raise ValueError("Invalid interest model or cap")
        self.interest_model = interest_model
        self.interest_cap = interest_cap
        if pool not in POOLS:
            raise ValueError(f"Unknown shop pool: {pool}")
        self.pool = pool
        if character not in CHARACTERS or rules_version not in (1, 2):
            raise ValueError("Unsupported character or chapter rules version")
        if discount_coupon is not None and discount_coupon not in DISCOUNT_COUPONS:
            raise ValueError("Unsupported starting discount coupon")
        self.character = character
        self.discount_coupon = discount_coupon
        self.rules_version = rules_version
        assistant, = lookup("character", character).values()
        # Independent streams prevent a shop refresh from advancing the next deal or edition roll.
        self._rng = {k: Random(f"black-feather-n1/1:{seed}:{k}")
                     for k in ("preview", "deal", "edition", "shop", "effect", "packs")}
        self.roster = [Card(i + 1, card["CardID"]) for i, card in enumerate(assistant["InitialCards"])]
        self.next_uid = len(self.roster) + 1
        self.jokers = []
        self.wallet = CONFIG["StartMoney"]
        self.entry_wallet = self.wallet
        self.cells = set(GRID)
        self.boss = weighted(self._rng["preview"], BOSSES)
        self.tags = tuple(weighted(self._rng["preview"], TAGS) for _ in range(2))
        self.pending_tags = []
        self.double_tags = 0
        self.phase = "route"
        self.blind = 0
        self.history = []
        self.results = []
        self.hand = self.board = self.discard = ()
        self._draw_pile = []
        self.plays = self.swaps = self.swaps_used = self.score = 0
        self.debt_theme = ""
        self.offers = []
        self.packs = []
        self.open_pack = ""
        self.pack_options = ()
        self.picks_left = 0
        self.rerolls = self.paid_rerolls = self.land_discount = 0
        self.free_start = False
        self.remaining_free_rerolls = 0

    def _count(self, row):
        return sum(c.row == row for c in self.jokers)

    def observe(self):
        return View(self.phase, self.blind, BLINDS[self.blind]["base_target"], self.boss, self.tags,
                    self.wallet, tuple(self.roster), tuple(self.jokers), tuple(sorted(self.cells)), self.hand,
                    self.board, self.discard, len(self._draw_pile), self.score, self.plays, self.swaps,
                    self.swaps_used, self.debt_theme, tuple(self.offers), self._reroll_price(), self._land_price(),
                    tuple(self.pending_tags), self.double_tags, self.entry_wallet, self.interest_model, self.interest_cap,
                    self.pool, tuple(self.packs), self.open_pack, self.pack_options, self.picks_left,
                    self.character, self.rules_version)

    def _free_rerolls(self):
        first_refresh_bonus = not self.rerolls and self._count("ComparisonShopper") > 0
        return self.remaining_free_rerolls + int(first_refresh_bonus)

    def _reroll_price(self):
        if self._free_rerolls():
            return 0
        if self.free_start:
            return self.paid_rerolls
        return reroll_quote("standard", self.paid_rerolls + 1)["price"]

    def _land_price(self):
        base = max(0, 3 + 2 * (len(self.cells) - len(GRID)) - self.land_discount)
        return discounted_price(base, self.discount_coupon, plot=True)

    def legal_actions(self):
        if self.phase == "route":
            return (Action("enter"), Action("skip")) if BLINDS[self.blind]["can_skip"] else (Action("enter"),)
        actions = []
        if self.phase == "theme":
            return tuple(Action("choose_theme", slot=i) for i in range(len(self.pack_options)))
        if self.phase == "pack":
            return (Action("finish_pack"), *(Action("take_card", slot=i) for i, row in enumerate(self.pack_options)
                                            if row not in JOKERS or len(self.jokers) < CONFIG["MaxJokers"]))
        if self.phase == "shop":
            actions = [Action("leave")]
            actions.extend(Action("buy_pack", slot=o.slot) for o in self.packs if o.price <= self.wallet)
            actions.extend(Action("buy", slot=o.slot) for o in self.offers if o.price <= self.wallet and
                           (o.row not in JOKERS or len(self.jokers) < CONFIG["MaxJokers"]))
            if self.wallet >= self._reroll_price():
                actions.append(Action("reroll"))
            if self.wallet >= self._land_price():
                edge = {n for c in self.cells for n in neighbors(c) if n not in self.cells
                        and all(-2 <= t <= 4 for t in n)}
                actions.extend(Action("land", cell=n) for n in sorted(edge))
        elif self.phase == "playing":
            actions = [Action("settle")]
            if self.score >= BLINDS[self.blind]["base_target"]:
                actions.append(Action("clear"))
            occupied = frozenset().union(*(area(b) for b in self.board))
            free = self.cells - occupied
            for c in self.hand:
                if c.row in TRAFFIC:
                    actions.extend(Action("flow", (c.uid,), b.cell) for b in self.board
                                   if BUILDINGS[b.card.row]["BaseCapacity"] > 0)
                elif c.row == "EmpowerRemove":
                    actions.extend(Action("demolish", (c.uid,), b.cell) for b in self.board
                                   if self.blind != 2 or self.boss != "RelocationBan" or b.cleansed)
                else:
                    actions.extend(Action("place", (c.uid,), xy, turned=d) for xy in sorted(free)
                                   for d in orientations(c.row) if fits(c.row, xy, d, free))
            for b in self.board:
                if not b.locked and (self.blind != 2 or self.boss != "RelocationBan" or b.cleansed):
                    available = free | area(b)
                    actions.extend(Action("move", (b.card.uid,), xy, turned=d) for xy in sorted(available)
                                   for d in orientations(b.card.row) if (xy, d) != (b.cell, b.turned)
                                   and fits(b.card.row, xy, d, available))
            fee = self.blind == 2 and self.boss == "DisposalFee"
            if self._draw_pile and self.swaps > 0 and (not fee or self.wallet >= 10):
                ids = sorted(c.uid for c in self.hand)
                actions.extend(Action("swap", group) for n in range(1, len(ids) + 1)
                               for group in combinations(ids, n))
        if self.phase in ("shop", "playing"):
            actions.extend(Action("move_joker", (c.uid,), slot=i) for j, c in enumerate(self.jokers)
                           for i in range(len(self.jokers)) if i != j)
        return tuple(actions)

    def _draw(self, count):
        count = min(count, CONFIG["StartHandSize"] - len(self.hand), len(self._draw_pile))
        self.hand += tuple(self._draw_pile[:count])
        del self._draw_pile[:count]

    def _enter(self):
        self.entry_wallet = self.wallet
        self._draw_pile = self.roster.copy()
        self._rng["deal"].shuffle(self._draw_pile)
        self.hand = self.board = self.discard = ()
        self.score = self.swaps_used = 0
        self.plays, self.swaps = CONFIG["HandsPerRound"], CONFIG["DiscardsPerRound"]
        self.debt_theme = ""
        if self.blind == 2 and self.boss == "SectorDebt":
            themes = Counter(BUILDINGS[c.row]["BldType"] for c in self.roster if c.row in BUILDINGS)
            most = max(themes.values())
            self.debt_theme = self._rng["effect"].choice(sorted(k for k in themes if themes[k] == most))
        self._draw(CONFIG["StartHandSize"])
        self.phase = "playing"

    def _swap(self, ids):
        cards = [c for c in self.hand if c.uid in ids]
        fee = 10 if self.blind == 2 and self.boss == "DisposalFee" else 0
        income = sum(b.card.row == "StreetShop" for b in self.board)
        self.wallet += income - fee
        granted = ""
        if (self.character == "黑羽" and not self.swaps_used and len(cards) == 1
                and cards[0].row in BUILDINGS and not cards[0].edition):
            old = cards[0]
            upgraded = replace(old, edition=self._rng["edition"].choice(POSITIVE))
            self.roster[self.roster.index(old)] = upgraded
            cards[0] = upgraded
            granted = upgraded.edition
        self.hand = tuple(c for c in self.hand if c.uid not in ids)
        self.discard += tuple(cards)
        self._draw(3 if self.blind == 2 and self.boss == "FixedSupply" else len(ids))
        if self.swaps_used or not self._count("TurnoverSpecialist"):
            self.swaps -= 1
        self.swaps_used += 1
        return dict(swap_fee=fee, street_shop_income=income, granted=granted)

    def _settle(self):
        points, income = settlement(self.observe())
        self.score += points
        self.wallet += income
        self.plays -= 1
        self.board = tuple(replace(b, flow=0, settlements=b.settlements + 1) for b in self.board
                           if b.card.edition != "Glass" or self._rng["effect"].random() >= .25)
        self._draw(3 if self.blind == 2 and self.boss == "FixedSupply" else CONFIG["StartHandSize"])
        if not self.plays:
            if self.score >= BLINDS[self.blind]["base_target"]:
                self._clear()
            else:
                self.results.append(dict(blind=BLINDS[self.blind]["kind"], result="failed", score=self.score,
                                         target=BLINDS[self.blind]["base_target"]))
                self.phase = "failed"
        return dict(points=points, building_income=income)

    def _clear(self):
        receipt = clear_reward(self.observe())
        self._grow("FinancialAdvisor", receipt["interest"])
        self.wallet = receipt["wallet"]
        self.results.append(dict(blind=BLINDS[self.blind]["kind"], result="cleared", score=self.score,
                                 target=BLINDS[self.blind]["base_target"], **receipt))
        if self.blind == 2:
            self.phase = "won"
        else:
            self._open_shop()

    def _skip_blind(self):
        tag = self.tags[self.blind]
        mode = rows("SkipTags")[tag]["DoubleMode"].split("::")[-1]
        n = 1
        if self.double_tags and mode != "None":
            n += self.double_tags
            self.double_tags = 0
        if tag == "tag_double":
            self.double_tags += 1
        elif tag == "tag_economy":
            cap = int(rows("SkipTags")[tag]["Effects"][0]["MaxValue"])
            self.wallet += n * min(cap, self.wallet)
        elif tag == "tag_boss_reroll":
            self.boss = weighted(self._rng["preview"], {k: w for k, w in BOSSES.items() if k != self.boss})
        else:
            self.pending_tags.append((tag, n))
        self.results.append(dict(blind=BLINDS[self.blind]["kind"], result="skipped", tag=tag, count=n,
                                 target=BLINDS[self.blind]["base_target"], wallet=self.wallet))
        self._next_blind()

    def _next_blind(self):
        self.blind += 1
        self.phase = "route"
        self.score = self.plays = self.swaps = self.swaps_used = 0
        self._draw_pile = []
        self.hand = self.board = self.discard = ()
        self.offers = []
        self.packs = []

    def _stock(self):
        sampled = sample_direct_cards(self._rng["shop"], SHELF["rule"], SHELF["direct_rarity_weights"],
                                      False, allowed_rows=POOLS[self.pool])
        self.offers = [Offer(o["slot"], o["row"], discounted_price(o["base_price"], self.discount_coupon))
                       for o in sampled]

    def _open_shop(self):
        self.phase = "shop"
        self.rerolls = self.paid_rerolls = self.land_discount = 0
        self.free_start = False
        self.remaining_free_rerolls = int(self.character == "薄荷")
        self._stock()
        self.packs = pack_offers(self._rng["packs"], self.rules_version) if self.pool == "expanded" else []
        if self.discount_coupon:
            self.packs = [replace(o, price=discounted_price(o.price, self.discount_coupon)) for o in self.packs]
        for tag, n in self.pending_tags:
            if tag == "tag_investment":
                continue
            if tag == "tag_d6":
                self.free_start = True
            elif tag == "tag_land_grant":
                self.land_discount += 3 * n
            elif tag == "tag_uncommon":
                rare = [k for k in JOKERS if k in POOLS[self.pool] and rows("JokerCards")[k]["Common"]["Rarity"].endswith("::Rare")]
                for _ in range(n):
                    self.offers.append(Offer(len(self.offers), self._rng["shop"].choice(rare), 0))
            else:
                edition = {"tag_foil": "Silver", "tag_holographic": "Hologram", "tag_polychrome": "Galaxy"}[tag]
                eligible = [i for i, o in enumerate(self.offers)
                            if (o.row in JOKERS or (edition != "Galaxy" and o.row in BUILDINGS)) and not o.edition]
                for i in self._rng["shop"].sample(eligible, min(n, len(eligible))):
                    self.offers[i] = replace(self.offers[i], price=0, edition=edition)
        self.pending_tags = [(k, n) for k, n in self.pending_tags if k == "tag_investment"]

    def _grow(self, row, units=1):
        self.jokers = [replace(c, growth=c.growth + units) if c.row == row else c for c in self.jokers]

    def _reveal_pack(self, pack):
        rule = PACKS[pack]
        self.open_pack = pack
        self.phase = "theme" if rule["ThemePackIDs"] else "pack"
        count = max(rule["CandidateCount"], rule["CardCount"])
        self.pack_options = tuple(self._rng["packs"].sample(pack_pool(pack, self.rules_version), count))
        self.picks_left = rule["CardCount"]

    def _acquire(self, row, edition=""):
        dest = self.jokers if row in rows("JokerCards") else self.roster
        dest.append(Card(self.next_uid, row, edition))
        self.next_uid += 1
        return dest[-1].uid

    def step(self, action):
        if action not in self.legal_actions():
            raise ValueError(f"Illegal {self.phase} action: {action}")
        entry = dict(blind=BLINDS[self.blind]["kind"], phase=self.phase, action=asdict(action),
                     wallet_before=self.wallet)
        in_hand = {c.uid for c in self.hand}
        if action.kind == "enter":
            self._enter()
        elif action.kind == "skip":
            self._skip_blind()
        elif action.kind == "swap":
            entry.update(self._swap(action.ids))
            entry["discarded"] = [asdict(c) for c in self.discard if c.uid in action.ids]
        elif action.kind in ("place", "flow", "demolish"):
            if action.kind == "demolish":
                removed = next(b.card for b in self.board if b.cell == action.cell)
                entry["removed"] = removed.uid
                if not has_theme(removed, "Transport"):
                    self._grow("DemolitionOffice")
                if has_theme(removed, "Nature"):
                    self.wallet += 4 * self._count("GardenRenewal")
            self.hand, self.board = play_card(self.hand, self.board, action)
            if action.kind == "place" and self.board[-1].card.row == "DeskGame":
                self._draw(1)
            if action.kind == "place" and self.board[-1].card.row == "LittleGreen" and self.blind == 2:
                near = border(area(self.board[-1]))
                choices = [b for b in self.board if area(b) & near and not b.cleansed and
                           negative(b.card, self.boss, self.debt_theme)]
                if choices:
                    b = self._rng["effect"].choice(choices)
                    entry["cleansed"] = b.card.uid
                    self.board = tuple(replace(p, cleansed=True) if p == b else
                                       replace(p, locked=True) if p == self.board[-1] else p for p in self.board)
        elif action.kind == "move":
            self.board = tuple(replace(b, cell=action.cell, turned=action.turned) if b.card.uid == action.ids[0] else b
                               for b in self.board)
        elif action.kind == "settle":
            entry.update(self._settle())
        elif action.kind == "clear":
            self._clear()
        elif action.kind == "move_joker":
            ix = next(i for i, c in enumerate(self.jokers) if c.uid == action.ids[0])
            self.jokers.insert(action.slot, self.jokers.pop(ix))
        elif action.kind == "buy":
            offer = next(o for o in self.offers if o.slot == action.slot)
            self.wallet -= offer.price
            self.wallet += self._count("Consumerism")
            entry["acquired_uid"] = self._acquire(offer.row, offer.edition)
            self.offers.remove(offer)
            entry["offer"] = asdict(offer)
        elif action.kind == "buy_pack":
            offer = next(o for o in self.packs if o.slot == action.slot)
            self.wallet -= offer.price
            self.packs.remove(offer)
            entry["offer"] = asdict(offer)
            self._reveal_pack(offer.row)
        elif action.kind == "choose_theme":
            self._reveal_pack(self.pack_options[action.slot])
        elif action.kind in ("take_card", "finish_pack"):
            if action.kind == "take_card":
                row = self.pack_options[action.slot]
                entry.update(taken=row, acquired_uid=self._acquire(row))
                self.pack_options = self.pack_options[:action.slot] + self.pack_options[action.slot+1:]
                self.picks_left -= 1
            if not self.picks_left or action.kind == "finish_pack":
                self.phase, self.open_pack, self.pack_options, self.picks_left = "shop", "", (), 0
        elif action.kind == "land":
            self.wallet -= self._land_price()
            self.cells.add(action.cell)
        elif action.kind == "reroll":
            entry["reroll_cost"] = self._reroll_price()
            self.wallet -= entry["reroll_cost"]
            self.wallet += 2 * self._count("Consumerism")
            if self.rules_version == 1:
                self._grow("WelcomeBack")
            else:
                self.jokers = [replace(c, pending_growth=c.pending_growth + 1) if c.row == "WelcomeBack" else c
                               for c in self.jokers]
            free = self._free_rerolls()
            if free:
                self.remaining_free_rerolls = free - 1
            else:
                self.paid_rerolls += 1
            self.rerolls += 1
            self._stock()
        elif action.kind == "leave":
            self.jokers = [replace(c, growth=c.growth + c.pending_growth, pending_growth=0)
                           if c.pending_growth else c for c in self.jokers]
            self._next_blind()
        if action.kind in ("enter", "swap", "settle", "place"):
            entry["drawn"] = [asdict(c) for c in self.hand if c.uid not in in_hand]
            entry.update(plays_left=self.plays, swaps_left=self.swaps)
        if self.phase == "shop" and (entry["phase"] != "shop" or action.kind == "reroll"):
            entry["shelf"] = [asdict(o) for o in self.offers]
            entry["packs"] = [asdict(o) for o in self.packs]
        if action.kind in ("buy_pack", "choose_theme"):
            entry.update(open_pack=self.open_pack, options=self.pack_options, picks_left=self.picks_left)
        entry.update(wallet=self.wallet, score=self.score, next_phase=self.phase)
        self.history.append(entry)
        return self.observe()


def baseline(v, actions):
    """A deterministic example agent. Receives the same public view as an external policy."""
    if v.phase in ("theme", "pack"):
        return next((a for a in actions if a.kind in ("choose_theme", "take_card")), Action("finish_pack"))
    if v.phase == "route":
        if v.blind < 2 and v.tags[v.blind] in ("tag_economy", "tag_investment"):
            return Action("skip")
        return Action("enter")
    if v.phase == "shop":
        priorities = ("EmptyLand", "MicroDistrict", "ToolkitJoker", "LessIsMore", "RefinedLifestyle",
                      "LastStand", "GrandOpening", "GluttonJoker", "StreetPerformance", "FlowLarge",
                      "GoldenJoker", "BikeStation", "FlowMid")
        affordable = {a.slot for a in actions if a.kind == "buy"}
        for row in priorities:
            for o in v.offers:
                if o.slot in affordable and o.row == row and (o.price == 0 or
                        not any(c.row == row for c in v.jokers) and
                        (row in JOKERS or sum(c.row == row for c in v.roster) < 2)):
                    return Action("buy", slot=o.slot)
        if Action("reroll") in actions and v.wallet >= v.reroll_price + 6:
            return Action("reroll")
        return Action("leave")

    if Action("clear") in actions:
        return Action("clear")
    if v.character == "黑羽" and not v.swaps_used:
        for row in ("LittleGreen", "StreetShop", "Takoyaki", "Arcade", "OneCafe"):
            for c in v.hand:
                a = Action("swap", (c.uid,))
                if c.row == row and not c.edition and a in actions:
                    return a

    score_now, _ = settlement(v)
    best = None
    best_key = None
    for a in actions:
        if a.kind not in ("place", "flow"):
            continue
        hand, board = play_card(v.hand, v.board, a)
        score, _ = settlement(replace(v, hand=hand, board=board))
        # A tied placement can set up the next building. Save a flow card with no immediate gain.
        if score < score_now or (a.kind == "flow" and score == score_now):
            continue
        x, y = a.cell
        centrality = -abs(x - 1) - abs(y - 1)
        key = (score, a.kind == "place", centrality)
        if best_key is None or key > best_key:
            best, best_key = a, key
    return best if best is not None else Action("settle")


def safe_exit(v):
    """Known wallet on clear, or a lower bound after ONE scoring action. No future draws."""
    score, earned = settlement(v)
    options = []
    if v.score >= v.target:
        options.append((clear_reward(v)["wallet"], "clear"))
    if v.score + score >= v.target:
        # Glass can break before the clear payout. Include each possible surviving subset.
        glass = tuple(b for b in v.board if b.card.edition == "Glass")
        safe = tuple(b for b in v.board if b.card.edition != "Glass")
        cash = min(clear_reward(replace(v, wallet=v.wallet + earned, board=safe + subset))["wallet"]
                   for n in range(len(glass) + 1) for subset in combinations(glass, n))
        options.append((cash, "settle"))
    return max(options, key=lambda item: item[0]) if options else None


def swap_projection(v, c):
    fee = 10 if v.blind == 2 and v.boss == "DisposalFee" else 0
    if not v.deck_count or not v.swaps or v.wallet < fee:
        return None
    cash = v.wallet - fee + sum(b.card.row == "StreetShop" for b in v.board)
    free = not v.swaps_used and any(j.row == "TurnoverSpecialist" for j in v.jokers)
    # Ignore the replacement hand card and the new positive edition for the score guarantee.
    return replace(v, wallet=cash, swaps_used=v.swaps_used + 1, swaps=v.swaps - int(not free),
                   hand=tuple(x for x in v.hand if x != c), deck_count=v.deck_count - 1)


def profitable_swap(v):
    best = None
    for c in v.hand:
        projected = swap_projection(v, c)
        if projected is None:
            break
        exit_option = safe_exit(projected)
        if exit_option is None:
            continue
        upgrade = v.character == "黑羽" and not v.swaps_used and c.row in BUILDINGS and not c.edition
        item = ((exit_option[0], int(upgrade)), Action("swap", (c.uid,)))
        if best is None or item[0] > best[0]:
            best = item
    return best


def harvest(v, actions, exit_option):
    """Keep a known winning exit after every optional action; prefer cash, then a permanent upgrade."""
    best_key, best = (exit_option[0], 0), Action(exit_option[1])
    swap = profitable_swap(v)
    if swap and swap[0] > best_key:
        best_key, best = swap
    for a in actions:
        if a.kind != "place":
            continue
        card = next(c for c in v.hand if c.uid == a.ids[0])
        # A random cleanse may change congestion. Use deterministic placements to certify an exit.
        if card.row == "LittleGreen" and v.blind == 2:
            continue
        hand, board = play_card(v.hand, v.board, a)
        projected = replace(v, hand=hand, board=board)
        safe = safe_exit(projected)
        if safe is None:
            continue
        key = (safe[0], 0)
        if card.row == "StreetShop":
            follow = profitable_swap(projected)
            if follow:
                key = max(key, follow[0])
        if key > best_key:
            best_key, best = key, a
    return best


ECONOMY_PICKS = ("EmptyLand", "MicroDistrict", "SpareRoom", "ToolkitJoker", "WorkingCapital", "RefinedLifestyle",
                 "FinancialAdvisor", "StreetShop", "LargeStore", "LuxuryHall", "Bread", "Metro", "DeskGame",
                 "Takoyaki", "GoldenJoker", "BikeStation", "FlowLarge")


def boss_clear_from_rack(v):
    """Can we beat the previewed boss with the current rack and two empty-board settlements?"""
    buildings = [c for c in v.roster if c.row in BUILDINGS]
    # At least one building must be in every possible opening hand for SpareRoom to count.
    if v.phase == "playing":
        hand = v.hand
    else:
        hand = ((Card(-1, buildings[0].row),)
                if buildings and len(v.roster) - len(buildings) < CONFIG["StartHandSize"] else ())
    boss = replace(v, blind=2, board=(), hand=hand, score=0, swaps=CONFIG["DiscardsPerRound"])
    return sum(settlement(replace(boss, plays=p))[0] for p in (2, 1)) >= BLINDS[2]["base_target"]


def income_policy(v, actions):
    if v.phase == "route":
        if v.blind == 1 and v.tags[1] in ("tag_economy", "tag_investment") and boss_clear_from_rack(v):
            return Action("skip")
        return Action("enter")
    if v.phase == "theme":
        for preferred in ("Consumption", "Dining", "Entertainment"):
            for a in actions:
                if PACKS[v.pack_options[a.slot]]["Theme"].endswith("::" + preferred):
                    return a
        return actions[0]
    if v.phase == "pack":
        choices = [a for a in actions if a.kind == "take_card"]
        for row in ECONOMY_PICKS:
            for a in choices:
                if v.pack_options[a.slot] == row:
                    return a
        return choices[0] if choices else Action("finish_pack")
    if v.phase == "shop":
        buys = {a.slot: a for a in actions if a.kind == "buy"}
        for row in ECONOMY_PICKS:
            for o in v.offers:
                if o.slot in buys and o.row == row and (not o.price or
                        (not any(c.row == row for c in v.jokers) and sum(c.row == row for c in v.roster) < 2)):
                    return buys[o.slot]
        for a in actions:
            if a.kind == "buy_pack":
                pack = next(o for o in v.packs if o.slot == a.slot)
                if "Joker" not in pack.row or len(v.jokers) < CONFIG["MaxJokers"]:
                    return a
        return baseline(v, actions)
    if v.phase == "playing":
        exit_option = safe_exit(v)
        if exit_option:
            return harvest(v, actions, exit_option)
        plays = tuple(a for a in actions if a.kind != "swap")
        candidate = baseline(v, plays)
        if candidate.kind in ("place", "flow"):
            hand, board = play_card(v.hand, v.board, candidate)
            if safe_exit(replace(v, hand=hand, board=board)):
                return candidate
        if v.blind == 2 and v.plays == 2 and not v.board and boss_clear_from_rack(v):
            return Action("settle")
        # If still short, put swap income on the board before using the first discard.
        desks = [a for a in actions if a.kind == "place" and
                 any(c.uid == a.ids[0] and c.row == "StreetShop" for c in v.hand)]
        if desks:
            def points(a):
                hand, board = play_card(v.hand, v.board, a)
                return settlement(replace(v, hand=hand, board=board))[0]
            return max(desks, key=points)
        if not v.swaps_used and v.plays > 1 and (v.blind != 2 or v.boss != "DisposalFee"):
            first = baseline(v, actions)
            if first.kind == "swap":
                return first
        if candidate.kind != "settle":
            return candidate
    return baseline(v, actions)


def policy_for(name, seed):
    if name == "direct":
        return baseline
    if name == "income":
        return income_policy
    if name != "varied":
        raise ValueError(f"Unknown policy: {name}")
    rng = Random(f"black-feather/public-policy:{seed}")

    def varied(v, actions):
        if v.phase == "route":
            return rng.choice(actions)
        if v.phase in ("theme", "pack"):
            cards = [a for a in actions if a.kind != "finish_pack"]
            return rng.choice(cards or actions)
        if v.phase == "shop":
            kinds = [k for k in ("buy", "buy_pack", "land", "reroll", "leave") if any(a.kind == k for a in actions)]
            kind = rng.choice(kinds)
            return rng.choice([a for a in actions if a.kind == kind])
        if rng.random() < .22:
            swaps = [a for a in actions if a.kind in ("swap", "demolish", "move_joker")]
            if swaps:
                return rng.choice(swaps)
        return income_policy(v, actions)
    return varied


def run(seed, policy=None, *, trace=False, interest_model="entry-rounded", interest_cap=5, pool="expanded",
        character="黑羽", discount_coupon=None):
    if policy is None:
        policy = income_policy if pool == "expanded" else baseline
    env = Chapter(seed, interest_model=interest_model, interest_cap=interest_cap, pool=pool,
                  character=character, discount_coupon=discount_coupon)
    while env.phase not in ("won", "failed"):
        v = env.observe()
        env.step(policy(v, env.legal_actions()))
    report = dict(seed=seed, status=env.phase, blinds=env.results, boss=env.boss, tags=env.tags,
                  wallet=env.wallet, deck=[asdict(c) for c in env.roster],
                  jokers=[asdict(c) for c in env.jokers], actions=len(env.history),
                  interest_model=interest_model, interest_cap=interest_cap, pool=pool,
                  character=character, discount_coupon=discount_coupon, rules_version=env.rules_version)
    if trace:
        report["history"] = env.history
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--trace", action="store_true", help="include every committed action")
    parser.add_argument("--interest-model", choices=INTEREST_MODELS, default="entry-rounded")
    parser.add_argument("--interest-cap", type=int, default=5, help="ordinary base cap, confirmed as 5 for N1")
    parser.add_argument("--pool", choices=POOLS, default="expanded")
    parser.add_argument("--character", choices=CHARACTERS, default="黑羽")
    parser.add_argument("--discount-coupon", choices=DISCOUNT_COUPONS, help="coupon already owned")
    parser.add_argument("--policy", choices=("income", "direct", "varied"))
    args = parser.parse_args()
    policy = policy_for(args.policy, args.seed) if args.policy else None
    print(json.dumps(run(args.seed, policy=policy, trace=args.trace, interest_model=args.interest_model,
                         interest_cap=args.interest_cap, pool=args.pool, character=args.character,
                         discount_coupon=args.discount_coupon), ensure_ascii=False, indent=2))
