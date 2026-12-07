"""Single-step EndlessN10 baseline for Character_02. Inputs and outputs are values."""
from __future__ import annotations

from math import isfinite

import n10_market as market
from n10_preview import INT32_MAX, SAFE_SINGLE_SCORE, active_business_tax, settlement_overflow_risk
from scene_view import EFFECT_IDS, pack_effect_text
from strategy_contract import BOARD_REARRANGEMENTS, action_request


POLICY_VERSION = "black_feather_n10_v3"
FIRST_SHOP_POLICY_VERSION = "black_feather_n10_first_shop_v1"
DEFAULTS = {"skip_margin": 5, "cash_reserve": 5, "first_discard": True,
            "harvest_after_target": False, "play_opening_small_blind": False,
            "trial_opening_holographic": False, "lookahead_tactics": False, "defer_manual_rack": False}
TRAFFIC = {"FlowMid", "FlowLarge", "FlowRandom"}
ARCADE_PARTNERS = {"Gacha": 15, "ThemePark": 20}
SHOP_DELAYED_TAGS = frozenset(("tag_uncommon", "tag_rare", "tag_negative", "tag_polychrome",
                              "tag_holographic", "tag_foil", "tag_spectralpack"))
# Ordinal purchase preferences for an initial policy, not predicted settlement points.
JOKER_PRIORITY = {
    "RefinedLifestyle": 10, "Blueprint": 9, "Brainstorm": 9, "GreenJoker": 8,
    "ToolkitJoker": 8, "WorkingCapital": 8, "MicroDistrict": 7, "SpareRoom": 7,
    "EmptyLand": 7, "PlayJoker": 7, "FinancialAdvisor": 6, "OneMoreRound": 6,
}
# Unmodified pack cards. DT_JokerCards calls the game ID Icecream "IceCream".
PACK_CHIP_CARDS = {
    "pickyselection": ("精挑细选", 250, "每次结算增加250底分，手牌上限减少1"),
    "icecream": ("冰淇淋", 120, "首次结算增加120底分，每次结算后减少10，最低为0"),
}
NEIGHBORS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def _id(card):
    value = card.get("id")
    return (isinstance(value, str) and len(value) == 32
            and all(c in "0123456789abcdefABCDEF" for c in value) and int(value, 16) != 0)


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _has(card, *names):
    return any(name in (card.get("effects") or []) for name in names)


def _result(status, reason, action=None, suggestion=None):
    return dict(status=status, reason=reason, action=action, suggestion=suggestion)


def _choose(view, op, reason, *args):
    if op not in view.get("capabilities", ()):
        return _result("manual", reason, suggestion={"op": op, "arguments": list(args)})
    return _result("action", reason, action_request(view, op, *args))


def _setup(view):
    identity, declared = view.get("identity") or {}, view.get("declared_setup") or {}
    role = identity.get("assistant_id")
    flow, difficulty = identity.get("flow_id"), identity.get("difficulty")
    raw_enum = identity.get("difficulty_enum")
    symbol = raw_enum.rsplit("::", 1)[-1] if isinstance(raw_enum, str) else None
    if role and role not in ("Character_02", "黑羽"):
        return None, "当前观测到的角色不是黑羽。"
    if flow and flow != "EndlessN10":
        return None, f"当前流程为{flow}，本策略适用于EndlessN10。"
    if difficulty is not None and difficulty != 10:
        return None, f"当前显示难度为{difficulty}，本策略适用于难度10。"
    if symbol in {"Normal", "Hard", "Hell", "Hell1", "Hell2", "Hell3", "Hell4", "Hell5", "Hell6"}:
        return None, f"当前难度枚举为{symbol}，与EndlessN10配置的Hell7不符。"
    if declared.get("character") not in (None, "Character_02", "黑羽") or declared.get("difficulty") not in (None, 10):
        return None, "运行设置与黑羽难度10基线不一致。"
    if not role and declared.get("character") not in ("Character_02", "黑羽"):
        return None, "快照缺少角色，请在训练页确认黑羽。"
    if not flow and difficulty is None and symbol != "Hell7" and declared.get("difficulty") != 10:
        return None, "快照缺少流程和显示难度，请在训练页确认难度10。"
    return {"character": "observed" if role else "declared",
            "difficulty": "observed" if flow or difficulty is not None or symbol == "Hell7" else "declared"}, None


def _skip_card_opportunity(view, tag_id, reserve):
    """Baseline willingness to forgo coins for the next shop, not guaranteed coin income."""
    # 608116 DT_SkipTags specifies the targets, material and price. These
    # weights are policy estimates for a random eligible offer before reveal.
    offers = {
        "tag_uncommon": (13, "下一家商店额外上架一张免费稀有策略牌"),
        "tag_rare": (18, "下一家商店额外上架一张半价史诗策略牌"),
        "tag_negative": (16, "下一家商店初始货架随机一张策略牌免费获得负像，不占策略槽"),
        "tag_polychrome": (15, "下一家商店初始货架随机一张策略牌免费获得多彩，结算倍率×1.5"),
        "tag_holographic": (9, "下一家商店初始货架随机一张建筑或策略牌免费获得全息"),
        "tag_foil": (8, "下一家商店初始货架随机一张建筑或策略牌免费获得闪箔"),
        "tag_spectralpack": (4, "下一家商店开启基础灵感卡包：两个幻象选一个，具体幻象未知"),
    }
    if tag_id not in offers:
        return None, ""
    value, note = offers[tag_id]
    if tag_id == "tag_spectralpack":
        return value, note
    board = view["board"]
    rack, limit = board.get("jokers"), board.get("joker_limit")
    if not isinstance(rack, list) or type(limit) is not int:
        return 0, note + "；当前槽位未知"
    if tag_id == "tag_negative":
        if not market.room_for(board):
            value += 3
    elif not market.room_for(board):
        if tag_id in ("tag_foil", "tag_holographic"):
            value //= 2  # the bonus can still land on a building
        else:
            future = market.future_replacement(view)
            if future is None:
                return 0, note + "；满栏，现有阵容未发现有充分依据的低贡献牌"
            card, discount = future
            value -= discount
            note += (f"；满栏，{card.get('name') or card['card']}可列为到店比较对象，"
                     f"兑换估值折减{discount}金币当量；实际出售须届时有报价和更优新牌")
    elif not rack:
        value += 2
    if tag_id == "tag_rare":
        # Epic strategies list at 6–10 in DT_JokerCards (before modifiers).
        money = board.get("money")
        if not _number(money) or money < 5:
            return 0, note + "；按原价6至10的半价预算，当前钱包不足以覆盖最高基础报价"
        value -= 5
        if money < 5 + reserve:
            value -= 2
    return value, note + "；到店按实物、实价决定是否拿取"


def _route_forecast(view):
    level = view["level"]
    samples = [score for score in view["information"].get("comparable_blind_scores", ())
               if type(score) is int and score > 0]
    last = level.get("last_result") or {}
    source = "matching_loadout" if samples else None
    if not samples and last.get("passed") is True and type(last.get("after")) is int and last["after"] > 0:
        samples = [last["after"]]
        source = "previous_blind"
    targets = level.get("act_targets") or {}
    next_target = targets.get("Big" if level["blind_type"] == 0 else "Boss")
    return dict(samples=samples, source=source, reference=max(samples, default=None),
                next_target=next_target, boss_target=targets.get("Boss"))


def _negative_boss_projection(view):
    level, board = view["level"], view["board"]
    boss = (level.get("boss") or {}).get("id")
    last = level.get("last_result") or {}
    scoring = level.get("last_scoring_board") or {}
    deck = board.get("permanent_deck") or []
    buildings = [c for c in deck if c.get("kind") == "建筑"]
    rack = {c.get("card") for c in board.get("jokers") or []}
    sources = set(scoring.get("joker_sources") or [])
    if (boss not in {"RelocationBan", "SectorDebt", "BusinessTax"}
            or last.get("passed") is not True or board.get("settlements") != 2 or board.get("plays") != 1
            or not 6 <= len(buildings) <= 8 or not sources
            or not {"PickySelection", "LessIsMore"}.issubset(rack) or "LessIsMore" in sources
            or sources - rack - {"SpareRoom"}):
        return None
    chips, mult, before = scoring.get("chips"), scoring.get("mult"), last.get("before")
    if not all(_number(value) and value > 0 for value in (chips, mult, before)):
        return None
    # Deduct the old card's maximum from both recorded hands. Credit only
    # three quarters of a further settlement and discount the rebuilt board.
    removed = 100 if "SpareRoom" in sources and "SpareRoom" not in rack else 0
    first_hand = max(0, before - removed * mult)
    repeat = max(0, chips - removed) * (mult + 2)
    return int(.85 * (.75 if boss == "BusinessTax" else 1) * (first_hand + 1.75 * repeat))


