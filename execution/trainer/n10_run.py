"""Run the Black Feather baseline against exported observations and business receipts."""
from collections import Counter
from datetime import datetime, timezone
import json
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
import os
from time import monotonic
from uuid import NAMESPACE_URL, uuid4, uuid5

import scene_view
from n10_market import STRATEGY_PACKS, supported_pack_choices
from n10_preview import comparison, read_visible_preview, record_preview, settlement_overflow_risk
from strategy_contract import BOARD_REARRANGEMENTS, action_request, decision_input, write_request


def policy_view(artifact, tables, use_draw_order, *, declared=False):
    view = decision_input(artifact, tables, use_draw_order=use_draw_order,
                          declared_flow_id="EndlessN10" if declared else None)
    ident = view["identity"]
    ident["component_ref"] = [artifact.get("candidate_index"), artifact.get("candidate_serial")]
    state = artifact.get("state") or {}
    view["citypaver_traffic"] = state.get("citypaver_traffic_version") == 1
    view["board"]["effects_used"] = (state.get("BlindActions") or {}).get("EffectCardsUsedSinceSettlement")
    view["level"]["cleared"] = state.get("TotalBlindsCleared")
    last = state.get("LastResult") or {}
    view["level"]["last_multiplier"] = last.get("Mult")
    if declared:
        view["declared_setup"] = {"character": "Character_02", "difficulty": 10}
    if ident["phase"] == 2:
        record_preview(view)
    return view


def skip_widget(catalog, view):
    """Return the one enabled blind-specific skip widget in this SDK scan."""
    blind = view["level"].get("blind_type")
    if (view["identity"].get("phase") not in (1, 5) or type(blind) is not int
            or blind not in (0, 1) or view["legal"].get("CanSkipCurrentBlind") is not True):
        raise ValueError("本关阶段、关型或跳关资格不符")
    if catalog.get("source") != "anomaly.nte.ui-buttons" or not catalog.get("frame"):
        raise ValueError("跳关控件扫描没有有效来源或帧号")
    owner = ("SmallBlindCard", "BigBlindCard")[blind]
    choices = [c for c in catalog.get("controls", []) if c.get("category") == 1
               and not c.get("reasons") and not c.get("land") and c.get("owner") == owner
               and c.get("name") in ("Button_Skip", "Button_SkipBlind")
               and c.get("text", "").strip() in ("", "跳过", "跳关", "跳过本关", "跳过关卡", "Skip", "Skip Blind")
               and c.get("key")]
    if len(choices) != 1:
        raise ValueError(f"{owner}可点击的跳关按钮有{len(choices)}个，本次未点击")
    return choices[0]


def same_observation(a, b):
    return all(a.get(k) == b.get(k) for k in ("host", "ticket", "revision", "run_id", "component_ref"))


class ObservationChanged(ValueError):
    """A newer observation invalidated a decision before it could be sent."""


def observation_scope(identity):
    component = identity.get("component_ref") or ()
    if (not identity.get("host") or len(component) != 2
            or not all(type(part) is int for part in component)):
        return None
    return identity["host"], identity.get("run_id"), tuple(component)


def wait_for_changed_state(before, refresh, stop, *, allow_same_revision=False):
    """Wait for two matching reads in the original run before making a new decision."""
    first = before["identity"]
    scope, minimum = observation_scope(first), first.get("revision")
    if scope is None or type(minimum) is not int or first.get("phase") == 7:
        return None
    stable = None
    for delay in (.2, .35, .5, .75, 1, 1.25, 1.5):
        if stop.wait(delay):
            return None
        view = refresh()
        current, level = view["identity"], view["level"]
        current_scope = observation_scope(current)
        revision, phase = current.get("revision"), current.get("phase")
        if current_scope is not None and current_scope != scope:
            return None
        if (type(revision) is int and revision < minimum) or phase == 7:
            return None
        if (current_scope is None or type(revision) is not int or (revision == minimum and not allow_same_revision)
                or phase not in (1, 2, 3, 4, 5) or current.get("read_status") not in ("ok", "empty_hand")):
            stable = None
            continue
        stamp = revision, phase, level.get("act"), level.get("floor"), level.get("blind_type")
        if stamp == stable:
            return view
        stable = stamp
    return None


def can_reconcile_receipt(receipt):
    # These statuses acknowledge disposition. A pending or missing receipt
    # can still produce an action, so a newer board alone is not enough.
    return receipt.get("status") in ("confirmed", "pack_done", "ui_click_completed")


def wait_for_reward(view, refresh, stop, report):
    """The cleared state can arrive before its Continue button is drawn."""
    origin = view
    for delay in (.35, .65, 1, 1.5) + (2,) * 6:
        if stop.wait(delay):
            raise InterruptedError("已停止等待奖励页")
        previous = view["identity"]
        view = refresh()
        first, current = origin["identity"], view["identity"]
        if (not first.get("host")
                or any(first.get(k) != current.get(k) for k in ("host", "component_ref", "run_id"))
                or type(current.get("revision")) is not int or current["revision"] < previous["revision"]
                or any(origin["level"].get(k) != view["level"].get(k) for k in ("act", "floor", "blind_type"))):
            raise ObservationChanged("等待奖励页时局面已切换，请重新读取")
        report(view)
        phase = current.get("phase")
        if phase == previous.get("phase") == 8 and (view["level"].get("last_result") or {}).get("passed") is True:
            continue
        if phase == 4 and view["shop"].get("ready") is True:
            return view
        if phase == 3 and "open_shop" in view["capabilities"]:
            return view
        if phase not in (3, 4):
            raise ObservationChanged("等待继续按钮时已离开奖励页和商店")
    return view


def _card_effects(row):
    if isinstance(row, dict):
        return row.get("effects", row.get("AttachEffects"))


def _building_purchase(pre, post, offer, args):
    """Confirm the shelf quote, permanent instance and actual wallet booking."""
    uid, card, quote = offer["id"], offer.get("card"), offer.get("price")
    result = dict(expected_instance=uid, expected_card=card, quoted_price=quote)
    if (type(quote) is not int or quote < 0 or not card
            or type(offer.get("name_id")) is not int or type(offer.get("number")) is not int
            or list(map(str, args[1:])) != [str(offer["name_id"]), str(offer["number"]), str(quote)]):
        return {**result, "reason": "building_quote_mismatch"}
    for board in (pre, post):
        if board.get("observed", {}).get("permanent_deck") is not True or not isinstance(board.get("permanent_deck"), list):
            return {**result, "reason": "permanent_deck_unavailable"}
    old = [c for c in pre["permanent_deck"] if c.get("id") == uid]
    gained = [c for c in post["permanent_deck"] if c.get("id") == uid]
    if old or len(gained) != 1 or gained[0].get("card") != card or gained[0].get("kind") != "建筑":
        return {**result, "reason": "building_not_added_to_permanent_deck"}
    before_cash, after_cash = pre.get("money"), post.get("money")
    if type(before_cash) is not int or type(after_cash) is not int:
        return {**result, "reason": "purchase_wallet_unavailable"}
    delta = after_cash - before_cash
    result["wallet_delta"] = delta
    if delta != -quote:
        # DT_JokerCards.Consumerism directly rebates one coin on a shelf purchase.
        rack = pre.get("jokers") or []
        sources = []
        if pre.get("observed", {}).get("jokers") is True:
            for i, joker in enumerate(rack):
                target = i
                if joker.get("copy_mode") == "Leftmost":
                    target = 0
                elif joker.get("copy_mode") == "RightAdjacent":
                    target = i + 1
                if (target < len(rack) and str(rack[target].get("card")).casefold() == "consumerism"
                        and (target == i or rack[target].get("can_copy") is True)):
                    sources.append(joker.get("id"))
        if not sources or delta + quote != len(sources):
            return {**result, "reason": "purchase_cash_mismatch"}
        result.update(purchase_rebate=delta+quote, rebate_sources=sources)
    return {**result, "status": "observed"}


