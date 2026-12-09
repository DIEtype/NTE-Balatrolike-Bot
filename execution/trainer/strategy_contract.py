"""Business-level observation and revision-bound commands for the black-feather trainer."""
from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import scene_view
import json


# The strategy sees gameplay commands only. Manual panel controls use the same
# encoder without being advertised as actions to learn.
ACTIONS = {
    "settle": (), "finish": (), "skip": (), "start": (), "skip_shop": (), "play_all": (),
    "discard": ("guids",), "play": ("guids",), "place": ("guid", "int", "int", "bit"),
    "move_building": ("guid", "int", "int"), "rotate_building": ("guid",),
    "swap_buildings": ("guid", "int", "int", "guid", "int", "int", "int", "int"),
    "move_joker": ("ordered_jokers",),
    "select": ("guid",), "deselect": ("guid",),
    "buy_card": ("guid", "name_id", "uint", "index"), "buy_slot": ("index",),
    "sell_joker": ("guid", "index"),
    "buy_pack": ("index",), "buy_coupon": ("index",), "reroll": ("guid", "index"),
    "pack_take": ("index",), "pack_skip": (),
}
_MANUAL = {
    "select_theme": ("guid", "guid"),
    "citypaver_traffic": ("guid", "guid"),
    "can_use_empower": ("guid", "guid"),
    "use_empower": ("guid", "guid"),
    "can_rotate_building": ("guid",),
    "toggle": ("index",), "click_text": ("words",), "click_nth": ("word", "index"),
    "pack_confirm": ("indices",), "pack_confirm_by_id": ("pack_ids",),
}
BOARD_REARRANGEMENTS = frozenset(("move_building", "rotate_building", "swap_buildings"))
# A visible control observed for this frame can add one of these capabilities.
# They have a different dispatcher and no collector inbox representation.
_UI_ONLY = {"open_shop", "open_pack_ui", "new_run"}
_INTEGER_BOUNDS = {
    "int": (-2**31, 2**31 - 1), "index": (0, 2**31 - 1), "uint": (0, 2**32 - 1),
    "name_id": (1, 2**32 - 1), "bit": (0, 1),
}
_GUID = re.compile(r"[0-9a-fA-F]{32}")
_TICKET = re.compile(r"[0-9a-f]{32}")


@lru_cache(maxsize=1)
def _default_tables():
    return scene_view.Tables()


def _integer(value):
    return value if type(value) is int else None


def _draw_sequence(state):
    """Return known draws in draw order. Never skip a malformed top card."""
    draw = state.get("DrawPileDetail")
    if not isinstance(draw, list):
        return None
    count = (state.get("array_counts") or {}).get("DrawPile")
    if (type(count) is int and count != len(draw)) or (count is None and len(draw) == 24):
        return None
    result = []
    for row in reversed(draw):
        if not isinstance(row, dict) or not isinstance(row.get("CardID"), str) or not row["CardID"]:
            return None
        result.append({"card": row["CardID"], "id": row.get("InstanceID")})
    return result


def _display_difficulty(flow_id, tables):
    if not isinstance(flow_id, str) or not flow_id:
        return None
    row = tables.rows("DT_GameFlowConfigs.json").get(flow_id, {})
    display = row.get("DisplayName") or {}
    if not isinstance(display, dict):
        return None
    label = display.get("CultureInvariantString") or display.get("LocalizedString") or display.get("SourceString")
    return int(label) if isinstance(label, str) and re.fullmatch(r"[0-9]{1,3}", label) else None


