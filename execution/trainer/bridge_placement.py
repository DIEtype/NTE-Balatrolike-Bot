"""Place one trainer-selected building using the board assistant's foreground UI bridge."""
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
from uuid import uuid4
import time

from game_knowledge import identify
from visual_actions import VISUAL_HELPER, readers


def cell_name(cell):
    return chr(ord("A") + cell[0]) + str(cell[1] + 1)


def hand_page(state):
    return (state["cards"] and not state["paused"] and not state["result_visible"]
            and not state["outcome"] and not state["buttons"]["enter"] and not state["buttons"]["leave"]
            and (state["buttons"]["play_hand"] or state["buttons"]["settle"]))


@dataclass
class Placement:
    session: object
    cards: list
    move: object
    occupied: set
    note: dict


def plan(state, image):
    readers()
    from auto_board import discover
    from planner import BUILD, Move

    if not hand_page(state):
        raise ValueError("当前活动页没有可核对的手牌")
    if state["selected"] or state["buttons"]["pending_play"]:
        raise ValueError("已有选中或待提交的牌")
    board = discover(image)
    cards = board.read_current_hand(image)
    names = [c.name for c in cards]
    if len(names) != len(state["cards"]) or any(not identify(name) for name in names):
        raise ValueError("桥读取的牌名或手牌数量尚未与活动页对齐")
    named = Counter(c["name"] for c in state["cards"] if c["name"])
    if named - Counter(names):
        raise ValueError("Anomaly 与桥读到的手牌名称有冲突")
    # On this page each unraised card has a printed footer along the same band.
    if not state["selection_known"]:
        footers = [card.label_point for card in cards]
        if not all(footers) or max(p[1] for p in footers)-min(p[1] for p in footers) > image.height*.023:
            raise ValueError("手牌尚未放平，等待核对已有选中态")
    possible = []
    for slot, card in enumerate(cards, 1):
        entry = identify(card.name, "building")
        if (entry and names.count(card.name) == 1 and BUILD.get(card.name, ())[:2] == (1, 1)
                and (entry.raw.get("BuildWidth"), entry.raw.get("BuildHeight")) == (1, 1)):
            possible.append((entry.raw.get("BaseCapacity", 0), -slot, card.name))
    if not possible:
        raise ValueError("手中没有可唯一核对的单格建筑")
    _, minus_slot, name = max(possible)
    table = board.table
    occupied = table.changed_tiles(image, board.reference)
    terrain = state["terrain"]
    free = [xy for xy in table.buildable - occupied
            if terrain.get(cell_name(xy)) in (None, "普通地", "高价值")]
    if not free:
        raise ValueError("当前九宫格没有核实为空的可建位置")
    cell = min(free, key=lambda xy: (terrain.get(cell_name(xy)) != "高价值", cell_name(xy)))
    note = dict(ticket=uuid4().hex, name=name, slot=-minus_slot, hand=names,
                cell=cell_name(cell), occupied=sorted(map(cell_name, occupied)),
                terrain=terrain.get(cell_name(cell)), wallet=state["wallet"])
    return Placement(board, cards, Move(name, *cell), occupied, note)


def bind_window(pid, cancel, arm):
    readers()
    from window import Window, user, window_pid

    class PlacementWindow(Window):
        def bounds(self):
            if cancel.is_set():
                raise InterruptedError("已停止桥接放牌")
            return super().bounds()

        def play(self, point, target, drag=False, on_pick=None):
            self.check_input_level()
            self.bounds()
            point = arm(self.capture(), target)
            return super().play(point, target, drag=drag, on_pick=on_pick)

        def click(self, point):
            self.move(point)
            self.click_hovered(point)

    hwnd = user.GetForegroundWindow()
    if not hwnd or window_pid(hwnd) != pid:
        raise ValueError("等待目标游戏回到前台")
    return PlacementWindow(hwnd)


def readback(state, image, note, frame):
    """Compare a fresh foreground observation with the outstanding placement."""
    if not hand_page(state):
        return "unknown"
    for key in ("run", "layout"):
        if note.get(key) is not None and note[key] != state[key]:
            return "unknown"
    known_widgets = set(note.get("hand_widgets", ()))
    if not known_widgets.intersection(c["widget"] for c in state["cards"] if c["widget"]):
        return "unknown"
    readers()
    from auto_board import discover
    board = discover(image)
    cards = board.read_current_hand(image)
    names = [c.name for c in cards]
    remaining = Counter(names)
    expected = Counter(note["hand"])
    expected.subtract([note["name"]])
    if len(names) != len(state["cards"]):
        return "unknown"
    current = set(map(cell_name, board.table.changed_tiles(image, board.reference)))
    prior = set(note["occupied"])
    if remaining == +expected and prior <= current and note["cell"] in current-prior:
        return "placed"
    footers = [c.label_point for c in cards]
    if (names == note["hand"] and frame == note.get("frame") and current == prior
            and not state["selected"] and not state["buttons"]["pending_play"] and all(footers)
            and max(p[1] for p in footers)-min(p[1] for p in footers) <= image.height*.023):
        return "unchanged"
    return "unknown"