def action_outcome(before, after, action):
    """Fields that changed as expected. A transport receipt alone earns no reward."""
    b, a = before["identity"], after["identity"]
    result = {"status": "unverified", "before_revision": b.get("revision"),
              "after_revision": a.get("revision")}
    if action["op"] == "new_run":
        # A new session is allowed to reset its component, run ID and revision.
        if (b.get("host") and b["host"] == a.get("host") and b.get("phase") == 7
                and before.get("restart_ui") and a.get("phase") in (1, 2, 5)
                and after["level"].get("act") == 1 and after["level"].get("blind_type") == 0
                and (after["board"].get("blind_score") == 0 or (after["level"].get("last_result") or {}).get("after") == 0)):
            result["status"] = "observed"
        return result
    if (not b.get("host") or b["host"] != a.get("host") or b.get("run_id") != a.get("run_id")
            or b.get("component_ref") != a.get("component_ref")
            or type(a.get("revision")) is not int or type(b.get("revision")) is not int
            or a["revision"] < b["revision"]
            or (a["revision"] == b["revision"] and action["op"] != "open_pack_ui")):
        return result
    op, args = action["op"], action["arguments"]
    pre, post = before["board"], after["board"]
    old_level, level = before["level"], after["level"]
    old_role, role = before.get("black_feather", {}), after.get("black_feather", {})
    result["scope"] = "run_id" if b.get("run_id") else "host_observation_pair"
    def ids(board, key):
        return {r["id"] for r in board.get(key) or [] if isinstance(r, dict) and r.get("id")}
    def increased(x, y):
        return type(x) is int and type(y) is int and y > x
    def unchanged_int(x, y):
        return type(x) is int and x == y and type(y) is int
    def valid_hand(board):
        return (isinstance(board.get("hand"), list)
                and board.get("observed", {}).get("hand") is True)
    def gained_ids():
        gained = set()
        for key in ("hand", "jokers", "permanent_deck"):
            if (pre.get("observed", {}).get(key) is True and post.get("observed", {}).get(key) is True
                    and isinstance(pre.get(key), list) and isinstance(post.get(key), list)):
                gained.update(ids(post, key) - ids(pre, key))
        return gained
    old_hand, new_hand = ids(pre, "hand"), ids(post, "hand")
    removed = old_hand - new_hand
    verified = False
    if op in ("discard","place","play","play_all","settle") and (
            b.get("phase") != 2 or old_level.get("act") != level.get("act")
            or old_level.get("floor") != level.get("floor") or old_level.get("blind_type") != level.get("blind_type")):
        return result
    if op == "skip":
        old_type = old_level.get("blind_type")
        next_blind = (type(old_type) is int and old_type in (0, 1)
                    and level.get("blind_type") == old_type + 1
                    and b.get("phase") in (1, 5) and a.get("phase") in (1, 5)
                    and old_level.get("act") is not None and old_level["act"] == level.get("act"))
        if next_blind:
            if increased(old_level.get("skipped_blinds"), level.get("skipped_blinds")):
                verified = True
                result["skip_evidence"] = "skipped_blinds"
            # Some rewards appear immediately even while the skip counter stays at zero.
            prior, current = old_level.get("display_tag_instances"), level.get("display_tag_instances")
            tag = (old_level.get(("small_skip_tag", "big_skip_tag")[old_type]) or {}).get("id")
            if (tag and isinstance(prior, dict) and isinstance(current, dict)
                    and type(old_level.get("floor")) is int and level.get("floor") == old_level["floor"] + 1):
                gained = [uid for uid, kind in current.items() if uid not in prior and kind == tag]
                if gained:
                    verified = True
                    result.update(skip_evidence="new_display_tag", tag_id=tag, tag_instances=gained)
    elif op == "open_pack_ui":
        # Opening changes visible widgets; a new game revision is not required.
        verified = (before["pack"].get("open") is False and after["pack"].get("open") is True
                    and bool(before["pack"].get("id")) and before["pack"]["id"] == after["pack"].get("id"))
    elif op == "buy_pack":
        packs = before["shop"].get("packs") or []
        index = int(args[0])
        pack = after["pack"]
        verified = (0 <= index < len(packs) and before["pack"].get("pending") is False
                    and pack.get("pending") is True and bool(pack.get("id"))
                    and pack.get("config") == packs[index].get("content"))
    elif op == "buy_coupon":
        old_shop, new_shop = before["shop"], after["shop"]
        offers = old_shop.get("coupons") or []
        index = int(args[0])
        if (b.get("phase") == a.get("phase") == 4 and 0 <= index < len(offers)
                and all(isinstance(s.get("owned"), list) for s in (old_shop, new_shop))
                and old_shop.get("generation") and new_shop.get("generation")
                and all(old_level.get(k) == level.get(k) for k in ("act", "floor", "blind_type"))):
            coupon = offers[index]
            expected = coupon.get("content")
            owned_before = {r.get("id") for r in old_shop["owned"]}
            owned_after = {r.get("id") for r in new_shop["owned"]}
            p = coupon.get("price")
            old_cash, new_cash = old_shop.get("money"), new_shop.get("money")
            same_generation = old_shop["generation"] == new_shop["generation"]
            # Buying an extra shelf can advance the generation with the old goods still visible.
            added_shelf = (expected in ("CouponSlot", "CouponSlotPlus") and new_shop.get("ready") is True
                           and ids(old_shop, "offers") < ids(new_shop, "offers"))
            verified = ((same_generation or added_shelf) and bool(expected) and expected not in owned_before
                        and owned_after - owned_before == {expected}
                        and all(type(x) is int for x in (p, old_cash, new_cash)) and new_cash == old_cash - p)
            result.update(expected_coupon=expected, quoted_price=p, owned_added=sorted(owned_after - owned_before))
            if verified:
                result["wallet_delta"] = -p
    elif op == "start":
        verified = (b.get("phase") in (1, 5) and a.get("phase") == 2
                    and old_level.get("blind_type") is not None
                    and level.get("blind_type") == old_level["blind_type"])
    elif op == "finish":
        verified = b.get("phase") == 2 and a.get("phase") in (3, 4, 6) and (
            level.get("last_result") or {}).get("passed") is True
    elif op == "skip_shop":
        verified = b.get("phase") == 4 and a.get("phase") in (1, 5)
    elif op == "open_shop":
        verified = (b.get("phase") == 3 and (old_level.get("last_result") or {}).get("passed") is True
                    and a.get("phase") == 4 and after["shop"].get("ready") is True
                    and all(old_level.get(k) == level.get(k) for k in ("act", "floor", "blind_type")))
    elif op == "discard":
        verified = (a.get("phase") == 2 and valid_hand(pre) and valid_hand(post) and removed == set(args)
                    and increased(old_role.get("discards_used"), role.get("discards_used")))
        if verified:
            result.update(removed=sorted(removed), drawn=sorted(new_hand-old_hand))
            if len(args) == 1 and old_role.get("discards_used") == 0:
                uid = args[0]
                old = next((r for r in pre["hand"] if r.get("id") == uid), None)
                deck = role.get("permanent_deck") or []
                rows = [r for r in deck if r.get("id", r.get("InstanceID")) == uid]
                first, last = _card_effects(old), _card_effects(rows[0]) if len(rows) == 1 else None
                if isinstance(first, list) and isinstance(last, list):
                    result["first_discard"] = {"instance_id": uid, "before": first, "after": last,
                        "added": list((Counter(last) - Counter(first)).elements())}
    elif op == "place" and len(args) == 4:
        row = next((r for r in post.get("buildings") or [] if r.get("id") == args[0]), {})
        verified = (valid_hand(pre) and valid_hand(post) and args[0] in removed
                    and post.get("observed", {}).get("buildings") is True and row.get("GridX") == int(args[1])
                    and row.get("GridY") == int(args[2]) and row.get("rotated") is bool(int(args[3])))
    elif op == "move_joker":
        from n10_rack import rack_order
        if b.get("phase") != a.get("phase") or any(old_level.get(k) != level.get(k) for k in ("act", "floor", "blind_type")):
            return result
        moving, anchor, insert_after, *quoted = args
        try:
            old_order, actual = rack_order(before), rack_order(after)
        except ValueError:
            return result
        if old_order != quoted or moving not in quoted or anchor not in quoted or moving == anchor:
            return result
        expected = [uid for uid in quoted if uid != moving]
        expected.insert(expected.index(anchor) + int(insert_after), moving)
        verified = expected != old_order and actual == expected
        result.update(before_order=old_order, expected_order=expected, actual_order=actual)
    elif op in BOARD_REARRANGEMENTS:
        if (b.get("phase") != 2 or a.get("phase") != 2
                or any(old_level.get(k) != level.get(k) for k in ("act", "floor", "blind_type"))
                or any(p.get("observed", {}).get("buildings") is not True or p.get("geometry_known") is not True
                       for p in (pre, post))):
            return result
        def positions(board):
            return {r["id"]: (r.get("GridX"), r.get("GridY"), r.get("rotated"))
                    for r in board["buildings"]}
        old, actual = positions(pre), positions(post)
        uid = args[0]
        if uid not in old or type(old[uid][2]) is not bool:
            return result
        expected = old.copy()
        if op == "move_building":
            expected[uid] = (int(args[1]), int(args[2]), old[uid][2])
        elif op == "rotate_building":
            expected[uid] = (*old[uid][:2], not old[uid][2])
        else:
            other = args[3]
            if (other == uid or other not in old or type(old[other][2]) is not bool
                    or old[uid][:2] != (int(args[1]), int(args[2]))
                    or old[other][:2] != (int(args[4]), int(args[5]))):
                return result
            expected[uid] = (*old[other][:2], old[uid][2])
            expected[other] = (*old[uid][:2], old[other][2])
        verified = expected != old and actual == expected
        result.update(before_positions=old, after_positions=actual, expected_positions=expected)
    elif op in ("play", "play_all"):
        expected = set(args) if op == "play" else old_hand
        verified = (bool(expected) and valid_hand(pre) and valid_hand(post) and removed == expected
                    and unchanged_int(old_role.get("discards_used"), role.get("discards_used"))
                    and unchanged_int(old_role.get("settlements"), role.get("settlements"))
                    and increased(pre.get("effects_used"), post.get("effects_used")))
    elif op == "settle":
        verified = increased(old_role.get("settlements"), role.get("settlements"))
        if verified and old_level.get("act") == level.get("act") and old_level.get("floor") == level.get("floor"):
            if type(pre.get("blind_score")) is int and type(post.get("blind_score")) is int:
                actual = post["blind_score"] - pre["blind_score"]
                result["booked_score_delta"] = actual
                if actual >= 0 and (estimates := comparison(pre, actual)):
                    result["settlement_comparison"] = estimates
    elif op == "reroll":
        shop = after["shop"]
        verified = bool(shop.get("generation")) and shop["generation"] != before["shop"].get("generation") and a.get("phase") == 4
    elif op == "buy_card" and len(args) == 4:
        old_offers, new_offers = before["shop"].get("offers"), after["shop"].get("offers")
        if (b.get("phase") == a.get("phase") == 4 and isinstance(old_offers, list) and isinstance(new_offers, list)
                and before["shop"].get("generation") and before["shop"]["generation"] == after["shop"].get("generation")):
            bought = [r for r in old_offers if r.get("id") == args[0]]
            if len(bought) == 1 and args[0] not in {r.get("id") for r in new_offers}:
                if bought[0].get("kind") == "建筑":
                    return {**result, **_building_purchase(pre, post, bought[0], args)}
                verified = args[0] in gained_ids()
    elif op == "sell_joker" and len(args) == 2:
        uid, price = args[0], int(args[1])
        old_rack, new_rack = pre.get("jokers"), post.get("jokers")
        if (b.get("phase") == a.get("phase") == 4 and before["shop"].get("generation")
                and before["shop"]["generation"] == after["shop"].get("generation")
                and pre.get("observed", {}).get("jokers") is True and post.get("observed", {}).get("jokers") is True
                and isinstance(old_rack, list) and isinstance(new_rack, list)):
            old_ids, new_ids = ids(pre, "jokers"), ids(post, "jokers")
            sold = next((row for row in old_rack if row.get("id") == uid), {})
            cash, new_cash = pre.get("money"), post.get("money")
            if type(cash) is int and type(new_cash) is int:
                result.update(expected_instance=uid, quoted_price=price, cash_delta=new_cash-cash)
                verified = (sold.get("can_sell") is True and sold.get("sell_price") == price and uid in old_ids
                            and len(old_ids) == len(old_rack) and len(new_ids) == len(new_rack)
                            and new_ids == old_ids - {uid} and new_cash - cash == price)
    elif op == "pack_skip":
        old_pack, new_pack = before["pack"], after["pack"]
        verified = (b.get("phase") == a.get("phase") == 4 and old_pack.get("pending") is True
                    and old_pack.get("open") is True and old_pack.get("config") in STRATEGY_PACKS
                    and new_pack.get("pending") is False and new_pack.get("picks_left") == 0
                    and pre.get("observed", {}).get("jokers") is True and post.get("observed", {}).get("jokers") is True
                    and ids(pre, "jokers") == ids(post, "jokers"))
    elif op == "pack_take":
        old_pack = before.get("pack", {})
        candidates = old_pack.get("candidates") or []
        chosen = [r for r in candidates if str(r.get("index")) == str(args[0])] if len(args) == 1 else []
        new_pack = after.get("pack", {})
        picks = old_pack.get("picks_left")
        closed = new_pack.get("pending") is False and new_pack.get("picks_left") == 0
        continued = (type(picks) is int and picks > 1 and new_pack.get("pending") is True
                     and new_pack.get("picks_left") == picks - 1 and bool(old_pack.get("id"))
                     and all(old_pack.get(key) == new_pack.get(key) for key in ("config", "id")))
        if (len(chosen) == 1 and supported_pack_choices(old_pack.get("config"), picks, len(candidates))
                and _valid_pack_ids(candidates) and b.get("phase") == a.get("phase") == 4
                and old_pack.get("pending") is True):
            expected_id = chosen[0]["id"]
            result.update(expected_instance=expected_id, expected_card=chosen[0].get("card"))
            if ((closed or continued)
                    and pre.get("observed", {}).get("jokers") is True and post.get("observed", {}).get("jokers") is True
                    and isinstance(pre.get("jokers"), list) and isinstance(post.get("jokers"), list)):
                new_ids = ids(post, "jokers") - ids(pre, "jokers")
                candidate_ids = {r["id"] for r in candidates}
                received = [r for r in post["jokers"] if r.get("id") in new_ids and r["id"] in candidate_ids]
                result["received_candidates"] = [{"id": r["id"], "card": r.get("card")} for r in received]
                verified = (len(received) == 1 and received[0]["id"] == expected_id
                            and isinstance(chosen[0].get("card"), str) and chosen[0]["card"]
                            and isinstance(received[0].get("card"), str)
                            and received[0]["card"].casefold() == chosen[0]["card"].casefold())
                if received and not verified:
                    result["reason"] = "pack_candidate_mismatch"
    if verified and op in ("discard", "settle", "finish"):
        earning = action.get("income_source") in ("StreetShop", "Shiny", "Konbini")
        if earning:
            result["income_source"] = action["income_source"]
        before_cash, after_cash = pre.get("money"), post.get("money")
        if type(before_cash) is int and type(after_cash) is int:
            result["wallet_delta"] = after_cash - before_cash
            # The victory transition can book rewards and interest in the same revision.
            result["wallet_scope"] = "in_blind" if a.get("phase") == 2 else "includes_blind_transition"
            if earning and a.get("phase") == 2 and after_cash <= before_cash:
                result["reason"] = "income_not_observed"
                verified = False
        elif earning:
            result["reason"] = "income_wallet_unavailable"
            verified = False
    if verified:
        result["status"] = "observed"
    return result


