"""Move one strategy card through a user-marked visible game window, then verify the full rack."""
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
from time import monotonic
from uuid import uuid4

from PIL import Image, ImageChops, ImageStat

from n10_run import fresh_artifact, policy_view
from result_screen import focus_game_client, visible_client
from scene_view import Tables


def rack_order(view):
    board = view["board"]
    rows = board.get("jokers")
    if not isinstance(rows, list) or (board.get("observed") or {}).get("jokers") is False:
        raise ValueError("快照缺少完整策略栏")
    order = [r.get("id") for r in rows if isinstance(r, dict)]
    if (len(order) != len(rows) or len(order) < 2 or not all(isinstance(uid, str) and uid for uid in order)
            or len(set(order)) != len(order)):
        raise ValueError("需要至少两张实例身份唯一的策略牌")
    if any("SlotIndex" in row and (type(row["SlotIndex"]) is not int or row["SlotIndex"] != index)
           for index, row in enumerate(rows)):
        raise ValueError("策略栏数组顺序与导出的槽号不符")
    return order


def expected_order(before, source, destination):
    if (type(source) is not int or type(destination) is not int or source == destination
            or not 0 <= source < len(before) or not 0 <= destination < len(before)):
        raise ValueError("请选择不同的起点槽位和目标槽位")
    result = list(before)
    result.insert(destination, result.pop(source))
    return result


def _context(view):
    identity = view["identity"]
    level = view["level"]
    return identity.get("host"), identity.get("run_id"), identity.get("phase"), level.get("act"), level.get("floor")


def check_before(before, fresh):
    initial = before["identity"].get("revision")
    if (not before["identity"].get("host") or before["identity"].get("phase") not in (1,2,4,5)
            or type(initial) is not int or initial < 0
            or type(fresh["identity"].get("revision")) is not int or initial != fresh["identity"]["revision"]
            or _context(before) != _context(fresh) or rack_order(before) != rack_order(fresh)
            or fresh["legal"].get("CanReorderJokers") is not True):
        raise ValueError("局面、修订、完整策略栏或换位资格已变化，请重新选点")


def move_outcome(before, after, target):
    orig_rev = before["identity"].get("revision")
    now_rev = after["identity"].get("revision")
    try:
        actual = rack_order(after)
    except ValueError:
        actual = None
    ok = (bool(before["identity"].get("host")) and _context(before) == _context(after)
          and type(orig_rev) is int and type(now_rev) is int and now_rev > orig_rev
          and actual == target)
    return {"status": "observed" if ok else "unverified", "before_revision": orig_rev,
            "after_revision": now_rev, "expected_order": target, "actual_order": actual}


def _hwnd(pid):
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetForegroundWindow.restype = wintypes.HWND
    hwnd = user.GetForegroundWindow()
    owner = wintypes.DWORD()
    user.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(owner))
    cls = ctypes.create_unicode_buffer(128)
    user.GetClassNameW(wintypes.HWND(hwnd), cls, len(cls))
    return hwnd if hwnd and owner.value == pid and cls.value == "UnrealWindow" else None


def _focus(pid, stop):
    focus_game_client(pid)
    deadline = monotonic() + 1.2
    while not stop.is_set() and monotonic() < deadline:
        hwnd = _hwnd(pid)
        if hwnd:
            return hwnd
        stop.wait(.05)
    raise ValueError("未能恢复已绑定游戏窗口的前台焦点")


def _frame(pid, hwnd):
    if _hwnd(pid) != hwnd:
        raise ValueError("前台游戏窗口已变化")
    image = visible_client(pid)
    if image is None or _hwnd(pid) != hwnd:
        raise ValueError("游戏窗口截图失败")
    return image.convert("RGB")