def _route(view, config):
    level, board = view["level"], view["board"]
    blind = level.get("blind_type")
    if blind not in (0, 1, 2):
        return _result("wait", "当前关型未知，需区分小关、大关与底关。")
    if blind == 2:
        return _choose(view, "start", "底关必须进入。")
    if blind == 0 and level.get("act") == 1 and level.get("floor") == 1:
        tag = (level.get("small_skip_tag") or {}).get("id")
        if (config["trial_opening_holographic"] and config["lookahead_tactics"]
                and tag == "tag_holographic" and (level.get("act_targets") or {}).get("Big") == 120
                and view["legal"].get("CanSkipCurrentBlind") is True):
            from n10_opening import plain_starter
            if plain_starter(view):
                return _choose(view, "skip", "实局试验：首关全息幻影，跳小关直接打120分。"
                               "按进入大关后重新发出的手牌寻双轮布局，通关后核对免费全息落在哪张牌。")
        if config["play_opening_small_blind"]:
            return _choose(view, "start", "先打第一章小关，争取黑羽首换、通关金币和首家商店。")
    if (config["lookahead_tactics"] and blind == 1 and level.get("act") == 1
            and level.get("floor") == 2 and level.get("cleared") == 0
            and (level.get("last_result") or {}).get("passed") is not True):
        return _choose(view, "start", "尚无小关通关记录，先打大关，争取底关前的首家商店。")
    tag = level.get("small_skip_tag" if blind == 0 else "big_skip_tag") or {}
    name = tag.get("name") or tag.get("id") or "未识别标签"
    reward, money = level.get("reward_chips"), board.get("money")
    cost = f"跳关放弃基础通关奖励{reward if _number(reward) else '未知'}金币、该关利息、首换和一次进商店机会。"
    if view["legal"].get("CanSkipCurrentBlind") is not True:
        return _choose(view, "start", f"本关未确认可以跳过。当前标签为{name}。{cost}")
    tag_id = tag.get("id")
    last = level.get("last_result") or {}
    score, target = last.get("after"), level.get("target")
    forecast = _route_forecast(view) if config["lookahead_tactics"] else None
    extended = False
    if forecast:
        reference, next_target = forecast["reference"], forecast["next_target"]
        if tag_id == "tag_negative" and blind == 1 and _number(next_target):
            projection = _negative_boss_projection(view)
            if projection is not None:
                forecast["projected_with_unused_settlement"] = projection
                extended = projection >= next_target
        if _number(reference) and _number(next_target) and reference < next_target:
            if not extended:
                investment = "年终奖的25金币要等过底关，在此处计0金币当量。" if tag_id == "tag_investment" else ""
                return dict(_choose(view, "start", f"近期实得参考上沿{reference}分，跳过后要直接打{next_target}分。"
                                   f"先打本关，保留一次进店补强机会。{investment}"), route_forecast=forecast)
    if (config["lookahead_tactics"] and not extended and tag_id in SHOP_DELAYED_TAGS
            and level.get("skip_chips") == 0 and last.get("passed") is True
            and _number(score) and _number(target) and 0 < score < target):
        return _choose(view, "start", f"上一关实得{score}分，低于本关门槛{target}。"
                       f"{name}要在过下一关后才能兑现，先打当前关争取进店。")
    gain = None
    notes = []
    if tag_id == "tag_economy" and _number(money):
        gain = max(0, min(money, 30))
        notes.append(f"杠杆玩家按现有钱包可得{gain}金币")
    elif tag_id == "tag_investment":
        if forecast is None:
            gain = 25
            notes.append("通过下一底关时领取25金币")
        else:
            boss_target = forecast["boss_target"]
            enough = (all(_number(v) for v in (reference, next_target, boss_target))
                      and reference >= 1.15 * max(next_target, boss_target))
            gain = 12 if enough else 0
            notes.append(f"底关通关后才兑付25金币，底关门槛{boss_target if boss_target else '未知'}；"
                         f"参考近期实得上沿{reference if reference else '未知'}分，延后收益计{gain}金币当量")
    elif tag_id in ("tag_handy", "tag_garbage", "tag_speed"):
        fields = {"tag_handy": ("hands_played", "本局累计结算数", 1),
                  "tag_garbage": ("unused_discards", "已结束关卡累计剩余换牌数", 1),
                  "tag_speed": ("skipped_blinds", "此前累计跳关数", 5)}
        field, label, unit = fields[tag_id]
        count = (level.get("skip_history") or {}).get(field)
        if type(count) is int and count >= 0:
            gain = count * unit
            notes.append(f"{label}{count}，按每次{unit}金币可得{gain}金币")
            if tag_id == "tag_speed":
                notes.append("按下限计算，尚未计入本次跳关")
        else:
            notes.append(f"{label}未知")
    elif tag_id in ("tag_extra_hand", "tag_hand_size"):
        effect = "下一关结算次数增加1次" if tag_id == "tag_extra_hand" else "下一关手牌上限增加2张"
        notes.append(f"{effect}，这项得分收益尚未估值")
    skip_chips = level.get("skip_chips")
    direct_known = type(skip_chips) is int and skip_chips >= 0
    if direct_known:
        notes.append(f"直接跳关奖励{skip_chips}金币")
    else:
        notes.append("直接跳关奖励未知")
    known_value = sum(v for v in (gain, skip_chips if direct_known else None) if v is not None)
    # A flush wallet can already fund two top-price cards and two base rerolls.
    # Extra cash beyond this shopping budget should not cost a shop or first discard.
    if _number(money) and known_value > 0:
        spend_gap = max(0, config["cash_reserve"] + 30 - money)
        if spend_gap < known_value:
            notes.append(f"按下次购物预算，新增金币只计{spend_gap}金币当量")
            known_value = spend_gap
    card_value, offer = _skip_card_opportunity(view, tag_id, config["cash_reserve"])
    if card_value is not None:
        # After skipping a big blind the boss must be cleared before this shop.
        delay_cost = 2 if blind == 1 else 0
        notes += [offer, f"策略估值{card_value}金币当量"]
        if delay_cost:
            notes.append("跳大关须先过底关才能兑现，额外计2金币机会成本")
        if _number(reward) and known_value + card_value > reward + config["skip_margin"] + delay_cost:
            if extended:
                notes.append(f"计入上一关未用结算和新牌，折减后估底关{projection}/{next_target}分")
            decision = _choose(view, "skip", f"跳过本关领取{name}。{'，'.join(notes)}。{cost}")
            return dict(decision, route_forecast=forecast) if forecast else decision
    details = "，".join(notes)
    if _number(reward) and known_value > reward + config["skip_margin"]:
        decision = _choose(view, "skip", f"跳过本关领取{name}。{details}，估值超过跳关门槛。{cost}")
    else:
        decision = _choose(view, "start", f"进入本关。当前标签{name}：{details}。{cost}")
    return dict(decision, route_forecast=forecast) if forecast else decision


def _joker_rank(card):
    rank = float(JOKER_PRIORITY.get(card.get("card"), 2))
    for key, weight in (("PermanentXMultBonus", 4), ("PermanentMultBonus", 0.25), ("PermanentChipsBonus", 0.025)):
        bonus = card.get(key)
        if _number(bonus):
            rank += weight * bonus
    return rank


def _copy_target(order, slot):
    mode = order[slot].get("copy_mode")
    if mode in ("RightAdjacent", "Leftmost"):
        target = slot + 1 if mode == "RightAdjacent" else 0
        if target != slot and target < len(order):
            row = order[target]
            if row.get("can_copy") is True and row.get("copy_mode") not in ("RightAdjacent", "Leftmost"):
                return row
    return None


def _copy_targets(order):
    return (target for slot in range(len(order)) if (target := _copy_target(order, slot)) is not None)


def _multiplier_order(order):
    additions = 0
    inversions = 0
    for slot in reversed(range(len(order))):
        card = order[slot]
        ability = _copy_target(order, slot) or card
        rules = {str(effect.get("Op", "")).split("::")[-1] for effect in ability.get("static_effects") or []
                 if str(effect.get("Trigger", "")).endswith("::OnSettlement") and (effect.get("Value") or 0) > 0}
        key = ability.get("card")
        adds = ("AddMult" in rules or key in {"StrengthInNumbers", "Swashbuckler"}
                or (_number(ability.get("base_mult")) and ability["base_mult"] > 0)
                or (_number(ability.get("PermanentMultBonus")) and ability["PermanentMultBonus"] > 0)
                or _has(card, 2, "Hologram"))
        multiplies = ("XMult" in rules or key in {"RefinedLifestyle", "HologramProjection", "SmallThingsAddUp"}
                      or (_number(ability.get("base_xmult")) and ability["base_xmult"] > 1)
                      or (_number(ability.get("PermanentXMultBonus")) and ability["PermanentXMultBonus"] > 0)
                      or _has(card, 13, "Polychrome"))
        inversions += additions if multiplies else 0
        additions += int(bool(adds))
    return -inversions


def _reorder(view, stage=None):
    if view["legal"].get("CanReorderJokers") is not True:
        return None
    rack = view["board"].get("jokers") or []
    if len(rack) < 2 or not all(_id(c) for c in rack):
        return None
    has_copy = any(c.get("copy_mode") in ("RightAdjacent", "Leftmost") for c in rack)
    if not has_copy and not _multiplier_order(rack):
        return None

    board = view["board"]
    settlements = (view.get("black_feather") or {}).get("settlements")
    cash = board.get("money")
    interest_guaranteed = any(c.get("id") == "CouponInterestPlus" for c in view.get("shop", {}).get("owned") or [])

    def copy_value(card):
        key = str(card.get("card", "")).casefold()
        if stage == "entry":
            return -1000 if key == "pickyselection" else 0
        if stage == "settle":
            if view["level"].get("last_scoring_board") or market.guaranteed_settlement_xmult(card) > 1:
                measured = market.copy_scoring_value(card, view)
                if measured is not None:
                    return 10 * measured
            if key == "pickyselection":
                return 25
            if key == "bigspender":
                return 40 if _number(settlements) and settlements >= 1 and card.get("bBlindInvestmentActive") is True else -20
            if key == "importantcustomer":
                return 0
        if stage == "finish":
            if key == "importantcustomer" and (interest_guaranteed or (_number(cash) and cash >= 5)):
                return 30
            return 0
        return _joker_rank(card)

    copy_values = {c["id"]: copy_value(c) for c in rack} if has_copy else {}

    def copied_value(order):
        return sum(copy_values[c["id"]] for c in _copy_targets(order)) if has_copy else 0

    def rank(order):
        return _multiplier_order(order), copied_value(order)

    before = rank(rack)
    best, move = before, None
    for source, moving in enumerate(rack):
        for target, anchor in enumerate(rack):
            if source == target:
                continue
            for after in (False, True):
                trial = list(rack)
                trial.pop(source)
                position = target - int(source < target) + int(after)
                trial.insert(position, moving)
                score = rank(trial)
                if score > best:
                    best, move = score, (moving, anchor, source, position, after)
    if move:
        moving, anchor, source, pos, after = move
        detail = {"entry": "先避开入场减手牌上限", "settle": "按本次结算选择复制目标",
                  "finish": "离关前优先复制利息收益"}.get(stage, "改善复制牌目标")
        if best[0] > before[0]:
            detail = "让下方加算先结算、上方乘算后结算"
        reason = f"把{moving['card']}移到{anchor['card']}{'后' if after else '前'}方，{detail}。"
        if "move_joker" in view.get("capabilities", ()):
            return _choose(view, "move_joker", reason, moving["id"], anchor["id"], int(after), *(c["id"] for c in rack))
        return _result("manual", reason, suggestion={"op": "move_joker",
                       "moving_instance_id": moving["id"], "target_instance_id": anchor["id"],
                       "insert_after": after, "from_slot": source, "to_slot": pos})
    return None


def _with_rack_advice(move, decision, config):
    if move is None:
        return decision
    if config["defer_manual_rack"] and move.get("status") == "manual":
        return {**decision, "reason": decision["reason"] + "调序建议已记录，继续当前对局。",
                "deferred_rack_advice": move["suggestion"]}
    return move


def _roster_score(card):
    kind = card.get("building_type")
    if kind == "Transport":
        return 18
    cap = card.get("base_capacity")
    return cap if _number(cap) else 0


def _next_draw(view):
    info = view.get("information") or {}
    if info.get("draw_order_visible") is not True:
        return None
    card = info.get("next_draw")
    return card.get("card") if isinstance(card, dict) else None


def _known_draws(view, count):
    info = view["information"]
    draws = info.get("draw_sequence")
    if info.get("draw_order_observed") is not True or not isinstance(draws, list):
        return []
    roster = {c["id"]: c for c in view["board"].get("permanent_deck") or [] if _id(c)}
    known = []
    for draw in draws[:count]:
        card = roster.get(draw.get("id"), {})
        known.append(card if card and card.get("card") == draw.get("card") else None)
    return known


def _combo_card(card):
    return card.get("card") == "Arcade" or card.get("card") in ARCADE_PARTNERS


def _paired(card, available):
    name = card.get("card")
    if name == "Arcade":
        return any(c.get("card") in ARCADE_PARTNERS for c in available)
    return name in ARCADE_PARTNERS and any(c.get("card") == "Arcade" for c in available)


def _hand_value(card, available):
    if card.get("card") in TRAFFIC:
        return 20
    value = _roster_score(card)
    if card.get("kind") == "建筑" and _paired(card, available):
        value += ARCADE_PARTNERS.get(card["card"], 15)
    return value


def _retain_steel(hand, buildings, *, first_settlement=False, plays=1):
    """Compare a held x1.5 to the estimated opportunity cost of playing the card."""
    available = hand + buildings
    costs = [(c, _hand_value(c, available)) for c in hand
             if c.get("kind") == "建筑" and _id(c) and _has(c, 7, "Steel")]
    reference = sum(_hand_value(c, available) for c in available if c.get("kind") == "建筑"
                    and c.get("building_type") != "Transport" and not c.get("BlockedSettlementsRemaining")
                    and not c.get("bGlassDestroyed"))
    held = set()
    for card, cost in sorted(costs, key=lambda entry: (entry[1], entry[0]["id"])):
        # Loan Center's 120 capacity by itself supplies no traffic. Build a
        # competing scoring line and measure it before giving up the held factor.
        if (card.get("card") == "LoanCenter" and first_settlement and plays > 1
                and any(other.get("building_type") in ("Dining", "Entertainment", "Consumption")
                        and _roster_score(other) > 0 and not _has(other, 7, "Steel")
                        and _income_ready(other) for other in available)):
            held.add(card["id"])
            reference -= cost
            continue
        # As in the native strategy, leave a margin for uncertain board scoring.
        if reference > 0 and 1.5 * (reference - cost) > 1.1 * reference:
            held.add(card["id"])
            if card.get("kind") == "建筑" and card.get("building_type") != "Transport":
                reference -= cost
    return held