def fresh_artifact(channel, stop, *, candidate=None):
    from hand_inspect import read_candidate_ids
    reply = read_candidate_ids(channel, stop, candidate=candidate)
    ticket = reply["ticket"]
    artifact = json.loads((channel / "hand" / (ticket + ".json")).read_bytes())
    if artifact.get("host") != channel.name or artifact.get("ticket") != ticket:
        raise ValueError("采样回执和局面不属于同一宿主票号")
    return artifact


def _controls(channel, stop):
    from hand_inspect import host_request
    scan = host_request(channel, stop, "scan")
    if scan.get("status") != "catalog_saved":
        raise ValueError("宿主未返回可用的界面控件目录")
    catalog = json.loads((channel / (scan["ticket"] + ".catalog.json")).read_bytes())
    if catalog.get("source") != "anomaly.nte.ui-buttons" or not catalog.get("frame"):
        raise ValueError("控件目录来源或帧号无效")
    return catalog


def pack_controls(catalog):
    active = [c for c in catalog.get("controls", []) if c.get("name")
              and c.get("category") == 1 and not c.get("reasons") and not c.get("land")]
    prefix = "BPUI_BalatroLikePackChoiceItem_C_"
    choices = [c["name"] for c in active if c["name"].startswith(prefix)]
    scoped = [c for c in active if c.get("owner") == "ShopChooseCard" and c.get("key")
              and c.get("window", "").startswith("BPUI_BalatroLikeShopMain_C_")]
    openers = [c for c in scoped if c["name"] == "Button_OpenPack"]
    if not openers:
        # A newer Anomaly build may rename the owner or the container window.
        # A unique Button_OpenPack in the activity is still the opener.
        openers = [c for c in active if c["name"] == "Button_OpenPack" and c.get("key")]
    confirms = [c for c in scoped if c["name"] == "Button_Confirm"]
    if not confirms:
        confirms = [c for c in active if c["name"] == "Button_Confirm" and c.get("key")]
    items = [c for c in scoped if c["name"].startswith(prefix)]
    if not items:
        loose = [c for c in active if c["name"].startswith(prefix) and c.get("key")]
        if len({c["window"] for c in loose}) == 1:
            items = loose
    return dict(choices=choices, items=items,
                opener=len(openers) == 1,
                confirm=len(confirms) == 1, confirm_button=confirms[0] if len(confirms) == 1 else None)