def decision_input(artifact: dict, tables: scene_view.Tables | None = None, *,
                   use_draw_order: bool = False, use_pack_contents: bool = False, declared_flow_id=None) -> dict:
    """Normalize one exported observation. The two visibility flags are independent."""
    if not isinstance(artifact, dict) or not isinstance(artifact.get("state"), dict):
        raise ValueError("产物缺少局面 state")
    tables = tables if tables is not None else _default_tables()
    state = artifact["state"]
    level = scene_view.level_view(artifact, tables, declared_flow_id=declared_flow_id)
    board = scene_view.board_view(artifact, tables)
    shop = scene_view.shop_view(artifact, tables)
    legal = state.get("legal") if isinstance(state.get("legal"), dict) else {}
    actions = state.get("BlindActions") if isinstance(state.get("BlindActions"), dict) else {}
    phase = _integer(state.get("CurrentPhase"))
    discards_used = _integer(actions.get("DiscardActions"))
    can_discard = legal.get("CanDiscardHandCards")
    first_available = None
    if ((phase is not None and phase != 2) or can_discard is False
            or (discards_used is not None and discards_used > 0)):
        first_available = False
    elif phase == 2 and discards_used == 0 and can_discard is True:
        first_available = True

    # Preserve missing sections even with older, display-oriented view builders.
    board_sources = {"hand": (artifact, "hand"), "buildings": (state, "GridBuildings"),
                     "jokers": (state, "Jokers"), "cells": (state, "AvailableCells"),
                     "permanent_deck": (state, "PermanentDeckDetail")}
    for key, (source, raw_key) in board_sources.items():
        if not isinstance(source.get(raw_key), list):
            board[key] = None
    # Plots is a sparse override list. An observed empty list means ordinary terrain.
    board["plots"] = state.get("Plots") if isinstance(state.get("Plots"), list) else None
    counts = state.get("array_counts") or {}
    for key, raw_key in (("cells", "AvailableCells"), ("plots", "Plots")):
        if raw_key in counts and len(board.get(key) or []) != counts[raw_key]:
            board["observed"][key] = False
    if board["cells"] is None or board["buildings"] is None or board.get("geometry_known") is False:
        board["free_cells"] = None
    shop_sources = {"offers": "ShopCards", "coupons": "ShopCouponOffers", "packs": "ShopPackOffers",
                    "plot_candidates": "ShopPlotCandidates", "plot_costs": "SyncedPlotPurchaseCosts",
                    "owned": "OwnedCoupons"}
    shelf = {key: shop.get(key) if isinstance(state.get(raw_key), list) else None
             for key, raw_key in shop_sources.items()}
    shelf.update({key: shop.get(key) for key in ("money", "reroll_spent", "reroll_cost", "generation", "ready")})
    pack = shop.get("pack") or {}
    pack_list = state.get("PendingPackCards")
    draws = _draw_sequence(state) if use_draw_order else None
    flow_id = state.get("SelectedFlowID")
    return {
        "identity": {"revision": _integer(state.get("revision")), "game_tick": artifact.get("game_tick"),
                     "phase": phase, "host": artifact.get("host"), "ticket": artifact.get("ticket"),
                     "source": artifact.get("source"), "read_status": artifact.get("status"),
                     "assistant_id": state.get("AssistantNPCID"), "flow_id": flow_id,
                     "difficulty": _display_difficulty(flow_id, tables),
                     "difficulty_enum": state.get("CurrentDifficulty"), "run_id": state.get("SessionID")},
        "level": level, "board": board, "shop": shelf,
        "pack": {"config": pack.get("config"), "id": pack.get("id"), "picks_left": pack.get("picks"),
                 "pending": legal.get("IsPendingPackSelection"), "open": None,
                 "candidates": pack.get("cards") if use_pack_contents and isinstance(pack_list, list) else None},
        "legal": legal, "capabilities": [
            op for op in ACTIONS
            if (op not in BOARD_REARRANGEMENTS or (phase == 2 and board.get("geometry_known") is True))
            and (op != "move_joker" or (state.get("joker_reorder_version") == 1 and legal.get("CanReorderJokers") is True))
            and (op != "sell_joker" or
                 (phase == 4 and any(r.get("can_sell") is True and type(r.get("sell_price")) is int
                                     and r["sell_price"] >= 0 for r in board.get("jokers") or [])))
        ],
        "black_feather": {"first_discard_available": first_available, "discards_used": discards_used,
                          "settlements": _integer(actions.get("Settlements")),
                          "permanent_deck": board.get("permanent_deck")},
        "information": {"draw_order_visible": bool(use_draw_order), "draw_order_observed": draws is not None,
                        "draw_sequence": draws, "next_draw": draws[0] if draws else None,
                        "pack_contents_visible": bool(use_pack_contents),
                        "pack_contents_observed": bool(use_pack_contents) and isinstance(pack_list, list)},
    }


