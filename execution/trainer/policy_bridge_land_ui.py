"""Open the premium land item and verify the requested tile in the game client."""
import ctypes
import json
from pathlib import Path
from runtime_paths import VISION_ASSETS
import sys
import time
from threading import Event

import n10_run as host
from policy_bridge_land import board_map, purchase_outcome, purchase_terms, read_profile, same_shop
from policy_bridge_land_panel import click_panel_button, land_page, open_premium_panel, wait_page
from result_screen import focus_game_client, visible_client
from scene_view import Tables
from visual_actions import VISUAL_HELPER


def ui_cell(xy):
    return (xy[1] - 2, xy[0] - 2)


class ObservedTable:
    width = height = 3

    def __init__(self, board, kinds):
        cells, rows = board_map(board)
        self.terrain = {}
        for xy in cells:
            kind = rows.get(xy, {}).get("PlotType", 0)
            if kind not in kinds:
                raise ValueError(f"摆牌助手无法识别地形 {kind}，不能对齐商店地图")
            self.terrain[ui_cell(xy)] = kinds[kind]
        self.owned = set(self.terrain)

    def kind_at(self, cell):
        return self.terrain[cell]


def buy_at(window, table, orders, pages, xy, kind, buy_land, log):
    cell = ui_cell(xy)
    with orders.exclusive():
        if orders.typed("pending"):
            raise ValueError("本店有尚待核验的购地；请先核对上次回执")
        buy_land(window, table, orders, pages, log, target=cell, kind=kind)


def execute_calibrated(req):
    # The UI reader and the simulator both ship a module named planner.
    sys.path.insert(0, str(VISUAL_HELPER))
    from land_tracking import AlignmentError, LandOrders, buy_land
    from terrain import MONUMENT, PLAIN, PREMIUM, RIVER
    from window import Window, user, window_pid

    before, action = req["view"], req["action"]
    channel = Path(req["channel"])
    x, y, price, generation = action["arguments"]
    xy, terms = (int(x), int(y)), (generation, int(price))
    profiles = read_profile(req["profile"])
    ident = before["identity"]
    if channel.name != ident["host"] or purchase_terms(before, *xy) != terms:
        raise ValueError("购地指令与当前宿主或报价不符")
    stop, tables = Event(), Tables()

    def observe():
        raw = host.fresh_artifact(channel, stop, candidate=tuple(ident["component_ref"]))
        return host.policy_view(raw, tables, False)

    def check(*, entering):
        current = observe()
        revision = current["identity"].get("revision")
        if (not same_shop(before, current) or type(revision) is not int or revision < ident["revision"]
                or entering and revision != ident["revision"]
                or purchase_terms(current, *xy) != terms or before["board"]["money"] != current["board"]["money"]
                or board_map(before["board"]) != board_map(current["board"])):
            raise ValueError("目标、报价、钱包或商店修订已经变化")

    class CheckedOrders(LandOrders):
        def begin(self, cell, kind):
            if cell != ui_cell(xy) or kind != PREMIUM:
                raise ValueError("界面选中的地格与策略不符")
            check(entering=False)
            super().begin(cell, kind)

    pid = int(channel.name.split("-", 1)[0])
    table = ObservedTable(before["board"], {0:PLAIN, 1:RIVER, 2:PREMIUM, 7:MONUMENT})
    run = json.dumps([channel.name, ident["component_ref"], ident.get("run_id"), generation])
    orders = CheckedOrders(channel / "policy-bridge-land", run)
    dpi = ctypes.windll.user32.SetThreadDpiAwarenessContext
    dpi.argtypes, dpi.restype = [ctypes.c_void_p], ctypes.c_void_p
    previous = dpi(-4)
    try:
        check(entering=True)
        focus_game_client(pid)
        hwnd = user.GetForegroundWindow()
        if not hwnd or window_pid(hwnd) != pid:
            raise ValueError("目标游戏未在前台")
        window = Window(hwnd)
        window.size = window.capture().size
        if window.size not in profiles:
            raise ValueError(f"当前游戏分辨率 {window.size} 缺少高价值购地标定")
        notes = []
        try:
            buy_at(window, table, orders, profiles[window.size], xy, PREMIUM, buy_land, notes.append)
        except AlignmentError as exc:
            # A click may have succeeded even when the shelf image failed to align.
            # Reconcile an outstanding intent with the game receipt, without clicking again.
            with orders.exclusive():
                if (orders.typed("pending") != {ui_cell(xy):PREMIUM}
                        or purchase_outcome(before, observe(), action)["status"] != "observed"):
                    raise
                orders.finish(ui_cell(xy), True)
            notes.append(str(exc))
        return dict(status="submitted", route="visible_buy_land", grid=list(xy),
                    quoted_price=int(price), notes=notes)
    finally:
        if previous:
            dpi(previous)