def _valid_pack_ids(candidates):
    ids = [r.get("id") for r in candidates]
    for uid in ids:
        if (not isinstance(uid, str) or len(uid) != 32 or uid == "0" * 32
                or any(c not in "0123456789abcdefABCDEF" for c in uid)):
            return False
    return bool(ids) and len({uid.lower() for uid in ids}) == len(ids)


def same_pending_pack(before, fresh, rows, target):
    """A provisional UI pick may advance the revision while leaving the same pack open."""
    old, current = before["identity"], fresh["identity"]
    pack, latest = before["pack"], fresh["pack"]
    if (current.get("phase") != 4 or not old.get("host")
            or any(current.get(k) != old.get(k) for k in ("host", "component_ref", "run_id"))
            or type(current.get("revision")) is not int or type(old.get("revision")) is not int
            or current["revision"] < old["revision"] or latest.get("pending") is not True
            or not pack.get("id") or latest.get("id") != pack["id"]
            or latest.get("config") != pack.get("config") or latest.get("picks_left") != pack.get("picks_left")):
        return False
    candidates = pack["candidates"]
    if not isinstance(rows, list) or len(rows) != len(candidates):
        return False
    for row, card in zip(rows, candidates):
        if (not isinstance(row, dict) or row.get("InstanceID") != card["id"]
                or str(row.get("CardID")).casefold() != str(card["card"]).casefold()
                or (target is None and row.get("bIsSelected") is not False)
                or (row.get("bIsSelected") is True and card["id"] != target)):
            return False
    return target is None or any(card["id"] == target for card in candidates)


def _named_pack_items(items, candidates):
    """Bind each actual widget label to one distinct candidate on the visible pack."""
    if len({c.get("window") for c in items}) != 1 or len(items) != len(candidates) or not _valid_pack_ids(candidates):
        return {}
    bound = {}
    for item in items:
        text = (item.get("text") or "").strip()
        for prefix in ("选择：", "选取：", "选择:", "选取:", "Select:"):
            if text.startswith(prefix):
                text = text[len(prefix):].strip()
                break
        matches = [r["id"] for r in candidates if text and any(
            isinstance(value, str) and text.casefold() == value.casefold()
            for value in (r.get("id"), r.get("card"), r.get("name")))]
        if len(matches) != 1 or matches[0] in bound:
            return {}
        bound[matches[0]] = item["key"]
    return bound if len(set(bound.values())) == len(bound) else {}


def _pack_location(channel, candidates, *, selected=False):
    from n10_pack_hover import hover_pack_ready
    from n10_pack_vision import pack_points
    from result_screen import visible_client
    pid = int(channel.name.split("-", 1)[0])
    image = visible_client(pid)
    if image is None:
        return {}
    titles = [row.get("name") for row in candidates]
    if not all(isinstance(name, str) and name.strip() for name in titles) or len(set(titles)) != len(titles):
        return {}
    if selected:
        if hover_pack_ready(image, selected=True):
            return dict(selection_route="hover_selected", client_size=image.size,
                        selection_evidence="one_selected_ring_and_active_confirm")
        return {}
    if hover_pack_ready(image):
        return dict(selection_route="hover_label", client_size=image.size,
                    selection_evidence="two_visible_unselected_icons")
    ids = {r["id"] for r in candidates}
    points = pack_points(image, candidates)
    if points and set(points) == ids:
        return dict(selection_route="visual_label", client_size=image.size, candidate_points=points)
    return {}


def click_visible(pid, stop, check, point_for_image, expected_point, expected_size):
    """Reidentify the same target on a fresh client image before a single ordinary click."""
    import ctypes
    from bridge_placement import bind_window
    # Match visible_client's physical pixel coordinates on scaled monitors.
    set_dpi = ctypes.WinDLL("user32").SetThreadDpiAwarenessContext
    set_dpi.argtypes = [ctypes.c_void_p]
    set_dpi.restype = ctypes.c_void_p
    previous = set_dpi(-4)
    try:
        window = bind_window(pid, stop, None)
        window.size = tuple(expected_size)
        point = point_for_image(window.capture())
        if point is None or max(abs(a - b) for a, b in zip(point, expected_point)) > 4:
            raise ValueError("当前画面已无法核对原先的按钮位置")
        check()
        window.move(point)
        window.click_hovered(point)
        return point
    finally:
        if previous:
            set_dpi(previous)


def restart_target(view, catalog):
    from result_screen import result_pair
    level = view["level"]
    last = level.get("last_result") or {}
    if (view["identity"].get("phase") != 7 or last.get("passed") is not False
            or type(last.get("after")) is not int or type(level.get("target")) is not int
            or last["after"] >= level["target"] or catalog.get("source") != "anomaly.nte.ui-buttons"
            or not catalog.get("frame")):
        return None
    buttons = catalog.get("controls") or []
    if any(c.get("category") == 1 and "pausemenu" in (str(c.get("owner"))+str(c.get("window"))).lower()
           for c in buttons):
        return None
    pair = result_pair(buttons)
    if pair and pair[0].get("key") and pair[1].get("key") and pair[0]["key"] != pair[1]["key"]:
        return pair[0]
    return None