def face_point(image, proposal, target):
    from vision import card_boxes
    session = proposal.session
    if not session.table.in_round(image,session.reference):
        raise ValueError("选牌前棋盘或画面已变化")
    if session.table.changed_tiles(image,session.reference) != proposal.occupied:
        raise ValueError("选牌前地块占用已变化")
    intended = session.table.centers[proposal.move.x, proposal.move.y]
    if tuple(target) != tuple(intended):
        raise ValueError("桥与策略的目标格不一致")
    cards = session.read_current_hand(image)
    if [c.name for c in cards] != proposal.note["hand"]:
        raise ValueError("选牌前手牌顺序已变化")
    x,y = cards[proposal.note["slot"]-1].center
    boxes = sorted(card_boxes(image,session.table.hand))
    containing = [i for i,(l,t,r,b) in enumerate(boxes,1) if l+8 < x < r-8 and t+8 < y < b-8]
    if len(boxes) != len(cards) or containing != [proposal.note["slot"]]:
        raise ValueError("未能在目标槽位内核实唯一牌面中心")
    return int(x),int(y)


def review_pending(controller, window, marker, state, image, frame):
    from auto_play import read_frame
    note = json.loads(marker.read_bytes())
    result = readback(state, image, note, frame)
    if result == "placed":
        controller.log("bridge_verified", recovered=True, **note)
        marker.unlink()
        return f"已复核上一笔：{note['name']}离手，{note['cell']} 出现建筑"
    if result == "unchanged" and not controller.cancel.wait(.65):
        _, check = controller.request("scan")
        if check and readback(read_frame(check),window.capture(),note,check.get("frame")) == "unchanged":
            controller.log("bridge_unchanged", **note)
            marker.unlink()
            return f"已复核上一笔：{note['name']}仍在手中，{note['cell']} 仍为空。本次核对结束"
    return f"上次放置尚未核实（{note['name']} → {note['cell']}），已停止重复输入"


def run(controller, single=True):
    # Tk can initialize process-wide DPI before the bridge imports window.py.
    import ctypes
    set_context = ctypes.windll.user32.SetThreadDpiAwarenessContext
    set_context.argtypes = [ctypes.c_void_p]
    set_context.restype = ctypes.c_void_p
    previous = set_context(-4)
    try:
        return run_foreground(controller, single)
    finally:
        if previous:
            set_context(previous)


def run_foreground(controller, single):
    marker = controller.dir / "bridge-placement-pending.json"
    if not controller.allow_pointer:
        return "桥接放牌需要前台鼠标；当前启用了无鼠标模式"
    if controller.pending:
        return "上一笔宿主动作仍待核对，桥未发出输入"
    if not (VISUAL_HELPER / "auto_board.py").is_file():
        return "缺少现有摆牌桥的 auto_board.py"
    from auto_play import read_frame
    confirmed = 0
    last = "尚未取得活动快照"
    deadline = time.monotonic() + 60
    while not controller.cancel.is_set() and time.monotonic() < deadline:
        for event in controller.feed.poll():
            if event["event"] == "request":
                return "观测到其他插件正在操作本局，桥已停止"
        _, catalog = controller.request("scan")
        if not catalog or not catalog.get("frame"):
            last = "等待 Anomaly 提供本局控件"
        else:
            state = read_frame(catalog)
            if not hand_page(state):
                return f"当前不在手牌页，桥已停止（本次确认 {confirmed} 张）"
            def arm(latest, target):
                if controller.cancel.is_set():
                    raise InterruptedError("已停止桥接放牌")
                if any(event["event"] == "request" for event in controller.feed.poll()):
                    raise InterruptedError("另一策略已开始操作")
                point = face_point(latest, proposal, target)
                proposal.note.update(card_point=list(point), cell_point=list(map(int,target)), client_size=list(latest.size))
                with marker.open("x", encoding="utf-8") as f:
                    json.dump(proposal.note, f, ensure_ascii=False)
                controller.log("bridge_input", **proposal.note)
                return point

            window = None
            try:
                window = bind_window(controller.feed.pid, controller.cancel, arm)
                image = window.capture()
                window.size = image.size
                if marker.exists():
                    return review_pending(controller,window,marker,state,image,catalog["frame"])
                proposal = plan(state, image)
                proposal.note.update(frame=catalog["frame"], run=state["run"], layout=state["layout"],
                                     hand_widgets=[c["widget"] for c in state["cards"] if c["widget"]])
                _, fresh = controller.request("scan")
                if not fresh or fresh.get("frame") != catalog["frame"]:
                    raise ValueError("放牌前活动控件已变化，正在重新读取")
                label = f"第 {proposal.note['slot']} 张{proposal.move.name} → {proposal.note['cell']}"
                controller.notify("桥接放牌 · " + label)
                placed = proposal.session.play_move(window, image, proposal.cards, proposal.move,
                                                    proposal.occupied, {}, controller.notify)
                # play_move returns only after checking both hand removal and board occupancy.
                if not placed or not marker.exists():
                    raise RuntimeError("桥没有记录输入，无法核实本次放牌")
                controller.log("bridge_verified", recovered=False, **proposal.note)
                marker.unlink()
                confirmed += 1
                if single:
                    return "已核实落位 · " + label
                deadline = time.monotonic() + 60
                continue
            except (ValueError, RuntimeError, OSError) as exc:
                if marker.exists():
                    controller.log("bridge_wait", reason=str(exc))
                    if window is not None and not controller.cancel.is_set():
                        try:
                            _, latest = controller.request("scan")
                            if latest:
                                return review_pending(controller,window,marker,read_frame(latest),
                                                      window.capture(),latest.get("frame"))
                        except (ValueError, RuntimeError, OSError):
                            pass
                    return "桥接输入已登记，落位待核对 · " + str(exc)
                last = str(exc)
        controller.notify(last)
        controller.cancel.wait(.45)
    return f"桥接已停止（本次确认 {confirmed} 张）· {last}"
