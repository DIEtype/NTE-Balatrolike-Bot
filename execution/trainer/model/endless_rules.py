"""Query NTEData 608116 and sample explicit offline shop/skip scenarios."""
import argparse
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
from random import Random


DATA = Path(__file__).with_name("data") / "ntedata-608116"
TABLES = {
    "building": "BuildingCards", "joker": "JokerCards", "character": "NPCConfigs",
    "tag": "SkipTags", "coupon": "Coupons", "pack": "CardPacks", "effect": "EffectSets",
    "empower": "EmpowerCards", "phantom": "PhantomCards", "boss": "BossConfig",
}


@lru_cache(maxsize=None)
def asset(filename):
    return json.loads((DATA / (filename + ".json")).read_bytes())[0]


def rows(table):
    return asset("DT_" + table)["Rows"]


@dataclass(frozen=True)
class TransitRouteGrowth:
    """NewTransitRoute bonus carried by one card instance. Values are in multiplier units."""
    permanent: float = 0.0
    pending: float = 0.0

    def after_settlement(self, affected_scoring_ids):
        effect, = rows("JokerCards")["NewTransitRoute"]["Common"]["Effects"]
        gain = effect["Value"] * len(set(affected_scoring_ids))
        return TransitRouteGrowth(self.permanent, self.pending + gain)

    def on_shop_entry(self):
        return TransitRouteGrowth(self.permanent + self.pending, 0.0)


def flow(level):
    for row in rows("GameFlowConfigs").values():
        if (row["FlowType"].endswith("::Endless")
                and row["DisplayName"].get("CultureInvariantString") == str(level)):
            return row
    raise ValueError(f"Unknown endless difficulty: {level}")


def targets(level, act=None, score=None):
    """Compare a supplied per-blind total against the configured base targets."""
    result = []
    for row in flow(level)["Blinds"]:
        if act is not None and row["Act"] != act:
            continue
        target = row["TargetScore"]
        item = dict(act=row["Act"], kind=row["BlindType"].split("::")[-1], base_target=target,
                    clear_reward=row["RewardChips"], can_skip=row["bCanSkip"])
        if score is not None:
            item.update(score=score, meets_base_target=score >= target, margin=score - target)
        result.append(item)
    if not result:
        raise ValueError(f"No configured targets for act {act}")
    return result


def score_threshold(level, act, kind, boss_id=None):
    """Base or projected late-act target with an optional announced Boss for the Boss blind."""
    config = flow(level)
    last_act = max(row["Act"] for row in config["Blinds"])
    if act < 1 or kind not in ("Small", "Big", "Boss"):
        raise ValueError("Expected a positive act and one of Small, Big, Boss")
    if boss_id is not None and (kind != "Boss" or boss_id not in boss_pool(level, act)["candidate_weights"]):
        raise ValueError("Expected an eligible Boss for this difficulty and act on a Boss blind")
    row, = [r for r in config["Blinds"] if r["Act"] == min(act, last_act)
            and r["BlindType"].split("::")[-1] == kind]
    base = row["TargetScore"]
    extra = max(0, act - last_act)
    if extra and config["EndlessTargetGrowRate"] != 2:
        raise ValueError("Expected the 608116 doubling schedule")
    factor = 1
    if boss_id is not None:
        boss = rows("BossConfig")[boss_id]
        if boss["Type"].endswith("::Wall"):
            factor = boss["TargetScoreFactor"]
    # Beyond this range the retail saturation/overflow behavior needs a receipt.
    if base.bit_length() + extra > 31 or (base << extra) * factor > 2**31 - 1:
        return dict(act=act, kind=kind, boss=boss_id, target=None, basis="int32_boundary_unverified")
    return dict(act=act, kind=kind, boss=boss_id, base_target=base << extra,
                target=int((base << extra) * factor), basis="late_act_projection" if extra else "table")