def reward_target(view, catalog, pid):
    from n10_shop_ui import open_shop_control, reward_point
    from result_screen import result_pair, visible_client

    evidence = {"frame": catalog["frame"], "route": None}
    control = open_shop_control(view, catalog)
    if control is not None:
        return {**evidence, "route": "reward_widget", "widget": control["name"]}
    if (view["level"].get("last_result") or {}).get("passed") is not True:
        return evidence
    active = [c for c in catalog.get("controls", []) if c.get("category") == 1 and not c.get("reasons")]
    if result_pair(active) or any("pausemenu" in str(c.get("window", "")).lower()
                                 or "pausemenu" in str(c.get("owner", "")).lower() for c in active):
        return evidence
    image = visible_client(pid)
    point = reward_point(view, image) if image is not None else None
    if point is not None:
        return {**evidence, "route": "reward_screen", "point": list(point), "size": list(image.size)}
    return evidence


def _settlement_controls(catalog):
    from auto_play import read_frame
    page = read_frame(catalog)
    # A visible settlement result is normal progress, not a blocked control:
    # the run ends the blind and the next phase handles it. Only a real pause
    # (or the animation window) may hold actions back.
    if page["result_visible"]:
        return False, False
    if page["paused"]:
        return False, True
    def playing(control):
        return "balatrolikesceneform" in control.get("window", "").lower()
    if sum(playing(c) for c in page["buttons"].get("settle", [])) == 1:
        return True, False
    # The retail scene can expose image-only controls. Confirm the active
    # finish/settlement surface, then submit the separate native settle action.
    names = [c.get("name") for c in catalog["controls"]
             if playing(c) and c.get("category") == 1 and not c.get("reasons")]
    return names.count("Btn_FinishBlind") == names.count("Btn_PlaySelected") == 1, False


def _capture_score_preview(channel):
    from result_screen import visible_client

    image = visible_client(int(channel.name.split("-", 1)[0]))
    evidence = read_visible_preview(image) if image is not None else {"status": "client_not_visible"}
    return {**evidence, "captured_at": datetime.now(timezone.utc).isoformat()}


def live_view(channel, stop, artifact, tables, use_draw_order, *, harvest=False, bind_pending=None):
    view = policy_view(artifact, tables, use_draw_order, declared=True)
    board = view["board"]
    if view["identity"]["phase"] == 2 and not stop.is_set():
        record_preview(view, _capture_score_preview(channel))
    shiny = any(1 in (c.get("effects") or []) and (c.get("SettlementCountThisRound") or 0) > 0
                for c in board.get("buildings") or [])
    konbini = any(c.get("card") == "Konbini" for c in board.get("buildings") or [])
    hand = board.get("hand") or []
    limit = board.get("hand_limit")
    refill_slots = max(0, limit - len(hand)) if type(limit) is int else 0
    draws = (view["information"].get("draw_sequence") or [])[:refill_slots]
    refill = ((board.get("plays") or 0) > 1 and (board.get("discards") or 0) > 0
              and any(c.get("card") == "StreetShop" for c in hand + (board.get("buildings") or []) + draws))
    if ((harvest or shiny or konbini or refill) and view["identity"]["phase"] == 2 and view["legal"].get("CanFinishCurrentBlind") is True
            and type(board.get("plays")) is int and board["plays"] > 0):
        board["can_continue_settlement"], board["settlement_controls_blocked"] = _settlement_controls(_controls(channel, stop))
    if view["identity"]["phase"] == 3:
        view["reward_ui"] = reward_target(view, _controls(channel, stop), int(channel.name.split("-", 1)[0]))
        if view["reward_ui"]["route"]:
            view["capabilities"].append("open_shop")
    if view["identity"]["phase"] == 7:
        view["restart_ui"] = restart_target(view, _controls(channel, stop))
        if view["restart_ui"]:
            view["capabilities"].append("new_run")
    view["capabilities"].remove("pack_skip")
    if view["pack"].get("pending") is not True:
        return view
    view["capabilities"].remove("pack_take")
    catalog = _controls(channel, stop)
    controls = pack_controls(catalog)
    if controls["opener"] and not controls["choices"]:
        view["pack"]["open"] = False
        view["capabilities"].append("open_pack_ui")
    elif (view["pack"].get("config") in STRATEGY_PACKS
          and len(set(controls["choices"])) == len(controls["choices"]) == len(controls["items"])
          and len({c["window"] for c in controls["items"]}) == 1 and not controls["opener"]):
        visible = decision_input(artifact, tables, use_draw_order=use_draw_order, use_pack_contents=True)["pack"]
        candidates = visible.get("candidates") or []
        if len(candidates) == len(controls["items"]):
            pack = view["pack"]
            pack.update(open=True, candidates=candidates)
            view["information"]["pack_candidates_source"] = (
                "visible_two_choice_standard_joker_pack" if pack["config"] == "PackJokerStandard"
                else "visible_strategy_pack")
            if artifact["state"].get("pack_confirm_by_id_version") != 2:
                pack["selection_reason"] = "当前宿主尚未加载支持按实例选牌的采集器1.0.1。"
            elif (supported_pack_choices(pack["config"], pack.get("picks_left"), len(candidates))
                  and _valid_pack_ids(candidates) and _valid_pack_ids([pack])):
                pack["selection_route"] = "instance_id"
                view["capabilities"].extend(("pack_take", "pack_skip"))
            else:
                pack["selection_reason"] = "尚未取得有效的卡包ID、候选实例ID和选取额度。"
    if bind_pending and view["pack"].get("open") is not True:
        bind_pending(view, artifact, catalog, tables)
    return view