def modal_geometry(image, board):
    """Register the four original tile centers against the currently owned footprint."""
    import numpy as np
    from PIL import Image
    from land_tracking import BoardView
    from vision import grid_centers

    ref_size = (1920, 1080)
    scale = np.array(image.size) / ref_size
    crop = tuple(np.rint(np.array((231,849,492,897))*np.tile(scale,2)).astype(int))
    with Image.open(VISION_ASSETS / "land_premium_label.png") as label:
        expected = np.asarray(label) > 140
        actual = np.asarray(image.crop(crop).convert("L").resize(label.size)) > 140
    if (actual & expected).sum() < .82 * (actual | expected).sum():
        raise ValueError("选地页当前商品未识别为高价值地块")
    anchors = np.array([(1056,422),(1220,512),(892,512),(1056,602)])*scale
    # Ordinary and gold tile faces measured on the retail land panel.
    colors = [(239,243,250),(203,168,62)]
    reference = BoardView(anchors,3,3,colors)
    cells, plots = board_map(board)
    owned = {ui_cell(xy) for xy in cells}
    anchors, _ = reference.align(image, owned, shop=True)
    centers = grid_centers(anchors,3,3,owned)
    plain = {ui_cell(xy) for xy in cells if plots.get(xy,{}).get("PlotType",0)==0}
    return BoardView(anchors,3,3,colors), centers, plain


def gold_candidates(image, centers, plain, axes):
    import numpy as np
    rgb = np.asarray(image.convert("RGB"),dtype=int)
    offsets = np.rint(np.array([(x,y) for x in (-.16,0,.16) for y in (-.16,0,.16)])@axes).astype(int)
    gold = set()
    for cell in plain:
        xs,ys = (offsets + centers[cell]).T
        if xs.min()<0 or ys.min()<0 or xs.max()>=image.width or ys.max()>=image.height:
            raise ValueError("待核对地格超出选地画面")
        if (np.abs(rgb[ys,xs]-(203,168,62)).mean(axis=1)<24).sum() >= 7:
            gold.add(cell)
    return gold


def hovered_cell(window, centers, axes):
    import numpy as np
    from window import window_pid
    cursor = visible_client(window_pid(window.hwnd), size=window.size, read_cursor=True)
    if cursor is None:
        return None
    point = np.array(cursor) * window.size / (1920, 1080)
    inverse = np.linalg.inv(axes)
    # The outer edge can belong to either tile. Only accept a point on its face.
    matching = [cell for cell, center in centers.items()
                if np.abs((point - center) @ inverse).max() < .42]
    return matching[0] if len(matching) == 1 else None


def verified_mark(window, frame, geometry, centers, plain, target):
    """Separate a persistent selection from a transient pointer highlight."""
    hits = gold_candidates(frame, centers, plain, geometry.axes)
    if target not in hits:
        raise ValueError("选地画面中策略目标没有高亮")
    hover = hovered_cell(window, centers, geometry.axes)
    neutral = (round(window.size[0] * .28), round(window.size[1] * .18))
    if hits == {target}:
        if hover is None or hover == target:
            window.move(neutral)
            time.sleep(.22)
            frame = window.capture()
            if gold_candidates(frame, centers, plain, geometry.axes) != hits:
                raise ValueError("指针移开后目标高亮发生变化")
        return frame, set()
    if hover != target and hits == {target, hover}:
        time.sleep(.18)
        sample = window.capture()
        if (hovered_cell(window, centers, geometry.axes) == hover
                and gold_candidates(sample, centers, plain, geometry.axes) == hits):
            return sample, {hover}

    probes = sorted(plain - hits)[:2]
    permanent = hits.copy()
    transient = set()
    for cell in probes:
        window.move(centers[cell])
        time.sleep(.22)
        sample = gold_candidates(window.capture(), centers, plain, geometry.axes)
        window.move(neutral)
        time.sleep(.22)
        frame = window.capture()
        resting = gold_candidates(frame, centers, plain, geometry.axes)
        permanent &= sample & resting
        transient |= hits | sample | resting
        # At rest, every extra mark must have disappeared in at least one frame.
        if permanent == {target} and target in resting and not (resting - hits):
            return frame, transient - permanent
    raise ValueError("多个地格同时高亮，无法唯一核实策略目标")