def route(level, outcomes, boss_targets=None):
    """Walk the configured blinds with independent per-blind scores or explicit skips."""
    blinds = targets(level)
    if len(outcomes) > len(blinds):
        raise ValueError(f"Only {len(blinds)} blinds have configured base targets")
    boss_targets = boss_targets or {}
    if any(act not in range(1, 9) or score <= 0 for act, score in boss_targets.items()):
        raise ValueError("Boss overrides require an act from 1 to 8 and a positive target")
    steps = []
    for blind, outcome in zip(blinds, outcomes):
        target = blind["base_target"]
        if blind["kind"] == "Boss":
            target = boss_targets.get(blind["act"], target)
        step = dict(blind, target=target)
        steps.append(step)
        if outcome == "skip":
            if not blind["can_skip"]:
                raise ValueError(f"Cannot skip act {blind['act']} {blind['kind']}")
            step["result"] = "skipped"
        else:
            score = int(outcome)
            if score < 0:
                raise ValueError("Per-blind scores must be nonnegative")
            step.update(score=score, margin=score - target, result="cleared" if score >= target else "failed")
            if score < target:
                return dict(status="failed", steps=steps)
    if len(steps) == len(blinds):
        return dict(status="configured_blinds_completed", steps=steps)
    upcoming = blinds[len(steps)]
    next_target = upcoming["base_target"]
    if upcoming["kind"] == "Boss":
        next_target = boss_targets.get(upcoming["act"], next_target)
    return dict(status="in_progress", steps=steps, next_blind=dict(upcoming, target=next_target))


def row_name(key, row):
    return row.get("Common", row).get("DisplayName", {}).get("SourceString", key)


def lookup(kind, query=None):
    table = rows(TABLES[kind])
    if kind == "character":
        table = {k: v for k, v in table.items() if k.startswith("Character_")}
    if query is None:
        return {k: row_name(k, v) for k, v in table.items()}
    matches = {k: v for k, v in table.items() if query in (k, row_name(k, v))}
    if not matches:
        raise ValueError(f"No {kind} matching {query!r}")
    return matches


def weighted(rng, weights):
    return rng.choices(list(weights), weights=list(weights.values()), k=1)[0]


def boss_pool(level, act, seen_effects=()):
    """Candidate model for open endless Boss slots. History contains debuff types."""
    if act < 1:
        raise ValueError("Act must be positive")
    catalog = rows("BossConfig")
    seen = set(seen_effects)
    known = {row["Type"].split("::")[-1] for row in catalog.values()}
    if seen - known:
        raise ValueError(f"Unknown Boss effect types: {sorted(seen - known)}")
    allowed = set(flow(level)["AllowedBossIDs"])
    eligible = {key: row for key, row in catalog.items() if key in allowed and row["bEnabled"]
                and row["MinAnte"] <= act and row["Weight"] > 0}
    remaining = {key: row for key, row in eligible.items() if row["Type"].split("::")[-1] not in seen}
    return dict(cycle_restarted=bool(eligible and not remaining),
                candidate_weights={k: v["Weight"] for k, v in (remaining or eligible).items()})


def shop_attachment_rules(coupon=None):
    properties = asset("DA_BalatroLike")["Properties"]
    # CouponBonus describes the 10% baseline. Both upgrades specify their new numeric chance.
    if coupon not in (None, "CouponBonus", "CouponBonusPlus"):
        raise ValueError(f"Unknown shop attachment coupon: {coupon}")
    chance = 0.10 if coupon is None else rows("Coupons")[coupon]["ShopAttachChance"]
    if not 0 <= chance <= 1:
        raise ValueError(f"No shop attachment probability on coupon {coupon}")
    weights = {category: {entry["Key"].split("::")[-1]: entry["Value"] for entry in
                          properties["Shop" + category + "AttachWeights"] if entry["Value"] > 0}
               for category in ("Building", "Joker")}
    return dict(chance=chance, coupon=coupon, weights=weights)


DISCOUNT_COUPONS = ("CouponDiscount", "CouponDiscountPlus")