def dispatch(channel, view, action, *, use_skip_widget, stop, ticket, tables):
    from hand_inspect import host_request
    expected_identity = view["identity"]
    def check():
        path = scene_view.newest_artifact(channel)
        if path is None:
            raise ValueError("宿主没有局面")
        latest = policy_view(json.loads(path.read_bytes()), tables, False)["identity"]
        if not same_observation(latest, expected_identity) or latest["host"] != channel.name:
            raise ObservationChanged("局面已更新，请重新决策")
        if stop.is_set():
            raise InterruptedError("已停止")
    check()
    if action["op"] == "new_run":
        cat = _controls(channel, stop)
        target = restart_target(view, cat)
        original = view.get("restart_ui") or {}
        if not target or target["key"] != original.get("key") or target["window"] != original.get("window"):
            raise ValueError("失败页「新的一局」控件已变化")
        check()
        return host_request(channel, stop, "new_run", (cat["frame"], target["key"]), ticket)
    if action["op"] == "rotate_building":
        probe = collector_receipt(channel, view, uuid4().hex, "can_rotate_building", action["arguments"], stop)
        if probe.get("status") != "rotate_allowed":
            return {"ticket": ticket, "op": action["op"], "host": channel.name,
                    "status": "rotation_not_submitted", "preflight": probe}
        check()
        receipt = collector_receipt(channel, view, ticket, action["op"], action["arguments"], stop)
        return {**receipt, "preflight": probe}
    if action["op"] == "open_shop":
        from n10_shop_ui import submit_open_shop, reward_point
        cat = _controls(channel, stop)
        pid = int(channel.name.split("-", 1)[0])
        target = reward_target(view, cat, pid)
        if target["route"] == "reward_widget":
            return submit_open_shop(view, cat, check, lambda op, selector: host_request(channel, stop, op, selector, ticket))
        if target["route"] != "reward_screen":
            raise ValueError("当前窗口未能再次核对奖励页的继续按钮")
        click_visible(pid, stop, check, lambda image: reward_point(view, image), target["point"], target["size"])
        return {"op": "open_shop", "ticket": ticket, "status": "click_sent", **target}
    if action["op"] == "skip" and use_skip_widget:
        cat = _controls(channel, stop)
        control = skip_widget(cat, view)
        check()
        receipt = host_request(channel, stop, "route_skip", (cat["frame"], control["key"]), ticket)
        return {**receipt, "route": "blind_widget", "widget": control["name"], "owner": control["owner"]}
    if action["op"] in ("open_pack_ui", "pack_take", "pack_skip"):
        catalog = _controls(channel, stop)
        controls = pack_controls(catalog)
        if action["op"] == "open_pack_ui":
            if not controls["opener"] or controls["choices"]:
                raise ValueError("开包按钮或当前卡包已变化")
            check()
            return collector_receipt(channel, view, ticket, "click_nth", ["Button_OpenPack", 0], stop)
        pack = view["pack"]
        candidates = pack.get("candidates") or []
        args = action.get("arguments") or []
        chosen = [r for r in candidates if len(args) == 1 and str(r.get("index")) == str(args[0])]
        items = controls["items"]
        route = pack.get("selection_route")
        count = len(candidates)
        supported = supported_pack_choices(pack.get("config"), pack.get("picks_left"), count)
        inner_pair = (pack.get("bridge_cards") is True and count == 2 and pack.get("picks_left") == 1
                      and all(c.get("kind") == "策略" for c in candidates))
        if action["op"] == "pack_skip":
            # Super packs can leave Confirm visible after the first pick.
            # The fresh candidate flags below establish whether a pick is pending.
            if (route != "instance_id" or "pack_skip" not in view["capabilities"] or args or controls["opener"]
                    or len(items) != count or not supported or not _valid_pack_ids(candidates)):
                raise ValueError("当前包尚未核对或已经选中候选，保留当前选择")
            artifact = fresh_artifact(channel, stop)
            fresh = policy_view(artifact, tables, False)
            if (artifact["state"].get("pack_confirm_by_id_version") != 2
                    or not same_pending_pack(view, fresh, artifact["state"].get("PendingPackCards"), None)):
                raise ValueError("本包候选已变化，未跳过卡包")
            expected_identity = fresh["identity"]
            check()
            ack = collector_receipt(channel, fresh, ticket, "pack_confirm_by_id", [pack["id"]], stop)
            return {**ack, "route": route, "expected_pack": pack["id"]}
        resumed = route == "hover_selected"
        if (pack.get("pending") is not True or pack.get("open") is not True or not (supported or inner_pair)
                or len(chosen) != 1 or not _valid_pack_ids(candidates)
                or len(items) != count or len(controls["choices"]) != count or controls["opener"]
                or (route != "instance_id" and pack.get("config") != "PackJokerStandard" and not inner_pair)
                or (route != "instance_id" and controls["confirm"] != resumed)
                or len({c["window"] for c in items}) != 1 or len({c["key"] for c in items}) != count):
            raise ValueError("卡包、可见候选或选中状态发生变化")
        uid = chosen[0]["id"]
        if route == "instance_id":
            artifact = fresh_artifact(channel, stop)
            fresh = policy_view(artifact, tables, False)
            state = artifact["state"]
            if (state.get("pack_confirm_by_id_version") != 2 or not _valid_pack_ids([pack])
                    or not same_pending_pack(view, fresh, state.get("PendingPackCards"), uid)):
                raise ValueError("本包或目标实例已经变化，未提交选牌")
            expected_identity = fresh["identity"]
            check()
            receipt = collector_receipt(channel, fresh, ticket, "pack_confirm_by_id", [pack["id"], uid], stop)
            return {**receipt, "route": route, "expected_pack": pack["id"],
                    "expected_instance": uid, "expected_card": chosen[0]["card"]}
        if route == "widget_label":
            bound = _named_pack_items(items, candidates)
            if not bound or bound != pack.get("candidate_keys"):
                raise ValueError("控件牌名与决策时的候选实例不符")
            check()
            pick = host_request(channel, stop, "choose_card", (catalog["frame"], bound[uid]), ticket)
            if pick.get("status") != "ui_click_completed":
                return {**pick, "status": "selection_unverified", "expected_instance": uid}
        elif route in ("visual_label", "hover_label", "hover_selected"):
            from n10_pack_vision import pack_points, selected_pack_id
            from result_screen import visible_client
            pid = int(channel.name.split("-", 1)[0])
            size = tuple(pack.get("client_size") or ())
            if len(size) != 2:
                raise ValueError("画面中的卡包候选尚未按名称重新核对")
            if route in ("hover_label", "hover_selected"):
                from n10_pack_hover import hover_pack_points, hover_pack_target
                binding = hover_pack_points(pid, stop, candidates, uid, selected=resumed)
                required_ids = {uid} if resumed else {r["id"] for r in candidates}
                if tuple(binding["size"]) != size or set(binding["points"]) != required_ids:
                    raise ValueError("悬停时卡包候选或窗口尺寸已变化")
                expected = binding["points"][uid]
                def target_point(image):
                    return hover_pack_target(image, binding, uid, stop=stop)
                def selected_target(image):
                    return hover_pack_target(image, binding, uid, selected=True) is not None
            else:
                expected = (pack.get("candidate_points") or {}).get(uid)
                if not expected:
                    raise ValueError("决策时没有该实例的画面位置")
                def target_point(image):
                    return (pack_points(image, candidates) or {}).get(uid)
                def selected_target(image):
                    return selected_pack_id(image, candidates) == uid
            if resumed:
                pick = {"status": "already_selected", "point": expected}
            else:
                point = click_visible(pid, stop, check, target_point, expected, size)
                pick = {"status": "click_sent", "point": point}
        else:
            raise ValueError("当前候选没有可核对的牌名按钮或视觉位置")
        selected = {"op": "pack_take", "status": "selection_unverified", "pick": pick,
                    "expected_instance": uid, "expected_card": chosen[0].get("card"), "route": route}
        if route in ("hover_label", "hover_selected"):
            selected["tooltip_observations"] = binding.get("tooltip_observations")
        item_keys = {c["key"] for c in items}
        for delay in (.15, .35, .65):
            if stop.wait(delay):
                break
            current = _controls(channel, stop)
            controls = pack_controls(current)
            confirm = controls["confirm_button"]
            if {c["key"] for c in controls["items"]} != item_keys or controls["opener"]:
                selected["reason"] = "候选控件已变化"
                break
            if not confirm:
                selected["reason"] = "确认按钮尚未启用"
                continue
            if confirm["window"] != items[0]["window"]:
                selected["reason"] = "确认按钮所属窗口已变化"
                break
            if route in ("visual_label", "hover_label", "hover_selected"):
                frame = visible_client(pid)
                if frame is None or not selected_target(frame):
                    selected["reason"] = "未同时核对到1/1和目标位置的唯一选中环"
                    continue
            elif _named_pack_items(controls["items"], candidates) != bound:
                break
            if route in ("widget_label", "visual_label", "hover_label", "hover_selected"):
                # UI buttons can be reused by another pack. Verify the business
                # identity again after the provisional selection, before claiming.
                artifact = fresh_artifact(channel, stop)
                fresh = policy_view(artifact, tables, False)
                current_cards = (artifact.get("state") or {}).get("PendingPackCards")
                if not same_pending_pack(view, fresh, current_cards, uid):
                    raise ValueError("选中后卡包、候选实例或修订已变化，本次未点确认")
                expected_identity = fresh["identity"]
                if route != "widget_label":
                    frame = visible_client(pid)
                    if frame is None or not selected_target(frame):
                        selected["reason"] = "提交前选中画面已变化"
                        return selected
                current = _controls(channel, stop)
                controls = pack_controls(current)
                latest_confirm = controls["confirm_button"]
                if (not latest_confirm or latest_confirm["key"] != confirm["key"]
                        or latest_confirm["window"] != confirm["window"] or controls["opener"]
                        or {c["key"] for c in controls["items"]} != item_keys
                        or (route == "widget_label" and _named_pack_items(controls["items"], candidates) != bound)):
                    selected["reason"] = "提交前确认按钮或候选已变化"
                    return selected
            check()
            selected.pop("reason", None)
            ack = host_request(channel, stop, "pack_done", (current["frame"], confirm["key"]), uuid4().hex)
            return {**selected, "status": "ui_click_completed" if ack.get("status") == "ui_click_completed"
                    else "confirmation_unverified", "confirm": ack}
        return selected
    return collector_receipt(channel, view, ticket, action["op"], action["arguments"], stop)