def _argument(kind, value):
    if kind == "guid":
        if not isinstance(value, str) or not _GUID.fullmatch(value) or int(value, 16) == 0:
            raise ValueError("缺少有效的32位十六进制实例或代次ID")
        return value.lower()
    if kind == "word":
        if not isinstance(value, str) or not value or not value.isprintable() or any(c.isspace() for c in value):
            raise ValueError("文字参数必须是一个非空词元")
        return value
    if kind == "bit" and type(value) is bool:
        value = int(value)
    if type(value) is int:
        integer = value
    elif isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,10}", value):
        integer = int(value)
    else:
        raise ValueError("动作的整数参数无效")
    low, high = _INTEGER_BOUNDS[kind]
    if not low <= integer <= high:
        raise ValueError("动作的整数参数越界")
    return str(integer)


def _arguments(op, values):
    if not isinstance(op, str) or op not in ACTIONS and op not in _MANUAL:
        raise ValueError(f"未知动作 {op}")
    spec = ACTIONS.get(op, _MANUAL.get(op))
    if spec == ("ordered_jokers",):
        if not 5 <= len(values) <= 67:
            raise ValueError("调序需要源牌、目标、方向和完整槽序")
        moving, anchor = (_argument("guid", value) for value in values[:2])
        order = [_argument("guid", value) for value in values[3:]]
        if moving == anchor or moving not in order or anchor not in order or len(order) != len(set(order)):
            raise ValueError("调序实例与完整槽序不符")
        return [moving, anchor, _argument("bit", values[2]), *order]
    if spec in (("guids",), ("words",), ("indices",), ("pack_ids",)):
        if not values:
            raise ValueError(f"{op} 缺少参数")
        if spec == ("guids",) and len(values) > 16:
            raise ValueError(f"{op} 最多16张牌")
        repeated = {"guids": "guid", "words": "word", "indices": "index", "pack_ids": "guid"}[spec[0]]
        result = [_argument(repeated, value) for value in values]
        if repeated != "word" and len(set(result)) != len(result):
            raise ValueError(f"{op} 含重复目标")
        return result
    if len(values) != len(spec):
        raise ValueError(f"{op} 需要 {len(spec)} 个参数")
    return [_argument(kind, value) for kind, value in zip(spec, values)]


def _effect_names():
    path = Path(__file__).with_name("attach_effects.json")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _named(card: dict) -> dict:
    """Expose the attach-effect ids as raw numbers.

    The consuming side owns the authoritative id -> name table, so translating
    here would only fork it (and our own table is still incomplete).
    """
    raw = card.get("AttachEffects")
    return {"attach_effects": raw} if isinstance(raw, list) else {}


def derive(view: dict, draw_count: int = 3) -> dict:
    """Add the facts a policy needs but the raw snapshot does not shape for it.

    draw_order is deterministic: the draw pile behaves as a stack, so the NEXT
    card is the LAST element. Verified twice on a live match.
    """
    artifact = view.get("_artifact") or {}
    state = artifact.get("state") or {}
    pile = state.get("DrawPileDetail") or []
    order = []
    for card in reversed(pile[-draw_count:]) if draw_count > 0 else []:
        entry = {"card": card.get("CardID"), "id": card.get("InstanceID")}
        entry.update(_named(card))
        order.append(entry)
    board = view.setdefault("board", {})
    board["draw_order"] = order
    board["draw_pile_size"] = len(pile)
    for key in ("hand", "buildings"):
        for card in board.get(key) or []:
            card.update(_named(card))
    shop = view.setdefault("shop", {})
    shop["plot_candidates"] = state.get("ShopPlotCandidates") or []
    shop["plot_costs"] = state.get("SyncedPlotPurchaseCosts") or []
    pack = view.setdefault("pack", {})
    pack["theme_choices"] = [
        {"choice_id": c.get("ChoiceID"), "pack": c.get("PackID")}
        for c in (state.get("PendingPackChoices") or [])]
    information = view.setdefault("information", {})
    information["draw_order_visible"] = bool(pile)
    information["attach_effect_names_known"] = bool(_effect_names())
    return view