def discounted_price(amount, coupon=None, *, plot=False):
    if coupon is None:
        return amount
    if coupon not in DISCOUNT_COUPONS:
        raise ValueError(f"Unknown shop discount coupon: {coupon}")
    rule = rows("Coupons")[coupon]
    percent = round(rule["ShopDiscount"] * 100) if not plot or rule["bDiscountPlots"] else 0
    return (amount * (100 - percent) + 50) // 100


def direct_price(category, row_id, effects=(), coupon=None):
    if category not in ("building", "joker", "empower"):
        raise ValueError(f"Not a direct card category: {category}")
    row = lookup(category, row_id)
    card, = row.values()
    base = card["Common"]["ShopPrice"]
    effects = tuple(effects)
    deltas = {}
    if category != "empower":
        entries = asset("DA_BalatroLike")["Properties"][category.title() + "AttachEffectPriceDeltas"]
        deltas = {e["Key"].split("::")[-1]: e["Value"] for e in entries}
    if any(e not in deltas for e in effects):
        raise ValueError(f"Unknown price adjustment for {category}: {effects}")
    return discounted_price(base + sum(deltas[e] for e in effects), coupon)


def direct_candidates(category, all_unlocked, allowed_rows):
    groups = {}
    for key, row in rows(TABLES[category.lower()]).items():
        card = row["Common"]
        if allowed_rows is not None and key not in allowed_rows:
            continue
        if card["bRequiresUnlockForRandomPool"] and not all_unlocked:
            continue
        rarity = card["Rarity"].split("::")[-1]
        groups.setdefault(rarity, []).append((key, card))
    return groups


def fixed_slot_categories(rule, base_count):
    fixed = {}
    for entry in rule["FixedCardSlotCategories"]:
        index = int(entry["Key"])
        fixed[index if index >= 0 else base_count + index] = entry["Value"].split("::")[-1]
    return fixed


def sample_direct_cards(rng, rule, rarities, all_unlocked, *, allowed_rows=None):
    """Bare shop, independent slots. Renormalize rarity over available rows."""
    categories = {x["Key"].split("::")[-1]: x["Value"] for x in rule["RandomCardCategoryWeights"]}
    count = rng.randint(rule["CardMinCount"], rule["CardMaxCount"])
    fixed = fixed_slot_categories(rule, count)
    offers = []
    for i in range(count):
        category = fixed[i] if i in fixed else weighted(rng, categories)
        groups = direct_candidates(category, all_unlocked, allowed_rows)
        rarity = weighted(rng, {r: rarities["Weight" + r] for r in groups})
        key, card = rng.choice(groups[rarity])
        offers.append(dict(slot=i, category=category, rarity=rarity, row=key,
                           name=card["DisplayName"]["SourceString"], base_price=card["ShopPrice"]))
    return offers


FREE_REROLLS = {"standard": 0, "mint": 1, "comparison-shopper": 1, "mint+comparison-shopper": 2}


def reroll_quote(profile, number, regular_price=None):
    """Quote the Nth refresh in one shop. An explicit observed paid price takes precedence."""
    if type(number) is not int or number < 1:
        raise ValueError("Refresh numbers start at 1 in each new shop")
    if regular_price is not None and (type(regular_price) is not int or regular_price < 0):
        raise ValueError("The regular price must be a nonnegative integer")
    if profile == "black-card":
        start = rows("Coupons")["CouponRerollPlus"]["RerollStartCostOverride"]
        return dict(number=number, profile=profile, price=start + number - 1, basis="coupon_schedule")
    if profile not in FREE_REROLLS:
        raise ValueError(f"Unknown refresh profile: {profile}")
    paid_number = number - FREE_REROLLS[profile]
    if paid_number <= 0:
        return dict(number=number, profile=profile, price=0, basis="free_reroll")
    price = regular_price if regular_price is not None else 5 + 2 * (paid_number - 1)
    return dict(number=number, profile=profile, price=price, basis="regular_price", paid_number=paid_number)