def same_points(before, fresh, points):
    if before.size != fresh.size or len(points) != 2 or points[0] == points[1]:
        return False
    w, h = before.size
    for x, y in points:
        if not 0 <= x < w or not 0 <= y < h:
            return False
        box = (max(0,x-24), max(0,y-24), min(w,x+25), min(h,y+25))
        a, b = before.crop(box).convert("RGB"), fresh.crop(box).convert("RGB")
        if max(ImageStat.Stat(a).stddev) < 5:
            return False
        if max(ImageStat.Stat(ImageChops.difference(a,b)).mean) > 10:
            return False
    return True


def _drag(pid, hwnd, size, points, stop):
    """Send one ordinary left-button drag and always release the button."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    def move(point):
        if stop.is_set():
            raise InterruptedError("已停止调序")
        if _hwnd(pid) != hwnd or visible_client(pid, point, size) is None:
            raise ValueError("拖动路径离开了当前游戏窗口")
    source, target = points
    if user.GetAsyncKeyState(1) & 0x8000:
        raise ValueError("鼠标左键仍被按住")
    move(source)
    if _hwnd(pid) != hwnd:
        raise ValueError("前台窗口已变化")
    user.mouse_event(0x0002, 0, 0, 0, 0)
    try:
        stop.wait(.12)
        for step in range(1, 14):
            move(tuple(round(a+(b-a)*step/13) for a,b in zip(source,target)))
            stop.wait(.022)
    finally:
        user.mouse_event(0x0004, 0, 0, 0, 0)


def prepare(channel, stop, use_draw_order):
    from black_feather_n10 import recommend
    pid = int(channel.name.split("-", 1)[0])
    hwnd = _focus(pid, stop)
    tables = Tables()
    view = policy_view(fresh_artifact(channel, stop), tables, use_draw_order, declared=True)
    check_before(view, view)
    frame = _frame(pid, hwnd)
    decision = recommend(view)
    if decision.get("identity_source") is None:
        raise ValueError(decision["reason"])
    suggestion = decision.get("suggestion") or {}
    action = decision.get("action") or {}
    if action.get("op") == "move_joker":
        moving, anchor, after, *order = action["arguments"]
        source = order.index(moving)
        target = order.index(anchor)
        destination = target - int(source < target) + int(after)
        suggestion = {"op": "move_joker", "from_slot": source, "to_slot": destination}
    return {"image": frame, "before": view, "hwnd": hwnd, "pid": pid,
            "suggestion": suggestion if suggestion.get("op") == "move_joker" else {},
            "identity_source": decision["identity_source"], "tables": tables}


def execute(channel, setup, source, destination, points, stop, path, draw_mode):
    before = setup["before"]
    target = expected_order(rack_order(before), source, destination)
    start = before["identity"]
    record = {"event":"rack_outcome", "ticket":uuid4().hex, "op":"move_joker",
              "route":"visible_game_drag", "host":start["host"], "observation_ticket":start.get("ticket"),
              "moving_instance_id":target[destination], "from_slot":source, "to_slot":destination,
              "before_order":rack_order(before), "before_revision":start["revision"], "expected_order":target,
              "character":"Character_02", "difficulty":10, "setup_source":setup.get("identity_source"),
              "status":"not_sent"}
    path.parent.mkdir(parents=True,exist_ok=True)
    def write():
        record["at"] = datetime.now(timezone.utc).isoformat()
        with path.open("a",encoding="utf-8") as stream:
            stream.write(json.dumps(record,ensure_ascii=False,allow_nan=False) + "\n")
    try:
        if _focus(setup["pid"], stop) != setup["hwnd"]:
            raise ValueError("游戏窗口已切换")
        def read():
            return policy_view(fresh_artifact(channel,stop),setup["tables"],draw_mode,declared=True)
        check_before(before, read())
        live = _frame(setup["pid"], setup["hwnd"])
        if not same_points(setup["image"], live, points):
            raise ValueError("起点或落点图像已变化或缺少可辨认纹理，请重选")
        record.update(event="rack_attempt", status="unverified", points=points, client_size=live.size)
        write()
        record["event"] = "rack_outcome"
        _drag(setup["pid"],setup["hwnd"],live.size,points,stop)
        for delay in (.25,.6,1.2):
            if stop.wait(delay):
                break
            after = read()
            record.update(move_outcome(before,after,target), after_ticket=after["identity"].get("ticket"))
            if record["status"] == "observed":
                break
    except Exception as exc:
        record["reason"] = str(exc)
    write()
    return record


def choose_points(parent, setup, accept, cancel):
    import tkinter as tk
    from tkinter import ttk
    from PIL import ImageTk
    image = setup["image"]
    view = setup["before"]
    rack = view["board"]["jokers"]
    order = rack_order(view)
    dlg = tk.Toplevel(parent)
    dlg.title("标定策略牌拖动")
    dlg.transient(parent.winfo_toplevel())
    dlg.grab_set()
    tip = tk.StringVar(value="先点要拖动的策略牌，再点希望松开鼠标的位置。")
    ttk.Label(dlg,textvariable=tip).pack(anchor="w",padx=6,pady=4)
    controls = ttk.Frame(dlg)
    controls.pack(anchor="w",padx=6)
    labels = [f"{i+1} · {r.get('name') or r.get('card')} · {r['id'][-6:]}" for i,r in enumerate(rack)]
    picks = []
    suggestion = setup["suggestion"]
    for title, default in (("移动",suggestion.get("from_slot",0)),("移后槽位",suggestion.get("to_slot",1))):
        ttk.Label(controls,text=title).pack(side="left")
        box=ttk.Combobox(controls,values=labels,state="readonly",width=25)
        box.current(default if type(default) is int and 0 <= default < len(labels) else 0)
        box.pack(side="left",padx=4)
        picks.append(box)
    size = (max(320, dlg.winfo_screenwidth()*3//4), max(220, dlg.winfo_screenheight()*2//3))
    preview = image.copy()
    preview.thumbnail(size,Image.Resampling.LANCZOS)
    photo = ImageTk.PhotoImage(preview)
    canvas = tk.Canvas(dlg,width=preview.width,height=preview.height,highlightthickness=0)
    canvas.image = photo
    canvas.create_image(0,0,anchor="nw",image=photo)
    canvas.pack()
    points = []
    def reset(_event=None):
        points.clear()
        canvas.delete("marker")
        tip.set("先点要拖动的策略牌，再点希望松开鼠标的位置。")
    def mark(event):
        if len(points)==2:
            reset()
        points.append((min(image.width-1,event.x*image.width//preview.width),
                       min(image.height-1,event.y*image.height//preview.height)))
        canvas.create_oval(event.x-6,event.y-6,event.x+6,event.y+6,
                           outline=("cyan","orange")[len(points)-1],width=3,tags="marker")
        tip.set("请点拖动的落点。" if len(points)==1 else "检查起点、落点以及移动后的目标槽位。")
    def close():
        dlg.destroy()
        cancel()
    def submit():
        try:
            src, dst = (box.current() for box in picks)
            expected_order(order,src,dst)
            if len(points)!=2 or points[0]==points[1]:
                raise ValueError("请选择两个不同位置")
        except ValueError as error:
            tip.set(str(error))
            return
        dlg.destroy()
        accept(src,dst,points.copy())
    for box in picks:
        box.bind("<<ComboboxSelected>>", reset)
    canvas.bind("<Button-1>",mark)
    bar=ttk.Frame(dlg)
    bar.pack(pady=5)
    ttk.Button(bar,text="拖动一次并核对",command=submit).pack(side="left",padx=5)
    ttk.Button(bar,text="重新选点",command=reset).pack(side="left")
    ttk.Button(bar,text="取消",command=close).pack(side="left",padx=5)
    dlg.protocol("WM_DELETE_WINDOW",close)
    dlg.lift()
    dlg.focus_force()