def _discard(view, config):
    board, bf = view["board"], view.get("black_feather") or {}
    if view["legal"].get("CanDiscardHandCards") is not True:
        return None
    discards = board.get("discards")
    if not _number(discards) or discards <= 0:
        return None
    # Long-term attachment belongs to the discarded instance. Keep unobserved
    # attachments unknown, and avoid spending the last scoring line this round.
    hand = board.get("hand") or []
    builds = [c for c in hand if c.get("kind") == "建筑" and _id(c)]
    ready = [c for c in builds if c.get("effects") == []]
    if not ready:
        return None
    next_card = _next_draw(view)
    roster = board.get("permanent_deck") or bf.get("permanent_deck") or []
    next_build = next((c for c in [*builds, *roster] if c.get("card") == next_card and c.get("kind") == "建筑"), None)
    scoring_hand = [c for c in builds if c.get("building_type") not in ("Transport", "Special") and _roster_score(c) > 0]
    scored_board = any(c.get("building_type") not in (None, "Transport", "Special")
                       and _roster_score(c) > 0 for c in board.get("buildings") or [])
    candidates = [c for c in ready if scored_board or any(other["id"] != c["id"] for other in scoring_hand)
                  or (next_build and next_build.get("building_type") not in ("Transport", "Special") and _roster_score(next_build) > 0)]
    if not candidates:
        return None
    forecast = f"已导出的下一抽为{next_card}。" if next_card else "下一抽未知。"
    if config["lookahead_tactics"]:
        reachable = _known_draws(view, 6 if board.get("plays", 0) > 1 else 1)
        replacement = reachable[0] if reachable else None
        if replacement is None or not isinstance(replacement.get("effects"), list):
            return None
        if replacement.get("kind") == "建筑" and not _place(view, cards=[replacement]):
            return None
        available = hand + (board.get("buildings") or []) + [c for c in reachable if c is not None]
        spare = [c for c in candidates if not _paired(c, available)
                 and not _cafe_partner(c, available)
                 and not (c["card"] == "StreetShop" and _place(view, cards=[c]))]
        if not spare:
            return None
        card = min(spare, key=lambda c: (_hand_value(c, available), c.get("index", 0)))
        retained = [c for c in available if c.get("id") != card["id"]]
        margin = _hand_value(replacement, retained) - _hand_value(card, available)
        if config["first_discard"] and bf.get("first_discard_available") is True and margin >= 0:
            return _choose(view, "discard", f"首换{card['card']}，下一抽为{replacement['card']}。"
                           "按当前手牌估值，换入牌不弱于换出牌，并保留可联动的建筑。", card["id"])
        completes_combo = _paired(replacement, hand + (board.get("buildings") or []))
        if bf.get("first_discard_available") is False and margin >= 15 and (discards >= 2 or completes_combo):
            benefit = "抽入即可配合现有电玩店或扭蛋联动。" if completes_combo else "保留一次换牌。"
            return _choose(view, "discard", f"单换{card['card']}以抽入{replacement['card']}。"
                           f"换入牌的手牌估值至少高15。{benefit}", card["id"])
        return None
    card = min(candidates, key=lambda c: (_roster_score(c), c.get("index", 0)))
    if config["first_discard"] and bf.get("first_discard_available") is True:
        return _choose(view, "discard", f"首换只换无附效建筑{card['card']}，为该实例争取永久附效，并保留下一个得分来源。{forecast}", card["id"])
    if (bf.get("first_discard_available") is False and discards >= 2 and next_build
            and _roster_score(next_build) >= _roster_score(card) + 15):
        return _choose(view, "discard", f"已知下一抽{next_card}的容量估值较高，换掉{card['card']}并保留一次换牌。", card["id"])
    return None


def _swap_optional_flow(view, playable):
    board = view["board"]
    if (view["legal"].get("CanDiscardHandCards") is not True or not board.get("discards")
            or len(playable) != 1 or playable[0].get("card") not in TRAFFIC or playable[0].get("effects") != []
            or not _id(playable[0])):
        return None
    draws = _known_draws(view, 1)
    replacement = draws[0] if draws else None
    if (not replacement or replacement.get("kind") != "建筑" or replacement.get("building_type") in ("Transport", "Special")
            or not _number(replacement.get("base_capacity")) or not isinstance(replacement.get("effects"), list)):
        return None
    receivers = [c for c in board["buildings"] if c.get("building_type") != "Transport"]
    if not receivers or not all(_number(c.get("base_capacity")) and _number(c.get("OwnFlow"))
                                and c.get("effects") in ([], [2], [4], [2, 4])
                                and not (c.get("Building") or {}).get("PermanentCapacityBonus")
                                and not c.get("UpgradeLevel") and not c.get("BlindUpgradeLevel") for c in receivers):
        return None
    bike_rings = [_border(set(map(tuple, c["footprint"])), diagonals=True)
                  for c in board["buildings"] if c.get("card") == "BikeStation" and c.get("footprint")
                  and not c.get("BlockedSettlementsRemaining") and not c.get("bGlassDestroyed")]
    spare = 0
    for card in receivers:
        cells = set(map(tuple, card.get("footprint") or []))
        if not cells:
            return None
        bike_flow = 10 * sum(bool(cells & ring) for ring in bike_rings)
        spare += max(0, card["base_capacity"] - card["OwnFlow"] - bike_flow)
    if replacement["base_capacity"] < spare + 10 or not _place(view, cards=[replacement]):
        return None
    return _choose(view, "discard", f"当前建筑估计只有{spare}点剩余客流容量。"
                   f"换掉{playable[0]['card']}，抽入有合法落格的{replacement['card']}，保留钢铁牌参与结算。",
                   playable[0]["id"])


def _cells(x, y, w, h):
    return {(x + dx, y + dy) for dx in range(w) for dy in range(h)}


def _border(footprint, *, diagonals=False):
    offsets = NEIGHBORS + ((1, 1), (-1, 1), (1, -1), (-1, -1)) if diagonals else NEIGHBORS
    return {(x + dx, y + dy) for x, y in footprint for dx, dy in offsets} - footprint


def _income_ready(card):
    return not card.get("BlockedSettlementsRemaining") and not card.get("bGlassDestroyed")


def _sites(card, free, built, isolated):
    w, h = card.get("width"), card.get("height")
    if not all(type(v) is int and v > 0 for v in (w, h)) or w * h > len(free):
        return
    locked = _has(card, 16, "Nail")
    if locked and not isinstance(card.get("rotated"), bool) and w != h:
        return
    rotations = (bool(card.get("rotated")),) if locked else ((False, True) if w != h else (False,))
    for rot in rotations:
        width, height = (h, w) if rot else (w, h)
        for x, y in free:
            footprint = _cells(x, y, width, height)
            if not footprint <= free:
                continue
            border = _border(footprint)
            if not (border & isolated or (_has(card, 9, "Lonely") and border & built)):
                yield x, y, rot, footprint, border


def _arcade_links(placed, pending, free, built, isolated):
    """Value one reachable scoring partner per Arcade without double-counting its alternatives."""
    pieces = [(card, [(cells, _border(cells))], True) for card, cells in placed]
    pieces.extend((card, [(cells, border) for _, _, _, cells, border in _sites(card, free, built, isolated)], False)
                  for card in pending)
    targets = [piece for piece in pieces if piece[0]["card"] in ARCADE_PARTNERS]
    potential = connected = 0
    for card, options, on_board in pieces:
        if card["card"] != "Arcade" or _has(card, 9, "Lonely"):
            continue
        reachable, active = 0, 0
        for target, target_options, target_on_board in targets:
            if _has(target, 9, "Lonely"):
                continue
            if any(border & other and not cells & other
                   for cells, border in options for other, _ in target_options):
                value = ARCADE_PARTNERS[target["card"]]
                reachable = max(reachable, value)
                if on_board and target_on_board:
                    active = max(active, value)
        potential += reachable
        connected += active
    return potential, connected


def _counts_as_dining(card):
    return card.get("building_type") == "Dining" or card.get("card") == "TempStore" or _has(card, 6)


def _cafe_partner(card, available):
    if not _counts_as_dining(card) or _has(card, 9, "Lonely"):
        return False
    return any(_counts_as_dining(other) and other.get("card") != card.get("card")
               and (card.get("card") == "OneCafe" or other.get("card") == "OneCafe")
               and not _has(other, 9, "Lonely") for other in available)


def _cafe_links(placed, pending, free, built, isolated):
    dining = [(c, [cells], True) for c, cells in placed if _counts_as_dining(c)
              and not c.get("BlockedSettlementsRemaining") and not c.get("bGlassDestroyed")]
    dining.extend((c, [cells for _, _, _, cells, _ in _sites(c, free, built, isolated)], False)
                  for c in pending if _counts_as_dining(c))
    possible = active = 0
    for cafe, sites, on_board in dining:
        if cafe["card"] != "OneCafe" or _has(cafe, 9, "Lonely"):
            continue
        linked = [on_board and placed_partner for partner, partners, placed_partner in dining
                  if partner["card"] != "OneCafe" and not _has(partner, 9, "Lonely")
                  and any(not cells & other and _border(cells) & other for cells in sites for other in partners)]
        possible += 10 * bool(linked)
        active += 10 * any(linked)
    return possible, active