def action_request(state: dict, op: str, *arguments) -> dict:
    """Bind one semantic command to exactly the observation that produced it."""
    identity = state.get("identity") or {}
    revision = _integer(identity.get("revision"))
    if revision is None or not 0 <= revision <= 2**63 - 1:
        raise ValueError("输入缺少有效的 revision")
    if identity.get("read_status") not in (None, "ok", "empty_hand"):
        raise ValueError("读取失败的局面不能绑定动作")
    if op == "buy_high_value_plot":
        from policy_bridge_land import purchase_terms
        if op not in state.get("capabilities", ()) or len(arguments) != 2:
            raise ValueError("高价值购地需要本帧的目标坐标")
        x, y = arguments
        generation, price = purchase_terms(state, x, y)
        encoded = [_argument("int", x), _argument("int", y), _argument("index", price),
                   _argument("guid", generation)]
    elif op == "target_effect":
        if op not in state.get("capabilities", ()) or len(arguments)!=2:
            raise ValueError("定向特效需要本帧手牌和建筑两个实例")
        encoded = [_argument("guid",v) for v in arguments]
        if encoded[0]==encoded[1]:
            raise ValueError("特效和建筑实例不能相同")
    elif op == "select_theme" and len(arguments) == 1:
        pack = state.get("pack") or {}
        if op not in state.get("capabilities", ()) or arguments[0] not in (pack.get("theme_choices") or pack.get("theme_buttons") or {}):
            raise ValueError("主题没有绑定本帧候选")
        encoded = [_argument("word", arguments[0])]
    elif isinstance(op, str) and op in _UI_ONLY:
        if op not in state.get("capabilities", ()) or arguments:
            raise ValueError(f"本帧没有绑定可用的{op}界面动作")
        encoded = []
    else:
        encoded = _arguments(op, arguments)
    result = {"op": op, "expected_revision": revision, "arguments": encoded}
    if identity.get("host"):
        result["expected_host"] = identity["host"]
    if identity.get("ticket"):
        result["observation_ticket"] = identity["ticket"]
    return result


def write_request(hand_dir: Path, ticket: str, action: dict) -> Path:
    """Publish one complete UTF-8 message without overwriting an unconsumed ticket."""
    folder = Path(hand_dir)
    if not isinstance(ticket, str) or not _TICKET.fullmatch(ticket) or int(ticket, 16) == 0:
        raise ValueError("动作票号须为32位小写十六进制")
    if action.get("expected_host") != folder.parent.name:
        raise ValueError("动作所属宿主与目标目录不符")
    identity = {"revision": action.get("expected_revision")}
    args = action.get("arguments")
    if not isinstance(args, (list, tuple)):
        raise ValueError("动作缺少 arguments 列表")
    checked = action_request({"identity": identity}, action.get("op"), *args)
    # One file per ticket: a retry must not overwrite a request the collector
    # is already executing.
    path = folder / f"action.request.{ticket}"
    sent = folder / (ticket + ".action.sent")
    if any((folder / (ticket + suffix)).exists() for suffix in (".action.json", ".action.status")):
        raise FileExistsError("该票号已有回执")
    line = " ".join([ticket, checked["op"], str(checked["expected_revision"]), *checked["arguments"]])
    # Windows rename and POSIX link both fail if a competing producer already
    # published the inbox. A separate ticket marker survives immediate consumption.
    with NamedTemporaryFile(dir=folder, prefix=".command-", delete=False) as stream:
        temp = Path(stream.name)
    try:
        temp.write_bytes((line + "\n").encode("utf-8"))
        with sent.open("xb"):
            pass
        try:
            if os.name == "nt":
                temp.rename(path)
            else:
                os.link(temp, path)
        except OSError:
            sent.unlink()
            raise
    finally:
        temp.unlink(missing_ok=True)
    return path
