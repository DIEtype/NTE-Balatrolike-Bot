"""Bind an owned-cell terrain upgrade to the observed shop and verify its receipt."""
import json
from pathlib import Path
import subprocess
import sys


def premium_price(shop):
    costs = shop.get("plot_costs")
    if isinstance(costs, list) and len(costs) > 2 and type(costs[2]) is int and costs[2] >= 0:
        return costs[2]
    return -1


def board_map(board):
    observed = board.get("observed", {})
    if not all(observed.get(k) is True and isinstance(board.get(k), list) for k in ("plots", "cells")):
        raise ValueError("缺少完整的已有地格或地形覆盖记录")
    cells = set()
    for point in board["cells"]:
        if (not isinstance(point, (list, tuple)) or len(point) != 2 or
                any(type(n) is not int for n in point) or tuple(point) in cells):
            raise ValueError("已有地格坐标无效或重复")
        cells.add(tuple(point))
    plots = {}
    for row in board["plots"]:
        xy = (row.get("GridX"), row.get("GridY")) if isinstance(row, dict) else (None, None)
        if any(type(n) is not int for n in xy) or xy in plots or type(row.get("PlotType")) is not int:
            raise ValueError("地形覆盖记录无效或重复")
        plots[xy] = row
    return cells, plots


def purchase_terms(view, x, y):
    shop = view["shop"]
    if (view["identity"].get("phase") != 4 or shop.get("ready") is not True
            or view["pack"].get("pending") is not False):
        raise ValueError("购地需要已就绪且没有待选卡包的商店")
    cells, plots = board_map(view["board"])
    xy = (x, y)
    if type(x) is not int or type(y) is not int or xy not in cells:
        raise ValueError("目标不是本帧已拥有的地格")
    row = plots.get(xy)
    if row is not None and (row["PlotType"] != 0 or row.get("bIsLocked") is not False or
                            row.get("bBossBlocked", False) is not False or
                            row.get("bPermanentlyBlocked", False) is not False):
        raise ValueError("目标必须是当前可替换的普通地格")
    price = premium_price(shop)
    if price < 0 or type(view["board"].get("money")) is not int:
        raise ValueError("高价值地块报价或钱包不可读")
    return shop.get("generation"), price


def same_shop(before, after):
    a, b = before["identity"], after["identity"]
    ref = a.get("component_ref")
    return (bool(a.get("host")) and a.get("phase") == b.get("phase") == 4
            and isinstance(ref, (list, tuple)) and len(ref) == 2 and all(type(n) is int for n in ref)
            and a.get("read_status") in ("ok", "empty_hand") and b.get("read_status") in ("ok", "empty_hand")
            and all(a.get(k) == b.get(k) for k in ("host", "component_ref", "run_id"))
            and all(before["level"].get(k) is not None and before["level"][k] == after["level"].get(k)
                    for k in ("act", "floor", "blind_type"))
            and bool(before["shop"].get("generation"))
            and before["shop"]["generation"] == after["shop"].get("generation"))


def purchase_outcome(before, after, action):
    x, y, price, generation = action["arguments"]
    xy, price = (int(x), int(y)), int(price)
    old, new = before["board"], after["board"]
    result = dict(status="unverified", grid=list(xy), quoted_price=price,
                  before_money=old.get("money"), after_money=new.get("money"))
    first, last = before["identity"], after["identity"]
    if (not same_shop(before, after) or type(first.get("revision")) is not int or type(last.get("revision")) is not int
            or last["revision"] <= first["revision"]
            or (action.get("expected_host"), action.get("expected_revision"), action.get("observation_ticket"))
            != (first["host"], first["revision"], first["ticket"])):
        return result
    try:
        if purchase_terms(before, *xy) != (generation, price):
            return result
        cells, plots = board_map(old)
        new_cells, new_plots = board_map(new)
    except ValueError:
        return result
    plots.pop(xy, None)
    target = new_plots.pop(xy, {})
    if (cells == new_cells and plots == new_plots and target.get("PlotType") == 2
            and target.get("bPlayerPurchased") is True and type(new.get("money")) is int
            and old["money"] - new["money"] == price):
        result["status"] = "observed"
    return result


def read_profile(path=None):
    from visual_actions import VISUAL_HELPER
    paths = [Path(path)] if path else sorted((VISUAL_HELPER / "profile").glob("shop-land-*x*.json"))
    profiles = {}
    for file in paths:
        pages = json.loads(file.read_text(encoding="utf-8-sig"))
        if not isinstance(pages, dict) or not isinstance(pages.get("高价值"), dict):
            continue
        p = pages["高价值"]
        shelf, modal = p.get("shelf", {}), p.get("modal", {})
        if (shelf.get("samples", {}).get("高价值") and "confirm" in modal
                and all(all(k in stage for k in ("size","width","height","anchors","marker","stamp","colors"))
                        for stage in (shelf, modal)) and shelf["size"] == modal["size"]
                and all((stage["width"], stage["height"]) == (3, 3) for stage in (shelf, modal))):
            profiles[tuple(shelf["size"])] = pages
    if not profiles:
        raise ValueError("缺少高价值商店标定：在摆牌助手中标定货架和选地页，货架需有高价值格样本；可用 --land-profile 指定已有文件")
    return profiles


def submit(channel, view, action, ticket, profile):
    from strategy_contract import action_request
    x, y = map(int, action["arguments"][:2])
    if action_request(view, action["op"], x, y) != action:
        raise ValueError("购地报价、代次或目标已变化")
    request = dict(channel=str(channel.resolve()), view={k:view[k] for k in ("identity","level","board","shop","pack")},
                   action=action, profile=str(Path(profile).resolve()) if profile else None)
    worker = Path(__file__).with_name("policy_bridge_land_ui.py")
    proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(worker)], input=json.dumps(request),
                          capture_output=True, text=True, encoding="utf8", timeout=100,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode:
        raise ValueError((proc.stderr.strip() or "购地执行器没有回执")[-600:])
    return dict(json.loads(proc.stdout.splitlines()[-1]), op=action["op"], ticket=ticket)