def shop(level, seed=None, all_unlocked=False, *, reroll_profile=None, reroll_number=None, regular_price=None,
         attach_coupon=None):
    config = flow(level)
    rule, = config["ShopStageRules"]  # Every supported difficulty has one all-act shelf rule.
    global_shop = asset("DA_BalatroLike")["Properties"]["GameConfig"]
    rarities = rule["CardWeights"] if rule["bOverrideCardWeights"] else config["RarityWeights"]
    attachments = shop_attachment_rules(attach_coupon)
    result = dict(rule=rule, direct_rarity_weights=rarities, direct_attachments=attachments,
                  coupon_slots=global_shop["ShopCouponCount"] if rule["CouponCount"] < 0 else rule["CouponCount"],
                  pack_slots=global_shop["ShopPackCount"] if rule["PackCount"] < 0 else rule["PackCount"],
                  negative_chance=config["BuildingNegativeAttachChance"],
                  negative_pool=config["BuildingNegativeAttachEffects"])
    result["direct_candidate_counts"] = {
        group: {rarity: len(items) for rarity, items in direct_candidates(group, all_unlocked, None).items()}
        for group in ("Building", "Joker", "Empower")}
    if rule["RuleId"] == "EndlessN2_BaseShelf":
        # Full retail arrays with both procurement coupons preserve the base rule's final Joker.
        base = rule["CardMinCount"]
        normal = rows("Coupons")["CouponSlot"]["ExtraShopCardSlots"]
        epic = rows("Coupons")["CouponSlotPlus"]["ExtraEpicCardSlots"]
        result["layout_with_procurement_coupons"] = dict(
            owned_coupons=["CouponSlot", "CouponSlotPlus"], direct_count=base + normal + epic,
            fixed_base_positions=[dict(array_position=i+1, category=category)
                                  for i, category in fixed_slot_categories(rule, base).items()],
            epic_positions=[dict(array_position=i+1, categories=["Building", "Joker"], rarity="Epic")
                            for i in range(base + normal, base + normal + epic)])
    if seed is not None:
        result.update(seed=seed, all_unlocked=all_unlocked,
                      sample_direct_cards=sample_direct_cards(Random(seed), rule, rarities, all_unlocked))
        # A separate offline stream preserves the CardID sample when comparing coupons.
        edition_rng = Random(f"direct-attachments:{seed}")
        for card in result["sample_direct_cards"]:
            pool = attachments["weights"].get(card["category"])
            card["sampled_shop_attachment"] = (
                weighted(edition_rng, pool) if pool and edition_rng.random() < attachments["chance"] else None)
            effect = card["sampled_shop_attachment"]
            card["sampled_price_before_discount"] = direct_price(card["category"].lower(), card["row"],
                                                                 [effect] if effect else ())
    if reroll_profile is not None or reroll_number is not None or regular_price is not None:
        number = 1 if reroll_number is None else reroll_number
        result["reroll_quote"] = reroll_quote(reroll_profile or "standard", number, regular_price)
    return result