def collector_receipt(channel, view, ticket, op, args, stop):
    folder = channel / "hand"
    write_request(folder, ticket, action_request(view, op, *args))
    deadline = monotonic() + 8
    path = folder / (ticket + ".action.json")
    while monotonic() < deadline:
        if path.is_file():
            try:
                receipt = json.loads(path.read_bytes())
            except ValueError:
                pass
            else:
                if (receipt.get("ticket") != ticket or receipt.get("op") != op
                        or receipt.get("host") != channel.name or receipt.get("source") != "research.balatro-hand"):
                    raise ValueError("动作回执与请求不符")
                return receipt
        if stop.wait(.08):
            break
    raise TimeoutError("动作已提交，尚未取得匹配回执")


def reserve_replacement(path, ticket, view, decision):
    target = decision.get("replacement_target")
    if not isinstance(target, dict) or not target.get("id") or not target.get("generation"):
        raise ValueError("卖牌前没有锁定具体的替换目标和商店代次")
    # Publish one complete intent before issuing the sale. This also survives
    # a one-step run, trainer restart, or cancellation before its receipt.
    intent = {"ticket": ticket, "target": target, "sale": decision["action"], "before": view}
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(json.dumps(intent, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    try:
        if os.name == "nt":
            temp.rename(path)  # Windows rename refuses an existing reservation.
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def pending_replacement(path, channel, view, submit):
    if not path.exists():
        return None
    from n10_market import reserved_purchase
    intent = json.loads(path.read_bytes())
    old = intent["before"]
    target = intent["target"]
    def hold(reason):
        return dict(action=None, status="wait", reason=reason, suggestion=None)
    if (view["identity"]["phase"] != 4 or any(view["identity"].get(k) != old["identity"].get(k)
            for k in ("host", "run_id", "component_ref")) or view["shop"].get("generation") != target["generation"]):
        if submit:
            path.unlink(missing_ok=True)
        return None
    hand = channel / "hand"
    ticket = intent["ticket"]
    bought = uuid5(NAMESPACE_URL, "n10-replacement:" + ticket).hex
    if (hand / (bought + ".action.sent")).exists():
        # A previous process may already have submitted the purchase. Do not
        # issue it again. Retire the intent only on an independently visible gain.
        uid = target["id"]
        current_offers = view["shop"].get("packs")
        acquired = (target["kind"] == "pack" and view["pack"].get("config") == target["card"]
                    and view["pack"].get("pending") is True and old["pack"].get("pending") is False
                    and isinstance(current_offers, list) and not any(p.get("offer") == uid and
                        p.get("sold") is not True for p in current_offers))
        if target["kind"] in ("card", "pack_candidate"):
            acquired = any(r.get("id") == uid and r.get("card") == target["card"]
                           for r in view["board"].get("jokers") or [])
        if acquired:
            if submit:
                path.unlink(missing_ok=True)
            return None
        acknowledgement = hand / (bought + ".action.json")
        if acknowledgement.is_file() and json.loads(acknowledgement.read_bytes()).get("status") not in (
                "confirmed", "sent", "submitted", "uncertain"):
            if submit:
                path.unlink(missing_ok=True)
            return hold("预留目标的购买被拒绝，已停止本次换入。")
        return hold("替换目标已提交，尚未核对到入栏或开包。")
    if action_outcome(old, view, intent["sale"])["status"] != "observed":
        ack = hand / (ticket + ".action.json")
        if ack.is_file():
            receipt = json.loads(ack.read_bytes())
            if receipt.get("status") not in ("confirmed", "submitted", "sent", "uncertain"):
                if submit:
                    path.unlink(missing_ok=True)
                return hold("出售被拒绝，已取消这次替换。")
        elif not (hand / (ticket + ".action.sent")).exists() and submit:
            # A stopped process may have saved intent just before publishing.
            # The sale's deterministic ticket arbitrates concurrent retries.
            if old["identity"]["revision"] == view["identity"]["revision"]:
                return dict(action=action_request(view, "sell_joker", *intent["sale"]["arguments"]),
                            status="action", reason="继续上次尚未提交的卖牌。", suggestion=None,
                            replacement_target=target, reserved_ticket=ticket)
            path.unlink(missing_ok=True)
            return hold("出售尚未提交时商店修订已变化，已取消预留。")
        return hold("正在核对原策略牌是否移除以及售价是否到账。")
    decision = reserved_purchase(view, target)
    if submit and not decision.get("action"):
        path.unlink(missing_ok=True)
    return {**decision, "reserved_ticket": bought, "replacement_target": target}


def _score_loadout(view):
    board = view["board"]
    deck, rack = board.get("permanent_deck"), board.get("jokers")
    if not isinstance(deck, list) or not isinstance(rack, list) or not deck:
        return None
    def cards(rows):
        return sorted((c.get("id") or "", c.get("card") or "", c.get("upgrade") or 0,
                       sorted(map(str, c.get("effects") or []))) for c in rows)
    return (cards(deck), cards(rack), sorted(c.get("id") or "" for c in view["shop"].get("owned") or []))


def run_steps(channel, *, tables, use_draw_order, use_skip_widget, continuous, submit, stop, notify,
              log_path, config=None):
    from black_feather_n10 import recommend
    from result_screen import focus_game_client
    focus_game_client(int(channel.name.split("-", 1)[0]))
    def record(event, **fields):
        row = dict(event=event, at=datetime.now(timezone.utc).isoformat(), **fields)
        with log_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    reservation_path = channel / "n10-replacement.json"
    view = None
    unsupported = set()
    cleared_scores = {}
    stale_retries = 0
    harvest = (config or {}).get("harvest_after_target") is True
    def score_session(current):
        identity = current["identity"]
        return (identity.get("host"), tuple(identity.get("component_ref") or ()), identity.get("run_id"))

    def add_score_history(current):
        session, loadout = score_session(current), _score_loadout(current)
        current["information"]["comparable_blind_scores"] = [
            score for key, (signature, score) in cleared_scores.items()
            if key[0] == session and loadout is not None and loadout == signature
        ][-3:]
        return current

    def read_view():
        return add_score_history(live_view(channel, stop, fresh_artifact(channel, stop), tables,
                                           use_draw_order, harvest=harvest))

    def replan(decision, reason, *, before_dispatch=False):
        nonlocal view, stale_retries
        if (stale_retries >= 5 or decision.get("reserved_ticket")
                or (decision.get("action") or {}).get("op") == "sell_joker"
                or (not continuous and not before_dispatch)):
            return False
        latest = wait_for_changed_state(view, read_view, stop, allow_same_revision=before_dispatch)
        if latest is None:
            return False
        record("resynchronized", reason=reason, previous_revision=view["identity"]["revision"],
               observation=latest["identity"])
        stale_retries += 1
        view = latest
        notify("盘面已重新同步，按最新盘面继续决策。")
        return True

    while not stop.is_set():
        if view is None:
            view = read_view()
        if submit and view["board"].get("settlement_controls_blocked") is True:
            # The settlement animation can hide the control for a while, so wait
            # for it to appear instead of giving up after a fixed number of
            # probes. A stop request or the deadline still ends the wait.
            deadline = time.monotonic() + 15.0
            while not stop.is_set() and time.monotonic() < deadline:
                if stop.wait(0.25):
                    return
                view = read_view()
                if view["board"].get("settlement_controls_blocked") is not True:
                    break
        if unsupported:
            view["capabilities"] = [op for op in view["capabilities"] if op not in unsupported]
        decision = pending_replacement(reservation_path, channel, view, submit) or recommend(view, config=config)
        if submit and (decision.get("suggestion") or {}).get("op") == "new_run":
            origin = view
            for delay in (.35, .65, 1, 1.5, 2, 2):
                if stop.wait(delay):
                    return
                view = read_view()
                if (any(view["identity"].get(k) != origin["identity"].get(k)
                        for k in ("host", "component_ref", "run_id"))
                        or any(view["level"].get(k) != origin["level"].get(k) for k in ("act", "floor", "blind_type"))
                        or view["identity"]["phase"] not in (7, 8)):
                    notify("已离开原结算页，本轮停止。")
                    return
                decision = recommend(view, config=config)
                if (decision.get("suggestion") or {}).get("op") != "new_run":
                    break
        if (submit and (decision.get("suggestion") or {}).get("op") == "open_shop"
                and (view["level"].get("last_result") or {}).get("passed") is True):
            notify("已经通关，正在等奖励页的「继续」按钮。")
            def report(current):
                record("reward_wait", identity=current["identity"], reward_ui=current.get("reward_ui"),
                       shop_ready=current["shop"].get("ready"))
            try:
                view = wait_for_reward(view, read_view, stop, report)
            except ObservationChanged as error:
                if continuous and replan(decision, str(error), before_dispatch=True):
                    continue
                raise
            if view["identity"]["phase"] == 4:
                if view["shop"].get("ready") is not True:
                    notify("已转到商店，货架尚未就绪。")
                    return
                notify("已观察到商店就绪。")
                if not continuous:
                    return
            decision = recommend(view, config=config)
            if (decision.get("suggestion") or {}).get("op") == "open_shop":
                reason = ("结算已达标，游戏尚未进入胜利页。" if view["identity"]["phase"] == 8
                          else "本关已通关，控件和画面均未确认可点击的「继续」。")
                decision = {**decision, "reason": reason}
        ticket = decision.get("reserved_ticket") or uuid4().hex
        action = decision["action"]
        if submit and action and action["op"] == "settle":
            # The next action often reuses the post-placement snapshot while
            # the HUD is still animating. Sample again before settlement.
            if stop.wait(.20):
                return
            record_preview(view, _capture_score_preview(channel))
            if settlement_overflow_risk(view) is not None:
                decision = recommend(view, config=config)
                action = decision["action"]
        record("decision", ticket=ticket, policy=decision, observation=view, config=config or {})
        description = (action["op"] + " " + " ".join(action["arguments"])) if action else decision["status"]
        draws = view["information"].get("draw_sequence")
        if draws is not None:
            notify("接下来抽取：" + ("、".join(str(c.get("card") or "?") for c in draws[:5]) or "牌堆为空"))
        notify(f"{description} · {decision['reason']}")
        if not submit or not action or stop.is_set():
            return
        if action.get("expected_revision") != view["identity"]["revision"]:
            raise ValueError("策略输出的修订与观测不符")
        if action["op"] == "sell_joker" and not decision.get("reserved_ticket"):
            reserve_replacement(reservation_path, ticket, view, decision)
        latest = read_view()
        if (latest["identity"]["revision"] != action["expected_revision"]
                or observation_scope(latest["identity"]) != observation_scope(view["identity"])):
            if replan(decision, "局面在派发前已更新", before_dispatch=True):
                continue
            notify("局面持续更新，本轮停止。")
            return
        if stop.is_set():
            return
        record("dispatch_started", ticket=ticket, op=action["op"])
        try:
            receipt = dispatch(channel, view, action, use_skip_widget=use_skip_widget,
                               stop=stop, ticket=ticket, tables=tables)
        except ObservationChanged as error:
            record("outcome", ticket=ticket, result={"status": "not_submitted", "reason": str(error)})
            if replan(decision, str(error), before_dispatch=True):
                continue
            raise
        except Exception as error:
            record("dispatch_error", ticket=ticket, detail=str(error))
            raise
        record("receipt", ticket=ticket, receipt=receipt)
        if receipt.get("status") == "revision_mismatch":
            record("outcome", ticket=ticket, result={"status": "not_submitted", "reason": "revision_mismatch"})
            if replan(decision, "宿主在调用前拒绝了旧修订", before_dispatch=True):
                continue
            notify("局面连续更新，或当前动作涉及预留交易，本轮停止。")
            return
        if action["op"] in BOARD_REARRANGEMENTS and (receipt.get("status") == "unsupported_op"
                or (receipt.get("preflight") or {}).get("status") == "unsupported_op"):
            unsupported.add(action["op"])
            record("outcome", ticket=ticket, result={"status": "not_submitted", "reason": "unsupported_op"})
            notify("当前采集器缺少这项棋盘调整能力，本轮改用其他动作。")
            if not continuous:
                return
            continue
        if action["op"] == "swap_buildings" and str(receipt.get("status")).startswith("swap_partial_"):
            post = read_view()
            outcome = action_outcome(view, post, action)
            outcome.update(status="unverified", reason=receipt["status"])
            record("outcome", ticket=ticket, result=outcome, observation=post)
            notify("交换中途停止，已保存重新读取的棋盘。")
            return
        if (receipt.get("status") == "rotation_not_submitted"
                and (receipt.get("preflight") or {}).get("status") == "rotate_blocked"):
            record("outcome", ticket=ticket, result={"status": "not_submitted", "reason": "rotate_blocked"})
            notify("引擎拒绝这一帧的旋转，重新选择动作。")
            if not continuous:
                return
            view["capabilities"] = [op for op in view["capabilities"] if op != "rotate_building"]
            continue
        if receipt.get("status") not in ("confirmed","sent","submitted","pack_done","ui_click_completed","click_sent"):
            notify("停止本轮 · " + str(receipt.get("status")))
            return
        # A fresh post-state is needed even when the transport called itself "confirmed".
        outcome = {"status": "unverified"}
        candidate = view["identity"].get("component_ref")
        if (receipt.get("source") != "research.balatro-hand" or receipt.get("status") != "confirmed"
                or receipt.get("before_revision") != view["identity"]["revision"]
                or type(receipt.get("after_revision")) is not int
                or not candidate or not all(type(part) is int for part in candidate)):
            candidate = None
        delays = (.25, .6, 1.2, 2, 2) if action["op"] in ("open_shop", "new_run") else (.25, .6, 1.2)
        if action["op"] in ("open_shop", "new_run") and receipt.get("status") == "ui_click_completed":
            # An acknowledged UI click can precede the observable scene transition.
            # Keep polling this ticket without clicking the same control again.
            delays += (2, 2, 2, 2)
        for delay in delays:
            if stop.wait(delay):
                record("outcome", ticket=ticket, result={"status":"unverified","reason":"stopped"})
                return
            try:
                after = fresh_artifact(channel, stop, candidate=tuple(candidate) if candidate else None)
                post = live_view(channel, stop, after, tables, use_draw_order, harvest=harvest)
            except Exception as error:
                record("outcome", ticket=ticket, result={"status":"unverified","reason":str(error)})
                raise
            outcome = action_outcome(view, post, action)
            if outcome["status"] == "observed":
                break
        record("outcome", ticket=ticket, result=outcome, observation=post)
        if outcome["status"] == "observed":
            stale_retries = 0
            result = post["level"].get("last_result") or {}
            session = score_session(view)
            if action["op"] == "new_run":
                cleared_scores.clear()
            if (action["op"] == "settle" and session == score_session(post)
                    and outcome.get("booked_score_delta", 0) > 0 and result.get("passed") is True
                    and type(result.get("after")) is int):
                level = view["level"]
                cleared_scores[(session, level.get("act"), level.get("floor"))] = (
                    _score_loadout(view), result["after"])
            add_score_history(post)
        if decision.get("reserved_ticket") and action["op"] != "sell_joker" and outcome["status"] == "observed":
            reservation_path.unlink(missing_ok=True)
        if (outcome["status"] != "observed" and can_reconcile_receipt(receipt)
                and replan(decision, "收到回执，但盘面与预期不同")):
            continue
        notify(f"{description} · " + ("已核对后态" if outcome["status"] == "observed" else "后态未证实，停止连续执行"))
        if not continuous or outcome["status"] != "observed":
            return
        view = post