def select_in_panel(window, channel, xy, board, stop):
    from land_tracking import selection_at
    stage = land_page(host._controls(channel,stop))
    if stage not in ("choose","selected"):
        raise ValueError("未进入地块选地页")
    width,height = window.size
    neutral = (round(width*.28),round(height*.18))
    before = window.capture()
    geometry, centers, plain = modal_geometry(before,board)
    target = ui_cell(xy)
    if target not in plain:
        raise ValueError("目标不是当前已有的普通地格")
    if stage == "selected":
        verified_mark(window, before, geometry, centers, plain, target)
    else:
        window.move(neutral)
        time.sleep(.28)
        before = window.capture()
        if land_page(host._controls(channel, stop)) != "choose":
            raise ValueError("点击前选地状态已变化")
        window.click(centers[target])
        window.move(neutral)
        wait_page(channel,stop,"selected")
        time.sleep(.28)
        after, transient = verified_mark(window, window.capture(), geometry, centers, plain, target)
        comparison = {cell: point for cell, point in centers.items() if cell not in transient}
        if not selection_at(before, after, comparison, target, geometry):
            raise ValueError("确认按钮已启用，但未核实策略目标的选前与选后变化")
    wait_page(channel,stop,"selected")
    return centers[target]


def execute(req):
    if req["profile"]:
        if req.get("select_only"):
            raise ValueError("仅选格模式需使用商店控件入口")
        return execute_calibrated(req)
    sys.path.insert(0,str(VISUAL_HELPER))
    from window import Window,user,window_pid
    before, action = req["view"], req["action"]
    channel = Path(req["channel"])
    x,y,price,generation = action["arguments"]
    xy, terms = (int(x),int(y)), (generation,int(price))
    ident = before["identity"]
    tables, stop = Tables(), Event()

    def current():
        raw = host.fresh_artifact(channel,stop,candidate=tuple(ident["component_ref"]))
        now = host.policy_view(raw,tables,False)
        if (channel.name != ident["host"] or not same_shop(before,now)
                or now["identity"]["revision"] != ident["revision"]
                or purchase_terms(now,*xy) != terms or before["board"]["money"] != now["board"]["money"]
                or board_map(before["board"]) != board_map(now["board"])):
            raise ValueError("购地的商店、地形、报价或钱包已改变")
        return now

    dpi = ctypes.windll.user32.SetThreadDpiAwarenessContext
    dpi.argtypes, dpi.restype = [ctypes.c_void_p], ctypes.c_void_p
    previous = dpi(-4)
    try:
        try:
            now = current()
            if land_page(host._controls(channel,stop)) == "shelf":
                opened = open_premium_panel(channel,now,xy,stop)
                if opened.get("status") != "click_sent":
                    raise ValueError("高价值商品打开失败：" + str(opened.get("status")))
                wait_page(channel,stop,"choose")
            pid = int(channel.name.split("-",1)[0])
            focus_game_client(pid)
            deadline = time.monotonic()+5
            while window_pid(user.GetForegroundWindow()) != pid or user.IsIconic(user.GetForegroundWindow()):
                if time.monotonic()>=deadline:
                    raise ValueError("已打开选地页，请恢复游戏并使其保持前台")
                time.sleep(.15)
            window = Window(user.GetForegroundWindow())
            window.size = window.capture().size
            point = select_in_panel(window,channel,xy,now["board"],stop)
            now = current()
            # Check the chosen highlight again after the fresh game observation.
            frame = window.capture()
            geometry,centers,plain = modal_geometry(frame,now["board"])
            verified_mark(window, frame, geometry, centers, plain, ui_cell(xy))
        except (ValueError,RuntimeError,OSError,TimeoutError) as exc:
            return dict(status="not_sent", grid=list(xy), reason=str(exc), arguments=action["arguments"])
        if req.get("select_only"):
            return dict(status="selected",grid=list(xy),point=point,quoted_price=int(price))
        result = click_panel_button(channel,now,"Button_ConfirmPurchase","selected",stop)
        return dict(status="submitted" if result.get("status")=="click_sent" else result.get("status"),
                    route="land_panel",grid=list(xy),quoted_price=int(price),confirm_receipt=result)
    finally:
        if previous:
            dpi(previous)


if __name__ == "__main__":
    try:
        print(json.dumps(execute(json.load(sys.stdin))))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