def skip(level, act, kind, tag=None, seed=None):
    if tag is not None and seed is not None:
        raise ValueError("Choose an observed tag or a sample seed")
    blinds = {b["kind"]: b for b in targets(level, act)}
    if kind not in blinds:
        raise ValueError(f"Unknown blind kind: {kind}")
    blind = blinds[kind]
    result = dict(blind=blind, mode=flow(level)["SkipRewardMode"], eligible={})
    if not blind["can_skip"]:
        if tag is not None:
            raise ValueError("This blind cannot be skipped")
        return result
    tags = rows("SkipTags")
    weights = {k: r["Weight"] for k, r in tags.items()
               if r["bEnabled"] and r["Weight"] > 0 and r["MinAct"] <= act}
    result["eligible"] = weights
    if seed is not None:
        tag = weighted(Random(seed), weights)
        result["seed"] = seed
    if tag is not None:
        if tag not in weights:
            raise ValueError(f"Tag {tag!r} is unavailable in act {act}")
        r = tags[tag]
        result["selected"] = dict(id=tag, source="weighted_sample" if seed is not None else "supplied",
                                  name=row_name(tag, r), description=r["Description"]["SourceString"],
                                  double_mode=r["DoubleMode"], effects=r["Effects"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    difficulty = commands.add_parser("targets")
    threshold = commands.add_parser("threshold", help="project one blind's target using the 608116 growth rate")
    progress = commands.add_parser("route")
    shelf = commands.add_parser("shop")
    tags = commands.add_parser("skip")
    bosses = commands.add_parser("boss", help="list open-slot Boss candidates after the supplied effect history")
    for cmd in (difficulty, threshold, progress, shelf, tags, bosses):
        cmd.add_argument("level", type=int, choices=range(1, 11))
    bosses.add_argument("act", type=int)
    threshold.add_argument("act", type=int)
    threshold.add_argument("kind", choices=("Small", "Big", "Boss"))
    threshold.add_argument("--boss-id", help="announced Boss for a Boss blind")
    bosses.add_argument("--seen-effect", action="append", default=[], help="already used debuff type in this cycle")
    difficulty.add_argument("--act", type=int, choices=range(1, 9))
    difficulty.add_argument("--score", type=int, help="total earned in one blind")
    progress.add_argument("outcomes", nargs="+", help="one total score or 'skip' per blind")
    progress.add_argument("--boss-target", nargs=2, type=int, action="append", metavar=("ACT", "TARGET"),
                          help="use an observed or scenario Boss target")
    shelf.add_argument("--seed", type=int, help="sample one replacement direct shelf")
    shelf.add_argument("--all-unlocked", action="store_true")
    shelf.add_argument("--attach-coupon", choices=("CouponBonus", "CouponBonusPlus"))
    shelf.add_argument("--reroll-profile", choices=[*FREE_REROLLS, "black-card"])
    shelf.add_argument("--reroll-number", type=int, help="refresh number within this shop (default 1)")
    shelf.add_argument("--regular-price", type=int, help="ordinary quote for this paid refresh")
    price = commands.add_parser("price", help="quote a direct-sale card with its observed editions")
    price.add_argument("category", choices=("joker", "building", "empower"))
    price.add_argument("row")
    price.add_argument("--edition", action="append", default=[])
    price.add_argument("--coupon", choices=DISCOUNT_COUPONS)
    tags.add_argument("act", type=int, choices=range(1, 9))
    tags.add_argument("kind", choices=("Small", "Big", "Boss"))
    choice = tags.add_mutually_exclusive_group()
    choice.add_argument("--tag", help="use the offered tag ID")
    choice.add_argument("--seed", type=int, help="sample one candidate tag")
    entry = commands.add_parser("lookup")
    entry.add_argument("kind", choices=TABLES)
    entry.add_argument("query", nargs="?", help="row ID or exact Chinese display name")
    args = parser.parse_args()
    try:
        if args.command == "targets":
            result = targets(args.level, args.act, args.score)
        elif args.command == "threshold":
            result = score_threshold(args.level, args.act, args.kind, args.boss_id)
        elif args.command == "route":
            result = route(args.level, args.outcomes, dict(args.boss_target or []))
        elif args.command == "shop":
            result = shop(args.level, args.seed, args.all_unlocked, reroll_profile=args.reroll_profile,
                          reroll_number=args.reroll_number, regular_price=args.regular_price,
                          attach_coupon=args.attach_coupon)
        elif args.command == "boss":
            result = boss_pool(args.level, args.act, args.seen_effect)
        elif args.command == "price":
            result = dict(price=direct_price(args.category, args.row, args.edition, args.coupon))
        elif args.command == "skip":
            result = skip(args.level, args.act, args.kind, args.tag, args.seed)
        else:
            result = lookup(args.kind, args.query)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