def _gacha_threshold(placed):
    """Count 15-flow triggers from local flow and unambiguous LittleGreen overflow."""
    active = [(c, cells) for c, cells in placed
              if not c.get("BlockedSettlementsRemaining") and not c.get("bGlassDestroyed")]
    gacha = [i for i, (c, _) in enumerate(active) if c.get("card") == "Gacha"]
    if not gacha:
        return 0
    bikes = [_border(cells, diagonals=True) for c, cells in active if c.get("card") == "BikeStation"]
    amounts = [max(0, c.get("OwnFlow") or 0) + 10 * sum(bool(cells & ring) for ring in bikes)
               for c, cells in active]
    caps = [c.get("base_capacity") for c, _ in active]
    for i, (card, cells) in enumerate(active):
        if card.get("card") != "LittleGreen" or caps[i] != 5 or amounts[i] <= caps[i]:
            continue
        border = _border(cells)
        neighbors = [j for j, (_, other) in enumerate(active)
                     if i != j and other & border and (not _number(caps[j]) or amounts[j] < caps[j])]
        if len(neighbors) == 1 and neighbors[0] in gacha:
            j = neighbors[0]
            amounts[j] += min(amounts[i] - caps[i], caps[j] - amounts[j])
    return sum(int(min(amounts[i], caps[i]) // 15) for i in gacha if _number(caps[i]) and caps[i] >= 15)


def _congestion_blind(view):
    level = view.get("level") or {}
    return level.get("blind_type") == 2 and (level.get("boss") or {}).get("id") == "CongestionPenalty"


def _glass_overflow(card):
    capacity = card.get("base_capacity")
    return _has(card, 4, "Glass") and (not _number(capacity) or capacity < 30)


def _place(view, *, cards=None, lookahead=False, preserve=None, require_surrounded=False):
    board = view["board"]
    if not board.get("geometry_known"):
        return None
    free = set(map(tuple, board.get("free_cells") or []))
    built = set()
    isolated = set()
    placed = []
    flow_board = []
    shops = []
    for item in board.get("buildings") or []:
        if item.get("footprint") is None or not isinstance(item.get("effects"), list):
            return None
        existing = set(map(tuple, item["footprint"]))
        built.update(existing)
        if _has(item, 9, "Lonely"):
            isolated.update(existing)
        if lookahead and item.get("card") == "Konbini" and _income_ready(item):
            shops.append(_border(existing))
        if lookahead:
            flow_board.append((item, existing))
        if (lookahead and (_combo_card(item) or _counts_as_dining(item))
                and not item.get("BlockedSettlementsRemaining") and not item.get("bGlassDestroyed")):
            placed.append((item, existing))
    hand = board.get("hand") or []
    pool = hand if cards is None else cards
    upcoming = _known_draws(view, 5) if lookahead and board.get("plays", 0) > 1 else []
    pending = [c for c in (*hand, *upcoming) if lookahead and c is not None
               and (_combo_card(c) or _counts_as_dining(c))
               and _id(c) and isinstance(c.get("effects"), list)]
    combo_cards = pending + [c for c, _ in placed]
    combo_available = any(c["card"] == "Arcade" for c in combo_cards) and any(
        c["card"] in ARCADE_PARTNERS for c in combo_cards)
    cafe_available = any(_cafe_partner(c, combo_cards) for c in combo_cards)
    flow_cards = {"BikeStation", "Gacha", "LittleGreen"}
    flow_available = lookahead and any(c.get("card") == "Gacha" for c in (*hand, *upcoming) if c)
    flow_available = flow_available or any(c.get("card") == "Gacha" for c, _ in flow_board)
    flow_pending = [c for c in (*hand, *upcoming) if c and c.get("card") in flow_cards]
    congestion = _congestion_blind(view)
    best = None
    for card in pool:
        if (card.get("kind") != "建筑" or not _id(card) or not isinstance(card.get("effects"), list)
                or (congestion and _glass_overflow(card))):
            continue
        for x, y, rot, footprint, border in _sites(card, free, built, isolated):
            blocked = isolated | footprint if _has(card, 9, "Lonely") else isolated
            if require_surrounded and not border <= built:
                continue
            if preserve is not None and not next(_sites(preserve, free - footprint, built | footprint, blocked), None):
                continue
            transport = card.get("building_type") == "Transport"
            usable_edges = len(border & free)
            value = _roster_score(card) + 4 * len(border & built) + (usable_edges if transport else -usable_edges)
            if lookahead:
                edges = shops + ([border] if card["card"] == "Konbini" else [])
                occupied = built | footprint
                value += sum(3 * len(neighbors & occupied) + 8 * (neighbors <= occupied)
                             for neighbors in edges)
            potential = connected = 0
            if combo_available or cafe_available:
                trial = placed + [(card, footprint)] if _combo_card(card) or _counts_as_dining(card) else placed
                possible = [c for c in pending if c["id"] != card["id"]]
                layout = (trial, possible, free - footprint, built | footprint, blocked)
                if combo_available:
                    potential, connected = _arcade_links(*layout)
                if cafe_available:
                    cafes, active_cafes = _cafe_links(*layout)
                    potential += cafes
                    connected += active_cafes
            flow_now = flow_possible = 0
            if flow_available:
                flow_trial = flow_board + [(card, footprint)]
                flow_now = flow_possible = _gacha_threshold(flow_trial)
                for other in flow_pending:
                    if other["id"] == card["id"]:
                        continue
                    for _, _, _, site, _ in _sites(other, free - footprint, built | footprint, blocked):
                        flow_possible = max(flow_possible, _gacha_threshold(flow_trial + [(other, site)]))
            key = (potential, flow_now, flow_possible, value + connected, -card.get("index", 0), -y, -x, not rot)
            if best is None or key > best[0]:
                best = key, card, x, y, rot
    if best:
        _, card, x, y, rot = best
        detail = "，已为电玩店或一咖舍的相邻联动核对落格" if best[0][0] else ""
        if best[0][1] > _gacha_threshold(flow_board) or best[0][2] > best[0][1]:
            detail += "，为扭蛋店的15客流阈值安排相邻供流"
        return _choose(view, "place", f"放置{card['card']}到({x},{y})，已核对占地、朝向与孤立限制{detail}。",
                       card["id"], x, y, int(rot))
    return None


def _layout_value(placed):
    active = [(card, cells) for card, cells in placed
              if not card.get("BlockedSettlementsRemaining") and not card.get("bGlassDestroyed")]
    _, arcade = _arcade_links(active, [], set(), set(), set())
    bike_rings = [_border(cells, diagonals=True) for card, cells in active if card["card"] == "BikeStation"]
    bike = sum(min(max(0, card["base_capacity"] - (card.get("OwnFlow") or 0)),
                   10 * sum(bool(cells & ring) for ring in bike_rings))
               for card, cells in active if _number(card.get("base_capacity")) and card.get("building_type") != "Transport")
    _, cafes = _cafe_links(active, [], set(), set(), set())
    occupied = set().union(*(cells for _, cells in placed))
    shops = sum(c["card"] == "Konbini" and _border(cells) <= occupied for c, cells in active)
    return arcade, cafes, _gacha_threshold(active), shops, bike


def _rearrange(view):
    """Improve known board synergies before using remaining cells or settling."""
    board = view["board"]
    enabled = BOARD_REARRANGEMENTS.intersection(view.get("capabilities", ()))
    boss = view["level"].get("boss") or {}
    if (not enabled or view["identity"].get("phase") != 2 or board.get("geometry_known") is not True
            or (view["level"].get("blind_type") == 2 and boss.get("id") == "RelocationBan")):
        return None
    rows = board.get("buildings") or []
    if len(rows) < 2 or any(not _id(c) or not c.get("footprint") or not isinstance(c.get("effects"), list) for c in rows):
        return None
    placed = [(c, set(map(tuple, c["footprint"]))) for c in rows]
    free = set(map(tuple, board.get("free_cells") or []))
    land = free.union(*(cells for _, cells in placed))
    forecast = _known_draws(view, 5) if board.get("plays", 0) > 1 else []
    def is_building(c):
        return c and c.get("kind") == "建筑" and isinstance(c.get("effects"), list)
    hand = [c for c in board.get("hand") or [] if is_building(c)]
    pending = hand + [c for c in forecast if is_building(c)]

    def space(layout):
        used = set().union(*(cells for _, cells in layout))
        isolated = set().union(*(cells for c, cells in layout if _has(c, 9, "Lonely")))
        return land - used, used, isolated

    def placeable(layout_space):
        return {c["id"] for c in pending if _id(c) and next(_sites(c, *layout_space), None)}

    before_value = _layout_value(placed)
    best_action = None
    initial_space = space(placed)
    reserved = placeable(initial_space)
    def projected(layout, cards, layout_space):
        return (_arcade_links(layout, cards, *layout_space)[0], _cafe_links(layout, cards, *layout_space)[0])
    pending_links = projected(placed, pending, initial_space)
    hand_links = projected(placed, hand, initial_space)
    best = (*before_value, *hand_links, 0, 0)

    def consider(trial, op, *args):
        nonlocal best, best_action
        value = _layout_value(trial)
        if any(after < before for after, before in zip(value[:-1], before_value[:-1])):
            return
        if value[2] == before_value[2] and value[-1] < before_value[-1]:
            return
        trial_space = space(trial)
        if not reserved <= placeable(trial_space) or any(
               _has(c, 9, "Lonely") and _border(cells) & (trial_space[1] - cells)
               for c, cells in trial):
            return
        if any(after < before for after, before in zip(projected(trial, pending, trial_space), pending_links)):
            return
        ready_links = projected(trial, hand, trial_space)
        moved_anchors = sum(cells != previous and (_combo_card(c) or _counts_as_dining(c))
                            for (c, cells), (_, previous) in zip(trial, placed))
        key = (*value, *ready_links, -3 if op == "swap_buildings" else -1, -moved_anchors)
        if key <= best or any(after < before for after, before in zip(ready_links, hand_links)):
            return
        best, best_action = key, (op, args)

    movable = [(i, c, cells) for i, (c, cells) in enumerate(placed)
               if type(c.get("rotated")) is bool and not _has(c, 16, "Nail")
               and not c.get("BlockedSettlementsRemaining") and not c.get("bGlassDestroyed")]
    for i, card, current in movable:
        x, y = card["GridX"], card["GridY"]
        if "move_building" in enabled:
            dxdy = {(cx - x, cy - y) for cx, cy in current}
            for nx, ny in sorted(free):
                target = {(nx + dx, ny + dy) for dx, dy in dxdy}
                if target <= free:
                    consider(placed[:i] + [(card, target)] + placed[i+1:], "move_building", card["id"], nx, ny)
        if "rotate_building" in enabled and card["width"] != card["height"]:
            width, height = (card["width"], card["height"]) if card["rotated"] else (card["height"], card["width"])
            target = _cells(x, y, width, height)
            if target <= free | current:
                consider(placed[:i] + [(card, target)] + placed[i+1:], "rotate_building", card["id"])
    if "swap_buildings" in enabled and free:
        spare = min(free - initial_space[2] - _border(initial_space[2]), default=None)
        singles = [(i, c, cells) for i, c, cells in movable if len(cells) == 1]
        for j, (i, card, current) in enumerate(singles):
            for k, other, destination in singles[j+1:]:
                trial = placed.copy()
                trial[i], trial[k] = (card, destination), (other, current)
                # The first move also has to satisfy isolation while parked in the spare cell.
                if spare is None or _has(card, 9, "Lonely") or _has(other, 9, "Lonely"):
                    continue
                consider(trial, "swap_buildings", card["id"], *next(iter(current)),
                         other["id"], *next(iter(destination)), *spare)
    if best_action:
        op, args = best_action
        reason = (f"调整场上建筑，电玩联动估值{before_value[0]}→{best[0]}，"
                  f"一咖舍额外客流{before_value[1]}→{best[1]}，扭蛋店15客流触发数{before_value[2]}→{best[2]}，"
                  f"可收钱的社区便利店{before_value[3]}→{best[3]}。")
        if best[5:7] != hand_links:
            reason += "为手中建筑腾出相邻联动格。"
        return _choose(view, op, reason, *args)
    return None


def _spare_income_card(card, *, spare_flow, spare_materials):
    effects = card.get("effects")
    if card.get("kind") == "建筑" and card.get("card") != "StreetShop":
        return effects == [] or (spare_materials and isinstance(effects, list)
                                 and all(effect in (6, 11, 15, "Digital", "Silver", "Energy") for effect in effects))
    return spare_flow and card.get("card") in TRAFFIC and effects == []


_KNOWN_DISCARD_EFFECTS = set(EFFECT_IDS) | set(EFFECT_IDS.values())


def _discardable_for_income(card, *, keep_steel=False):
    effects = card.get("effects")
    return (_id(card) and isinstance(effects, list) and all(e in _KNOWN_DISCARD_EFFECTS for e in effects)
            and not _has(card, 5, "Hardened") and not (keep_steel and _has(card, 7, "Steel")))


def _income_discard(view, *, cleared, likely=False, score_cover=None, spare_flow=False, upgrade_first=False,
                    keep_steel=False, discard_glass=False, draw_shop=False, spare_materials=False):
    board = view["board"]
    observed = board.get("observed") or {}
    remaining = board.get("discards")
    if ("discard" not in view.get("capabilities", ()) or view["legal"].get("CanDiscardHandCards") is not True
            or type(remaining) is not int or remaining < 1
            or not all(observed.get(k) is True for k in ("hand", "buildings", "jokers"))):
        return None
    shops = [c for c in board["buildings"] if c.get("card") == "StreetShop"
             and c.get("bGlassDestroyed") is False and c.get("BlockedSettlementsRemaining") == 0]
    if upgrade_first:
        if (view.get("black_feather") or {}).get("first_discard_available") is not True:
            return None
    elif not shops and not draw_shop:
        return None
    level = view["level"]
    if level.get("blind_type") == 2 and (level.get("boss") or {}).get("id") == "DisposalFee":
        return None
    rack = [c.get("card", "").casefold() for c in board["jokers"]]
    if "greenjoker" in rack and not (cleared or score_cover or likely):
        return None
    # Steel contributes while held. Once the target is booked, it can fund
    # a Street Shop discard unless this run explicitly keeps scoring.
    eligible = [c for c in board["hand"] if _discardable_for_income(c, keep_steel=not cleared or keep_steel)]
    if upgrade_first:
        eligible = [c for c in eligible if c.get("kind") == "建筑" and c["effects"] == []]
    elif score_cover and not cleared:
        eligible = [c for c in eligible if (discard_glass and _glass_overflow(c))
                    or _spare_income_card(c, spare_flow=spare_flow, spare_materials=spare_materials)]
    elif likely and not cleared:
        available = board["hand"] + board["buildings"]
        eligible = [c for c in eligible if c["card"] not in TRAFFIC and not _paired(c, available)
                    and not _cafe_partner(c, available)]
    elif not cleared:
        # Before a confirmed win, trade only a building which cannot fit anywhere
        # on the current board. Keep a hand-dependent scoring line intact.
        if ("spareroom" in rack or not board.get("geometry_known")
                or any(c.get("footprint") is None or not isinstance(c.get("effects"), list)
                       for c in board["buildings"])):
            return None
        eligible = [c for c in eligible if c.get("kind") == "建筑"
                    and all(type(c.get(k)) is int and c[k] > 0 for k in ("width", "height"))
                    and not _has(c, 16, "Nail")
                    and _place({**view, "board": {**board, "hand": [c]}}) is None]
    if not eligible:
        return None
    # Remaining opportunities have cash value when no discard has been used.
    # Only count cards currently in hand, including when the draw pile is empty.
    if not upgrade_first and "delayedgratification" in rack and board.get("discard_actions") in (None, 0):
        bonus = 2 * remaining * rack.count("delayedgratification")
        if ("blueprint" in rack or "brainstorm" in rack
                or len(shops) * min(remaining, len(eligible)) <= bonus):
            return None
    available = board["hand"] + board["buildings"]
    def discard_priority(card):
        if upgrade_first:
            return (card["card"] in ("StreetShop", "Takoyaki"),
                    _hand_value(card, available), card.get("index", 0))
        return (not (discard_glass and _glass_overflow(card)),
                not (card["kind"] == "建筑" and not card["effects"]), _has(card, 7, "Steel"),
                _roster_score(card), card.get("index", 0))

    card = min(eligible, key=discard_priority)
    reason = ("已达标" if cleared else score_cover if score_cover else "按上次结算折减后仍有达标余量" if likely
              else "该建筑在当前盘面没有可用落格")
    reason += f"，单换{card.get('name') or card['card']}。"
    if _has(card, 7, "Steel"):
        reason += "所需分数已入账，这张钢铁可用于换牌收益。"
    if upgrade_first:
        reason += "触发黑羽首换，为这张白板建筑永久加附效。"
    if shops:
        reason += f"场上{len(shops)}栋街边小铺，每栋本次可得1金币。"
    elif draw_shop:
        reason += "固定抽牌顺序中能抽到街边小铺，并给它保留至少一次换牌。"
    choice = _choose(view, "discard", reason, card["id"])
    if shops and choice.get("action"):
        choice["action"]["income_source"] = "StreetShop"
    return choice


def _cash_settlement(view):
    board = view["board"]
    plays = board.get("plays")
    if ("settle" not in view.get("capabilities", ()) or type(plays) is not int or plays < 1
            or board.get("settlement_controls_blocked") is True
            or not all((board.get("observed") or {}).get(k) is True for k in ("buildings", "jokers"))):
        return None
    if any(_has(c, 23, "Mirage") for c in board["buildings"]):
        return None
    participants = [c for c in board["buildings"] if isinstance(c.get("effects"), list)
                    and _has(c, 1, "Shiny") and c.get("bGlassDestroyed") is False
                    and c.get("BlockedSettlementsRemaining") == 0
                    and (c.get("SettlementCountThisRound") or 0) > 0]
    buildings = board["buildings"]
    occupied = {tuple(cell) for c in buildings for cell in c.get("footprint") or []}
    konbini = [c for c in buildings if c.get("card") == "Konbini" and _income_ready(c)
               and c.get("footprint") and _border(set(map(tuple, c["footprint"]))) <= occupied]
    if not participants and not konbini:
        return _refill_income_hand(view, cleared=True)
    choice = _choose(view, "settle", f"本关已达标，剩余{plays}次结算，利用{len(participants)}栋已计分的闪亮建筑"
                     f"和{len(konbini)}栋四周已占满的社区便利店再赚一次金币。")
    choice["action"]["income_source"] = "Shiny" if participants else "Konbini"
    return choice


def _likely_to_clear(view, *, without_copy=False):
    board, level = view["board"], view["level"]
    score, target = board.get("blind_score"), board.get("target")
    last = level.get("last_result") or {}
    if (level.get("blind_type") not in (0, 1) or not all(_number(v) for v in (score, target, last.get("score")))
            or not 0 < score < target or last.get("after") != score or board.get("plays", 0) < 1
            or any(c.get("card", "").casefold() in ("icecream", "popupcraze", "spareroom", "firstcharge")
                   for c in board.get("jokers") or [])):
        return False
    repeat = last["score"]
    if without_copy:
        for card in _copy_targets(board.get("jokers") or []):
            key = card.get("card", "").casefold()
            if key == "bigspender" and card.get("bBlindInvestmentActive") is True:
                repeat /= 2.5
            elif key == "pickyselection":
                mult = level.get("last_multiplier")
                if not _number(mult):
                    return False
                repeat -= 250 * mult
            elif key != "importantcustomer":
                return False
    return (repeat * .7 >= target - score + max(5, target * .08)
            and any(_number(c.get("LastSettlementScore")) and c["LastSettlementScore"] > 0
                    and not c.get("BlockedSettlementsRemaining") and not c.get("bGlassDestroyed")
                    for c in board.get("buildings") or []))


def _place_income_shop(view, excluded=(), *, lookahead=False, preserve_first=False, use_steel=False, cleared=False):
    board = view["board"]
    if (view["legal"].get("CanDiscardHandCards") is not True or not _number(board.get("discards"))
            or board["discards"] <= 0):
        return None
    level = view["level"]
    if level.get("blind_type") == 2 and (level.get("boss") or {}).get("id") == "DisposalFee":
        return None
    hand = board.get("hand") or []
    shops = [c for c in hand if c.get("card") == "StreetShop" and c["id"] not in excluded
             and not _has(c, 5, "Hardened") and (use_steel or not _has(c, 7, "Steel"))]
    if preserve_first and (view.get("black_feather") or {}).get("first_discard_available") is True:
        clean = {c["id"] for c in hand if _id(c) and c.get("kind") == "建筑" and c.get("effects") == []}
        other_fuel = sum(c.get("card") != "StreetShop" and _discardable_for_income(c, keep_steel=not use_steel)
                         for c in hand)
        if len(clean) == 1 and not (cleared and min(board["discards"], other_fuel) >= 2):
            shops = [c for c in shops if c["id"] not in clean]
    if len(shops) < 2 and not any(_id(c) and not _has(c, 5, "Hardened") and (use_steel or not _has(c, 7, "Steel"))
               and (c.get("card") != "StreetShop" or c["id"] in excluded) for c in hand):
        return None
    known = _known_draws(view, 1) if excluded and lookahead else []
    replacement = known[0] if known else None
    preserve = replacement if replacement and replacement.get("kind") == "建筑" else None
    placement = _place(view, cards=shops, lookahead=lookahead, preserve=preserve)
    if placement and placement.get("action"):
        placement["reason"] = "先放街边小铺，再用剩余换牌赚取金币。"
        return placement
    return None


def _place_clear_income(view, *, lookahead):
    hand = view["board"].get("hand") or []
    stalls = [c for c in hand if c.get("card") == "Takoyaki" and not _has(c, 7, "Steel", "Hardened")]
    placement = _place(view, cards=stalls, lookahead=lookahead) if stalls else None
    if placement and placement.get("action"):
        placement["reason"] = "离关前放置丸子小摊，争取通关金币。"
        return placement
    return None


def _place_konbini(view):
    shops = [c for c in view["board"].get("hand") or [] if c.get("card") == "Konbini"
             and _income_ready(c) and not _has(c, 7, "Steel", "Hardened")]
    placement = _place(view, cards=shops, require_surrounded=True) if shops else None
    if placement and placement.get("action"):
        placement["reason"] = "把社区便利店放进已四面相邻的位置，让后续结算可以收钱。"
        return placement
    return None


def _silver_floor(view):
    board = view["board"]
    if (view["level"].get("blind_type") not in (0, 1)
            or (board.get("observed") or {}).get("jokers") is not True
            or any(c.get("card") != "MerchSales" or c.get("effects") != [] for c in board.get("jokers") or [])
            or any(not isinstance(c.get("effects"), list)
                   or not set(c["effects"]) <= {1, 11, "Shiny", "Silver"} for c in board["buildings"])):
        return 0
    return 50 * sum(_has(c, 11, "Silver") and c.get("kind") == "建筑" and _income_ready(c)
                    and (c.get("LastSettlementScore") or 0) >= 50 for c in board["buildings"])


def _preview_income(view, config, *, opening_estimate=None):
    board = view["board"]
    score, target = board.get("blind_score"), board.get("target")
    estimate = board.get("preview_policy_score", board.get("settlement_preview"))
    if not all(type(v) is int for v in (score, target)) or not 0 <= score < target:
        return None
    model = type(estimate) is not int and type(opening_estimate) is int
    if model:
        estimate = opening_estimate
    if type(estimate) is not int:
        floor = _silver_floor(view)
        if score + floor >= target and len(board["hand"]) <= 1:
            cover = f"已入账{score}分，场上银质保底{floor}分"
            return ((config["first_discard"] and _income_discard(
                         view, cleared=False, score_cover=cover, upgrade_first=True))
                    or _income_discard(view, cleared=False, score_cover=cover))
        return None
    if score + estimate < target + (max(5, target // 20) if model else 0):
        return None
    rack = {c.get("card", "").casefold() for c in board.get("jokers") or []}
    taxed = (view["level"].get("boss") or {}).get("id") == "BusinessTax" and view["level"].get("blind_type") == 2
    source = "小关模型估计" if model else "计入营业税的预览" if taxed else "游戏预览"
    reason = f"已入账{score}分，{source}本次{estimate}分，合计{score + estimate}/{target}。"
    if not rack.intersection(("spareroom", "shootthemoon")):
        # Growth multipliers can lose 0.02 per discarded card. Leave a margin
        # before using a discard to earn gold on an uncleared blind.
        safe_discard = not rack.intersection(("greenjoker", "ramen")) or score + .96 * estimate >= target
        cover = f"{source}留有达标余量"
        income = (_place_income_shop(view, lookahead=True, preserve_first=safe_discard and config["first_discard"])
                  or (safe_discard and config["first_discard"] and _income_discard(
                      view, cleared=False, score_cover=cover, upgrade_first=True))
                  or (safe_discard and _income_discard(view, cleared=False, score_cover=cover, spare_flow=model))
                  or _place_clear_income(view, lookahead=True) or _place_konbini(view))
        if income:
            return dict(income, reason=reason + income["reason"])
    choice = _choose(view, "settle", reason + "按当前盘面结算，保留其余牌。")
    return _with_rack_advice(_reorder(view, "settle"), choice, config)


def _score_preview_factors(board):
    chips, mult = board.get("settlement_chips"), board.get("settlement_multiplier")
    if all(_number(v) and v >= 0 for v in (chips, mult)):
        return chips, mult, "引擎预览"
    visible = board.get("preview_ocr") or {}
    if visible.get("status") == "observed":
        return visible.get("chips"), visible.get("multiplier"), "OCR预览"
    return None, None, None


def _comparable_settlement_without_preview(view):
    board, level = view["board"], view["level"]
    previous = ((board.get("traffic") or {}).get("last_settlement") or {}).get("buildings")
    current = board.get("buildings") or []
    if (not isinstance(previous, list) or not previous or len(previous) != len(current)
            or board.get("effects_used") != 0
            or (level.get("last_scoring_board") or {}).get("has_unattributed_multiplier") is not False):
        return False
    footprints = {row["id"]: (row.get("GridX"), row.get("GridY"), row.get("OwnFlow"),
                              row.get("effects"), row.get("rotated")) for row in current if _income_ready(row)}
    return (all(row.get("x") is not None and row.get("y") is not None and type(row.get("own")) is int
                and isinstance(row.get("effects"), list) and type(row.get("rotated")) is bool for row in previous)
            and footprints == {row["id"]: (row["x"], row["y"], row["own"], row["effects"], row["rotated"])
                               for row in previous})


def _repeat_income(view, config):
    """Use remaining hand cards for income once the observed score covers the blind."""
    board, level = view["board"], view["level"]
    score, target, plays = (board.get(key) for key in ("blind_score", "target", "plays"))
    last = level.get("last_result") or {}
    repeat = last.get("score")
    if (type(plays) is not int or plays < 1
            or not all(_number(v) for v in (score, target, repeat))
            or not 0 < repeat <= score < target or last.get("after") != score
            or not any(_income_ready(c) and (c.get("LastSettlementScore") or 0) > 0
                       for c in board.get("buildings") or [])):
        return None
    rack = board.get("jokers") or []
    effects = [str(c.get("card", "")).casefold() for c in (*rack, *_copy_targets(rack))]
    if set(effects) & {"firstcharge", "greenjoker", "icecream", "shootthemoon"}:
        return None
    chips, mult, source = _score_preview_factors(board)
    if all(_number(v) and v > 0 for v in (chips, mult)):
        # Keep all steel in hand and cap the preview against this blind's actual
        # previous settlement. Only tax the HUD total, never the booked score.
        chips -= 100 * effects.count("spareroom")
        effects_used = board.get("effects_used")
        if "onsitedispatch" in effects and (type(effects_used) is not int or effects_used >= 2):
            mult /= 2.5 ** effects.count("onsitedispatch")
        mult *= .96 ** effects.count("ramen")
        product = max(0, chips) * max(0, mult) * (.75 if active_business_tax(level) else 1.)
    elif (plays >= 2 and not (set(effects) & {"spareroom", "onsitedispatch", "popupcraze", "ramen"})
          and _comparable_settlement_without_preview(view)):
        source, product = "同盘面上次实得", repeat
    else:
        return None
    per_hand = int(.85 * min(product, repeat if plays == 1 else 1.6 * repeat))
    needed = target - score
    counted_plays = max(1, plays - 1)
    reserve = plays - counted_plays
    if per_hand * counted_plays < needed + max(5, needed * .05):
        return None
    cover = f"还差{needed}分，{source}扣除换牌影响后按每次{per_hand}分估"
    if reserve:
        cover += f"，保留{reserve}次结算"
    decision = (_place_income_shop(view, lookahead=True, preserve_first=config["first_discard"])
                or _draw_income_shop(view, cover, first_discard=config["first_discard"])
                or (config["first_discard"] and _income_discard(
                    view, cleared=False, score_cover=cover, upgrade_first=True))
                or _income_discard(view, cleared=False, score_cover=cover, spare_flow=True, spare_materials=True)
                or _refill_income_hand(view, cleared=False, cover=cover))
    if decision:
        return dict(decision, income_forecast=dict(source=source, required=needed, per_hand=per_hand,
                                                  counted_plays=counted_plays, reserve=reserve))
    return None


def _draw_income_shop(view, cover=None, *, first_discard, cleared=False):
    board = view["board"]
    discards = board.get("discards")
    hand = board.get("hand") or []
    if any(c.get("card") == "StreetShop" for c in (board.get("buildings") or []) + hand):
        return None
    if cleared and (refill := _refill_income_hand(view, cleared=True)):
        return refill
    fuel = sum(_discardable_for_income(c) if cleared else _spare_income_card(c, spare_flow=True, spare_materials=True)
               for c in hand)
    if type(discards) is not int or discards < 2 or fuel < 2:
        return None
    draws = _known_draws(view, discards - 1)
    shop = next((c for c in draws if c is not None and c.get("card") == "StreetShop"
                 and isinstance(c.get("effects"), list) and not _has(c, 7, "Steel")), None)
    if not shop or not _place(view, cards=[shop]):
        return None
    return ((first_discard and _income_discard(view, cleared=cleared, score_cover=cover,
                                               upgrade_first=True, draw_shop=True))
            or _income_discard(view, cleared=cleared, score_cover=cover, spare_flow=True,
                               draw_shop=True, spare_materials=True))


def _refill_income_hand(view, *, cleared, cover=None):
    board, level = view["board"], view["level"]
    hand, buildings = board.get("hand") or [], board.get("buildings") or []
    limit, plays, discards = (board.get(k) for k in ("hand_limit", "plays", "discards"))
    if (not all(type(value) is int and value > 0 for value in (limit, plays, discards))
            or plays < 2 or "settle" not in view.get("capabilities", ())
            or view["legal"].get("CanDiscardHandCards") is not True
            or (level.get("blind_type") == 2 and (level.get("boss") or {}).get("id") == "DisposalFee")
            or not all((board.get("observed") or {}).get(k) is True for k in ("hand", "buildings", "jokers"))):
        return None
    if (board.get("discard_actions") in (None, 0)
            and any(c.get("card") == "DelayedGratification" for c in board.get("jokers") or [])):
        return None
    feed = _known_draws(view, max(0, limit - len(hand)))
    ready = any(c.get("card") == "StreetShop" and _income_ready(c) for c in buildings)
    fuel = [c for c in hand + [c for c in feed if c is not None]
            if c.get("card") != "StreetShop" and _discardable_for_income(c, keep_steel=not cleared)]
    if ready:
        draws_fuel = any(c is not None and c in fuel for c in feed)
        station = (not hand and any(c.get("card") == "TrafficStation" and _income_ready(c)
                                   and (c.get("SettlementCountThisRound") or 0) > 0 for c in buildings))
        if not (draws_fuel or station):
            return None
    else:
        shop = next((c for c in hand + [c for c in feed if c is not None]
                     if c.get("card") == "StreetShop" and isinstance(c.get("effects"), list)
                     and not _has(c, 7, "Steel") and _place(view, cards=[c])), None)
        if shop is None or not fuel or not any(c is not None for c in feed):
            return None
    prefix = "本关已达标" if cleared else cover
    reason = (f"{prefix}，结算后按手牌上限{limit}补牌。"
              "先把街边小铺和可换的牌留到下一拍刷钱。")
    choice = _choose(view, "settle", reason)
    if choice.get("action"):
        choice["action"]["income_source"] = "StreetShopRefill"
    return choice


def _refill_before_clear(view):
    board = view["board"]
    if type(board.get("plays")) is not int or board["plays"] < 2:
        return None
    chips, mult, source = _score_preview_factors(board)
    score, target = board.get("blind_score"), board.get("target")
    if not all(_number(value) for value in (chips, mult, score, target)) or not 0 <= score < target:
        return None
    needed = target - score
    estimate = int(.85 * chips * mult * (.75 if active_business_tax(view["level"]) else 1.))
    if estimate < needed + max(5, needed * .05):
        return None
    cover = f"{source}折减后估{estimate}分，当前还差{needed}分"
    return _refill_income_hand(view, cleared=False, cover=cover)


def _single_scoring_income(view, config):
    board, level = view["board"], view["level"]
    rack = board.get("jokers") or []
    effects = [str(c.get("card", "")).casefold() for c in (*rack, *_copy_targets(rack))]
    congestion, taxed = _congestion_blind(view), active_business_tax(level)
    boss = (level.get("boss") or {}).get("id")
    if (board.get("plays") != 1 or "onepunch" not in effects
            or (level.get("blind_type") == 2 and not (congestion or taxed or boss in ("PollutionIncident", "BusinessSuspension")))
            or (congestion and any(c.get("card") == "LoanCenter" for c in board.get("buildings") or []))
            or set(effects) & {"firstcharge", "greenjoker", "shootthemoon"}):
        return None
    chips, mult, source = _score_preview_factors(board)
    score, target = board.get("blind_score"), board.get("target")
    if not all(_number(v) for v in (chips, mult, score, target)) or not 0 <= score < target:
        return None
    chips -= 100 * effects.count("spareroom")
    if (board.get("effects_used") or 0) >= 2:
        mult /= 2.5 ** effects.count("onsitedispatch")
    mult *= .96 ** effects.count("ramen")
    estimate = int(.85 * max(0, chips) * mult * (.75 if taxed else 1.))
    needed = target - score
    if estimate < needed + max(5, needed * .05):
        return None
    cover = f"一锤定音，{source}折减后估{estimate}分，当前还差{needed}分"
    income = _place_income_shop(view, lookahead=True, preserve_first=config["first_discard"])
    if income is None and not board.get("buildings"):
        return None
    income = (income
              or _draw_income_shop(view, cover, first_discard=config["first_discard"])
              or (config["first_discard"] and _income_discard(
                  view, cleared=False, score_cover=cover, upgrade_first=True))
              or _income_discard(view, cleared=False, score_cover=cover, spare_flow=True,
                                 discard_glass=congestion, spare_materials=True))
    if income:
        return dict(income, income_forecast=dict(source=source, required=needed, per_hand=estimate,
                                                counted_plays=1, reserve=0))
    if not congestion:
        shiny = [c for c in board.get("hand") or [] if _has(c, 1, "Shiny") and not _has(c, 7, "Steel")]
        income = _place(view, cards=shiny, lookahead=True) or _place_clear_income(view, lookahead=True)
        if income:
            return income
    return _choose(view, "settle", cover + "。当前可用的收益动作已处理，进行唯一一次结算。")


def _playing(view, config, *, opening_estimate=None):
    board = view["board"]
    if view["legal"].get("CanFinishCurrentBlind") is True:
        if board.get("settlement_controls_blocked") is True:
            return _result("wait", "暂停页或结算界面挡住了操作，保留剩余收益机会。")
        if (risk := settlement_overflow_risk(view)) is not None:
            income = _income_discard(view, cleared=True)
            if income:
                return dict(income, overflow_risk=risk)
            finish = _choose(view, "finish", f"已入账{risk['booked']}分并达标，额外结算存在积分越界风险，先收分。")
            return dict(_with_rack_advice(_reorder(view, "finish"), finish, config), overflow_risk=risk)
        score, target = board.get("blind_score"), board.get("target")
        if type(score) is int and type(target) is int and score >= target > 0:
            keep_steel = (config["harvest_after_target"] and board.get("can_continue_settlement") is True
                          and (board.get("plays") or 0) > 0)
            double_payout = sum(c.get("card") == "StreetShop" and _income_ready(c) for c in board.get("buildings") or []) >= 2
            income = (_place_income_shop(view, lookahead=config["lookahead_tactics"],
                                         preserve_first=config["lookahead_tactics"] and config["first_discard"],
                                         use_steel=not keep_steel, cleared=True)
                      or (config["lookahead_tactics"] and _draw_income_shop(
                          view, first_discard=config["first_discard"], cleared=True))
                      or (config["lookahead_tactics"] and config["first_discard"]
                          and _income_discard(view, cleared=True, upgrade_first=True))
                      or (double_payout and _income_discard(view, cleared=True, keep_steel=keep_steel))
                      or _place_clear_income(view, lookahead=config["lookahead_tactics"])
                      or (_place_konbini(view) if config["lookahead_tactics"] and board.get("plays", 0) else None)
                      or _income_discard(view, cleared=True, keep_steel=keep_steel))
            if income:
                return income
            extra = _cash_settlement(view)
            if extra:
                interest = _reorder(view, "finish") if board.get("plays") == 1 else None
                return _with_rack_advice(interest, extra, config)
        if config["harvest_after_target"] and board.get("can_continue_settlement") is True:
            score, target, plays = board.get("blind_score"), board.get("target"), board.get("plays")
            buildings = board.get("buildings") or []
            scoring = [c for c in buildings if _number(c.get("LastSettlementScore")) and c["LastSettlementScore"] > 0
                       and c.get("bGlassDestroyed") is not True and c.get("BlockedSettlementsRemaining") == 0]
            if (type(score) is int and type(target) is int and score >= target > 0
                    and type(plays) is int and plays > 0 and scoring
                    and (board.get("observed") or {}).get("buildings") is True):
                extra = _choose(view, "settle", f"冲分模式：已达标{score}/{target}，剩余{plays}次结算，"
                                f"{scoring[0].get('card')}在上次结算得分且当前可继续结算。")
                return _with_rack_advice(_reorder(view, "finish") if plays == 1 else None, extra, config)
        finish = _choose(view, "finish", "本关已达标，可用的收益动作已处理。")
        return _with_rack_advice(_reorder(view, "finish"), finish, config)
    if not _number(board.get("plays")) or board["plays"] <= 0:
        return _result("wait", "等待可用结算次数或本关结束状态。")
    hand, built = board.get("hand"), board.get("buildings")
    observed = board.get("observed") or {}
    if hand is None or built is None or any(observed.get(key) is False for key in ("hand", "buildings")):
        return _result("wait", "需要本帧的手牌和棋盘观测。")
    if config["lookahead_tactics"] and "move_joker" in view.get("capabilities", ()):
        move = _reorder(view, "settle")
        if move:
            return move
    if config["lookahead_tactics"] and (income := (_single_scoring_income(view, config)
                                                 or _repeat_income(view, config) or _refill_before_clear(view))):
        return income
    preview_decision = _preview_income(view, config, opening_estimate=opening_estimate) if config["lookahead_tactics"] else None
    if preview_decision:
        return preview_decision
    if config["lookahead_tactics"]:
        from n10_opening import plan
        opening = plan(view)
        if opening:
            op, arguments, first, second = opening
            reason = (f"基础牌组双轮布局估计{first}＋{second}分。" if board["plays"] == 2
                      else f"基础牌组布局估计本次{second}分。")
            if op == "discard":
                reason += "用小批客流换入牌序已知的建筑，把它纳入首轮计分。"
            return _choose(view, op, reason + "保留已安排的餐饮、电玩和客流联动。", *arguments)
    held = (_retain_steel(hand, built, first_settlement=(view.get("black_feather") or {}).get("settlements") == 0,
                          plays=board["plays"]) if config["lookahead_tactics"] else set())
    playable = [c for c in hand if c.get("id") not in held]
    discards = board.get("discards")
    likely = config["lookahead_tactics"] and _likely_to_clear(view)
    if likely:
        placement = _place_income_shop(view, lookahead=True, preserve_first=config["first_discard"])
        if placement:
            return placement
    discard = _income_discard(view, cleared=False, likely=likely) or _discard(view, config)
    if likely and discard is None:
        placement = _place_clear_income(view, lookahead=True)
        if placement:
            return placement
    if discard is None and held and type(discards) is int and discards > 0:
        discard = _swap_optional_flow(view, playable)
    place_view = {**view, "board": {**board, "hand": playable}} if held else view
    if discard and discard.get("action") and discard["action"]["op"] == "discard":
        # The passive pays only when the shop is already on the board. Keep
        # the planned discard in hand and place its income source first.
        targets = discard["action"]["arguments"]
        placement = _place_income_shop(place_view, targets, lookahead=config["lookahead_tactics"])
        if placement:
            return placement
    candidate = discard or (_rearrange(place_view) if config["lookahead_tactics"] else None)
    candidate = candidate or _place(place_view, lookahead=config["lookahead_tactics"])
    if candidate:
        return candidate
    if not board.get("geometry_known") and any(c.get("kind") == "建筑" for c in hand):
        return _result("manual", "手中有建筑，当前地块或占地不完整，请核对棋盘。")
    if built and any(not isinstance(c.get("effects"), list) for c in built) and any(c.get("kind") == "建筑" for c in hand):
        return _result("manual", "当前建筑的附效未读全，请确认是否存在禁止相邻放置的建筑。")
    level = view["level"]
    hold_flow = config["lookahead_tactics"] and _congestion_blind(view)
    if built and not hold_flow:
        for c in playable:
            if _id(c) and c.get("card") in TRAFFIC:
                return _choose(view, "play", f"场上已有建筑，使用客流牌{c['card']}。", c["id"])
    if built or board.get("jokers"):
        if hold_flow and _score_preview_factors(board)[:2] == (0, 0):
            return _result("wait", "拥堵问责的预览为0×0，保留本次结算。")
        reason = "已完成本手可识别的放置和客流操作，结算当前盘面。"
        if hold_flow and any(c.get("card") in TRAFFIC for c in playable):
            reason = "拥堵问责在产生拥堵时会使本次结算归零，先保留可选客流牌并结算当前盘面。"
        if held:
            reason += f"保留{len(held)}张钢铁牌在手，每张提供×1.5倍率。"
        # The last settlement can take us straight to the result without a
        # separate finish action. Only switch if a repeat clears without copies.
        interest_target = any(c.get("card", "").casefold() == "importantcustomer" and c.get("can_copy") is True
                              for c in board.get("jokers") or [])
        before_auto_clear = interest_target and board["plays"] == 1 and _likely_to_clear(view, without_copy=True)
        return _with_rack_advice(_reorder(view, "finish" if before_auto_clear else "settle"),
                                 _choose(view, "settle", reason), config)
    return _result("manual", "空场缺少已识别的得分途径，请核对剩余手牌可用效果。")


def _protect_settlement(view, decision):
    if (decision.get("action") or {}).get("op") != "settle":
        return decision
    risk = settlement_overflow_risk(view)
    if risk is None:
        return decision
    board = view["board"]
    target = board.get("target")
    draws = view["information"].get("draw_sequence")
    rack = {c.get("card") for c in board.get("jokers") or []}
    # A confirmed non-steel replacement preserves the planned reduction.
    # These hand-dependent effects can otherwise invalidate the forecast.
    if (risk["raw"] is not None and type(target) is int and target > 0
            and not rack & {"SpareRoom", "ShootTheMoon", "GreenJoker", "Ramen"}
            and view["information"].get("draw_order_observed") is True and isinstance(draws, list)
            and (not draws or isinstance(draws[0].get("effects"), list) and not _has(draws[0], 7, "Steel"))
            and view["legal"].get("CanDiscardHandCards") is True and (board.get("discards") or 0) > 0):
        steel = next((c for c in board.get("hand") or [] if _id(c) and c.get("effects") == [7]), None)
        after = risk["booked"] + risk["added"] / 1.5
        if (steel and risk["raw"] / 1.5 < SAFE_SINGLE_SCORE and after < INT32_MAX
                and after >= target * 1.02):
            choice = _choose(view, "discard", "先换掉一张钢铁，降低本手倍率并保留达标余量，再读取结算预览。", steel["id"])
            return dict(choice, overflow_risk=risk)
    reason = f"当前已入账{risk['booked']}分，本次估分存在积分越界风险，保留结算机会。"
    return dict(_result("wait", reason), overflow_risk=risk)


def _replacement(view, old, target, reason):
    target["generation"] = view["shop"].get("generation")
    if not market.valid_id(target["generation"]) or not market.valid_id(target["id"]):
        return _result("wait", "换入目标缺少有效的商店代次或实例ID。")
    decision = _choose(view, "sell_joker", reason, old["id"], old["sell_price"])
    decision["replacement_target"] = target
    return decision


def _shop(view, config):
    board, shop = view["board"], view["shop"]
    if shop.get("ready") is not True or not market.price(shop.get("money")):
        return _result("wait", "等待商店报价和钱包。")
    if not isinstance(shop.get("offers"), list):
        return _result("wait", "等待直售货架。")
    cash, reserve = shop["money"], config["cash_reserve"]
    rack = board.get("jokers")
    old = market.weakest_sale(view)
    plans = []
    for c in shop["offers"]:
        if not market.buyable_offer(c):
            continue
        p = c["price"]
        name = c.get("name") or c["card"]
        if c["kind"] == "建筑":
            value, note = market.building_upgrade(c, view)
            if value < 2.1 or p > cash or (p and cash - p < reserve):
                continue
            reason = f"购买{name}，报价{p}金币。{note}。"
        elif c["kind"] == "策略":
            if market.room_for(board, c) and market.free_slotless_pick(c, view):
                return _choose(view, "buy_card", f"先领取免费且不占栏的负像{name}，再比较其他报价。",
                               c["id"], c["name_id"], c["number"], p)
            if not isinstance(rack, list) or any(h.get("card") == c["card"] for h in rack):
                continue
            # These rule changes consume a neighbouring card or remove most of
            # the run's settlements; baseline valuation cannot price that cost.
            if c.get("card") in ("OniWarrior", "FirstCharge"):
                continue
            value = market.joker_value(c, view)
            punch = market.one_punch_projection(view) if c["card"] == "OnePunch" else None
            if c["card"] == "OnePunch" and (not punch or punch[0] < punch[1]):
                continue
            terms = (f"只剩一次结算，手牌上限加2。按上次实得折减后估{punch[0]}分，"
                     f"下一关门槛{punch[1]}分。" if punch else "")
            if c["card"] == "WelcomeBack" and market.free_refresh_engine(view):
                terms += "已具备每家商店首次免费刷新，每次刷新永久增加0.3倍率。"
            joker_reserve = market.purchase_reserve(c, reserve)
            if "sell_joker" in view.get("capabilities", ()) and market.valid_id(shop.get("generation")):
                punch_exchange = market.one_punch_exchange(c, view)
                if punch_exchange:
                    held, gain, reason = punch_exchange
                    net_price = p - held["sell_price"]
                    if cash - net_price >= joker_reserve:
                        target = dict(kind="card", id=c["id"], card=c["card"], price=p)
                        plans.append((gain - .12*p - market.spending_score_cost(view, net_price),
                                      _replacement(view, held, target, f"用{name}替换。{reason}")))
            if not market.room_for(board, c):
                cash_sale = market.cash_engine_sale(view, c, joker_reserve)
                replacement = cash_sale or old
                gain = market.replacement_gain(c, replacement, view) if replacement else None
                if (not replacement or "sell_joker" not in view.get("capabilities", ())
                        or not market.valid_id(shop.get("generation")) or gain is None
                        or cash + replacement[0]["sell_price"] - p < joker_reserve):
                    continue
                held, held_value = replacement
                value = held_value + gain
                reason = (f"满栏，比较当前牌堆条件后用{name}换下{held.get('name') or held['card']}。"
                          f"相对估值{held_value:.1f}→{value:.1f}，实报售价{held['sell_price']}，新牌价格{p}。")
                if cash_sale:
                    reason += "按交易后的钱包和材质期望，流动资金可接续原有底分，同时恢复1个手牌位。"
                reason += terms
                target = dict(kind="card", id=c["id"], card=c["card"], price=p)
                plans.append((gain - .12*p - market.spending_score_cost(view, p - held["sell_price"]),
                              _replacement(view, held, target, reason)))
                continue
            if value <= 0 or p > cash or (rack and p and cash - p < joker_reserve):
                continue
            reason = f"购买{name}，当前报价{p}金币。"
            reason += terms
            if joker_reserve < reserve and cash - p < reserve:
                reason += f"其直接倍率优先于部分金币储备，买后还剩{cash - p}金币。"
        else:
            continue
        purchase = _choose(view, "buy_card", reason, c["id"], c["name_id"], c["number"], p)
        plans.append((value - .12*p - market.spending_score_cost(view, p), purchase))
    if isinstance(shop.get("owned"), list) and "buy_coupon" in view.get("capabilities", ()):
        owned = {c.get("id") for c in shop["owned"]}
        for index, coupon in enumerate(shop.get("coupons") or []):
            price = coupon.get("price")
            if (not market.valid_id(coupon.get("offer")) or not market.price(price) or price > cash
                    or (price and cash - price < reserve) or coupon.get("content") in owned):
                continue
            value = market.coupon_value(coupon, view)
            if value > 0:
                name = coupon.get("name") or coupon["content"]
                purchase = _choose(view, "buy_coupon", f"购买本局永久生效的{name}，报价{price}金币。", index)
                plans.append((value - .12*price - market.spending_score_cost(view, price), purchase))
    room = market.room_for(board)
    can_replace = bool(old and {"pack_take", "sell_joker"}.issubset(view.get("capabilities", ()))
                       and market.valid_id(shop.get("generation")))
    last = view["level"].get("last_result") or {}
    last_score, target_score = last.get("after"), view["level"].get("target")
    strong_clear = (last.get("passed") is True and _number(last_score) and _number(target_score)
                    and 0 < target_score <= last_score / 1.25)
    pack_reserve = min(reserve, 2) if strong_clear else reserve
    pack_budget = max(0, cash - pack_reserve)
    cost, spent = shop.get("reroll_cost"), shop.get("reroll_spent")
    can_roll = market.valid_id(shop.get("generation")) and market.price(cost) and market.price(spent)
    free_roll = can_roll and cost == 0 and spent == 0
    # Keep enough to buy from the refreshed shelf, even when the pack reserve
    # is lower after a strong clear.
    growth_roll = can_roll and market.refresh_growth(view, cost, reserve)
    paid_roll = (can_roll and 0 < cost <= 10 and cost + spent <= min(16, (cash + spent) // 3)
                 and cash - cost >= reserve + 8 and not market.maintain_interest(view, cost)) or growth_roll
    coin_weight = .18 + 1 / max(1, pack_budget)
    roll_value = (max(0., 2.5 + .8 * growth_roll - coin_weight * cost - market.spending_score_cost(view, cost))
                  if paid_roll else 0.)
    for i, pack in enumerate(shop.get("packs") or []):
        if not (room or can_replace) or not market.supported_pack(pack):
            continue
        p = pack["price"]
        if p > pack_budget or (p and free_roll):
            continue
        count, picks = market.STRATEGY_PACKS[pack["content"]]
        if not room and count == 2 and old[1] >= 1. and market.maintain_interest(view, p):
            continue
        # The extra candidates improve the first pick. Extra selection capacity
        # earns a smaller premium because a second worthwhile card is uncertain.
        value = .4 + count + .8 * (picks - 1) + .6 * room - coin_weight * p - market.spending_score_cost(view, p)
        if value <= roll_value:
            continue
        name = (pack.get("rules") or {}).get("name") or "策略包"
        reason = f"{name}报价{p}金币，可看{count}张候选，最多可选{picks}张。"
        if not room:
            reason += "看到明确提升后再卖旧牌。"
        plans.append((value, _choose(view, "buy_pack", reason, i)))
    if plans:
        value, plan = max(plans, key=lambda plan: plan[0])
        if value > 0:
            return plan
    if free_roll:
        growth = any(c.get("card") == "WelcomeBack" for c in rack or [])
        reason = "免费查看新货架，并让欢迎您再来永久增加0.3倍率。" if growth else "当前首次刷新报价为零，重新查看货架。"
        return _choose(view, "reroll", reason, shop["generation"], 0)
    if paid_roll and roll_value > 0:
        reason = (f"花{cost}金币看新货架，欢迎您再来永久增加0.3倍率，刷新后还剩{cash - cost}金币。"
                  if growth_roll else f"当前货架无合适补强，花{cost}金币刷新，保留购买预算。")
        return _choose(view, "reroll", reason, shop["generation"], cost)
    exit_shop = _choose(view, "skip_shop", "当前报价中没有合适的补强，保留金币并离开商店。")
    return _with_rack_advice(_reorder(view, "entry"), exit_shop, config)


def _pack(view):
    pack = view["pack"]
    rows = pack.get("candidates") or []
    supported = market.supported_pack_choices(pack.get("config"), pack.get("picks_left"), len(rows))
    def keep_rack(reason):
        if (pack.get("open") is True and supported and len({c.get("id") for c in rows}) == len(rows)
                and all(market.valid_id(c.get("id")) and c.get("card") for c in rows)
                and "pack_skip" in view.get("capabilities", ()) and market.valid_id(pack.get("id"))):
            return _choose(view, "pack_skip", reason + " 跳过当前策略包。")
        return _result("manual", reason)
    if pack.get("open") is False and "open_pack_ui" in view.get("capabilities", ()):
        return _choose(view, "open_pack_ui", "界面已显示打开卡包按钮，先打开再读候选。")
    if pack.get("open") is not True and view["information"].get("pack_contents_visible") is not True:
        return _result("manual", "卡包待选，等待已打开卡包的候选画面。")
    if not isinstance(pack.get("candidates"), list) or not pack["candidates"]:
        return _result("manual", "卡包待选，当前未取得候选列表。请显示候选后选牌。")
    if pack.get("picks_left") != 1 and not supported:
        return _result("manual", "当前包的选择额度尚未核实，请完成本包选择。")
    candidates = [c for c in pack["candidates"] if type(c.get("index")) is int and c["index"] >= 0]
    if not candidates:
        return _result("wait", "等待带真实下标的包内候选。")
    board = view["board"]
    rack = board.get("jokers")
    room = market.room_for(board)

    def free_pick(candidate):
        return candidate.get("kind") == "策略" and market.free_slotless_pick({**candidate, "price": 0}, view)

    def pack_rank(candidate):
        chips = PACK_CHIP_CARDS.get(str(candidate.get("card")).casefold())
        immediate_chips = chips[1] if room and chips and candidate.get("effects") == [] else 0
        value = market.joker_value(candidate, view) if candidate.get("kind") == "策略" or chips else 0.
        if free_pick(candidate):
            value += .75
        return value, immediate_chips, _roster_score(candidate), -candidate["index"]

    if not room:
        free = [c for c in candidates if market.room_for(board, c) and (free_pick(c) or pack_rank(c)[0] > 0)]
        old = market.weakest_sale(view)
        can_sell = ({"pack_take", "sell_joker"}.issubset(view.get("capabilities", ()))
                    and pack.get("open") is True and supported
                    and market.valid_id(view["shop"].get("generation")) and market.valid_id(pack.get("id")))
        if can_sell and (not free or pack.get("picks_left") == 1):
            exchanges = [(swap, c) for c in candidates if c.get("kind") == "策略"
                         and market.valid_id(c.get("id")) and c.get("card")
                         and not any(h.get("card") == c["card"] for h in rack or [])
                         and (swap := market.one_punch_exchange(c, view))]
            if exchanges:
                (held, gain, reason), best = max(exchanges, key=lambda item: item[0][1])
                regular_gain = max((gain for c in candidates if old and c.get("kind") == "策略"
                                    and not any(h.get("card") == c.get("card") for h in rack or [])
                                    and (gain := market.replacement_gain(c, old, view)) is not None), default=0.)
                if gain > max(regular_gain, max((pack_rank(c)[0] for c in free), default=0.)):
                    reason = f"用包内{best.get('name') or best['card']}替换。{reason}"
                    return _replacement(view, held, dict(kind="pack_candidate", id=best["id"], card=best["card"],
                                                         price=0, pack_id=pack["id"]), reason)
        if free:
            candidates_to_take = free
        elif old and can_sell:
            upgrades = [(gain,c) for c in candidates
                        if market.valid_id(c.get("id")) and c.get("card")
                        and not any(h.get("card") == c["card"] for h in rack or [])
                        and (gain := market.replacement_gain(c, old, view)) is not None]
            if not upgrades:
                return keep_rack("当前包内没有足以替换旧牌的目标，保留策略栏。")
            gain, best = max(upgrades, key=lambda item: item[0])
            value = old[1] + gain
            held = old[0]
            reason = (f"已见包内候选{best.get('name') or best['card']}，其相对估值{value:.1f}高于"
                      f"{held.get('name') or held['card']}的{old[1]:.1f}，按实报售价{held['sell_price']}腾位。")
            return _replacement(view, held, dict(kind="pack_candidate", id=best["id"], card=best["card"],
                                                 price=0, pack_id=pack["id"]), reason)
        else:
            return keep_rack("策略栏已满，缺少可出售实例的报价或免占位候选，保留策略栏。")
    else:
        candidates_to_take = candidates
    c = max(candidates_to_take, key=pack_rank)
    profile = PACK_CHIP_CARDS.get(str(c.get("card")).casefold())
    name = c.get("name") or (profile[0] if profile else c.get("card"))
    options = "，".join(f"{item['index'] + 1}「{item.get('name') or item.get('card') or '?'}」"
                       f" · {pack_effect_text(item)}" for item in candidates)
    if max(pack_rank(c)[:2]) <= 0:
        return keep_rack(f"本包候选为{options}。现有阵容没有可确认的收益，保留策略栏。")
    reason = f"选择候选{c['index'] + 1}「{name}」。本包候选为{options}。"
    if free_pick(c):
        reason += "负像免占策略槽，本包选取已经付费。"
    if profile:
        reason += f"{name}{profile[2]}。"
    if room and profile == PACK_CHIP_CARDS["pickyselection"] and any(
            str(other.get("card")).casefold() == "icecream" and other.get("effects") == [] for other in candidates):
        reason += "另一候选冰淇淋起始为120底分，每次结算后减少10。有空槽时基线优先稳定底分。"
    if "pack_take" not in view.get("capabilities", ()) and pack.get("selection_reason"):
        reason += " " + pack["selection_reason"]
    decision = _choose(view, "pack_take", reason, c["index"])
    decision["target_candidate"] = {"id": c.get("id"), "card": c.get("card"), "index": c["index"]}
    return decision


def recommend(view: dict, *, config: dict | None = None) -> dict:
    """Return one revision-bound action, a manual suggestion, or a wait reason."""
    cfg = DEFAULTS | (config or {})
    toggles = ("first_discard", "harvest_after_target", "play_opening_small_blind", "trial_opening_holographic",
               "lookahead_tactics", "defer_manual_rack")
    if (set(cfg) != set(DEFAULTS) or any(type(cfg[k]) is not bool for k in toggles)
            or not all(_number(cfg[k]) and cfg[k] >= 0 for k in ("cash_reserve", "skip_margin"))):
        raise ValueError("无效的黑羽基线参数")
    identity = view.get("identity") or {}
    setup, error = _setup(view)
    phase = identity.get("phase")
    if identity.get("read_status") not in (None, "ok", "empty_hand"):
        result = _result("wait", "本次读取没有返回可用局面。")
    elif error:
        result = _result("wait", error)
    elif type(identity.get("revision")) is not int or identity["revision"] < 0:
        result = _result("wait", "需要有效的观测修订号。")
    elif (view.get("pack") or {}).get("pending") is True:
        result = _pack(view)
    elif phase in (1, 5):
        result = _route(view, cfg)
        if (result.get("action") or {}).get("op") == "start":
            result = _with_rack_advice(_reorder(view, "entry"), result, cfg)
    elif phase == 2:
        from n10_opening import estimate_small_blind
        board = view["board"]
        opening = estimate_small_blind(view) if cfg["lookahead_tactics"] and board.get("settlement_preview") is None else None
        result = _protect_settlement(view, _playing(view, cfg, opening_estimate=opening))
        if opening is not None:
            result["opening_score_forecast"] = {"source": "starter_board_model", "estimated_settlement": opening,
                                                "booked": board.get("blind_score"), "target": board.get("target")}
            if ((result.get("action") or {}).get("op") == "settle" and "小关模型估计" not in result["reason"]):
                result["reason"] = f"小关模型估计本次{opening}分。" + result["reason"]
    elif phase == 8 and (view["level"].get("last_result") or {}).get("passed") is True:
        result = _result("wait", "本次结算已达标，等胜利页显示「继续」。",
                         suggestion={"op": "open_shop", "arguments": []})
    elif phase == 3:
        result = _choose(view, "open_shop", "本关已完成，进入商店。")
    elif phase == 7 and (view["level"].get("last_result") or {}).get("passed") is False:
        result = _choose(view, "new_run", "本局未达标，从失败页的「新的一局」重新开始。")
    elif phase == 8 and view["board"].get("plays") == 0 and (view["level"].get("last_result") or {}).get("passed") is False:
        result = _result("wait", "结算机会已用完，等待本关结算结束。",
                         suggestion={"op": "new_run", "arguments": []})
    elif phase == 4:
        result = _shop(view, cfg)
    else:
        result = _result("wait", f"当前阶段{phase}没有待处理决策。")
    version = FIRST_SHOP_POLICY_VERSION if cfg["play_opening_small_blind"] else POLICY_VERSION
    if cfg["lookahead_tactics"]:
        version += "_lookahead_v29"
    return dict(result, policy_version=version, identity_source=setup)
