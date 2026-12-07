"""Resolve the two IDs of a targeted effect and use the game's ordinary card-to-tile gesture."""
import json
from pathlib import Path
import subprocess
import sys
import time


def submit(channel,view,action,ticket):
    source,target=action["arguments"]
    hand=view["board"]["hand"]
    c,=[r for r in hand if r["id"]==source]
    b,=[r for r in view["board"]["buildings"] if r["id"]==target]
    if c.get("empower_type")!=action["effect_type"] or not c.get("name") or not b.get("name"):
        raise ValueError("目标或特效类型未能核对")
    request=dict(channel=str(channel),identity=view["identity"],source=source,target=target,
                 name=c["name"],hand=[r["name"] for r in hand],cell=[b["GridX"],b["GridY"]])
    proc=subprocess.run([sys.executable,"-B","-X","utf8",str(Path(__file__).resolve())],
                        input=json.dumps(request),capture_output=True,text=True,encoding="utf8",timeout=75,
                        creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    if proc.returncode:
        raise ValueError((proc.stderr.strip() or proc.stdout.strip() or "目标手势未获确认")[-600:])
    receipt=json.loads(proc.stdout.splitlines()[-1])
    return dict(receipt,op="target_effect",ticket=ticket,source_instance=source,target_instance=target)


def source_point(boxes,names,expected,source):
    if expected.count(source)!=1:
        raise ValueError(f"手牌中有{expected.count(source)}张{source}，牌名无法区分实例")
    if len(boxes)!=len(expected) or len(names)!=len(expected):
        raise ValueError(f"快照有{len(expected)}张手牌，画面读到{len(boxes)}个牌框和{len(names)}个牌名")
    if len(names)==1 and names[0] in (source,"?",""):
        idx=0
    else:
        if sorted(names)!=sorted(expected) or names.count(source)!=1:
            raise ValueError("可见牌名与本帧实例不对应")
        idx=names.index(source)
    l,t,r,b=boxes[idx]
    return (int((l+r)/2),int((t+b)/2))


def labeled_source(frame, req):
    from visual_actions import readers
    name = req["name"]
    if req["hand"].count(name) != 1:
        return None
    _, _, read = readers()
    hand = read(frame, checkpoint={"phase":"Playing"}, captured_at=None, evidence="game_client",
                hwnd=None, foreground=True, include_label_regions=True)
    names = hand.get("hand_slots") or []
    if hand.get("hand_view") != "对局候选" or names.count(name) != 1 or len(names) > len(req["hand"]):
        return None
    matches = [w for w in hand["widgets"].get("hand_labels", [])
               if w.get("name") == name and w.get("position") == names.index(name) + 1]
    if len(matches) != 1:
        return None
    l,t,r,b = matches[0]["visible_rect"]
    if 0 <= l < r <= frame.width and 0 <= t < b <= frame.height:
        return ((l+r)//2, (t+b)//2)
    return None


def target_points(window, req, check):
    from auto_board import GRID, hand_hud, locate_camera
    from vision import card_boxes, grid_centers, read_hand, same_boxes

    x, y = req["cell"]
    cell = (y-2, x-2)
    for attempt in range(5):
        if attempt:
            time.sleep(.2)
        check()
        frame = window.capture()
        hud = hand_hud(frame)
        cam = locate_camera(frame) if hud else None
        if not cam:
            reason = "无法定位手牌栏或棋盘镜头"
            continue
        boxes = sorted(card_boxes(frame, hud[0]))
        names = [req["name"]] if len(boxes)==len(req["hand"])==1 else [
            card.name for card in read_hand(frame,hud[0],set(req["hand"]))]
        label = None
        try:
            source_point(boxes,names,req["hand"],req["name"])
        except ValueError as exc:
            reason = str(exc)
            label = labeled_source(frame, req)
            if label is None:
                continue
        anchors = [cam.pixel(p,frame.size) for p in GRID]
        target = tuple(map(int,grid_centers(anchors,3,3,[cell])[cell]))
        time.sleep(.12)
        again = window.capture()
        if not cam.stable(again):
            reason = "两帧之间棋盘镜头仍在移动"
            continue
        hud = hand_hud(again)
        if not hud:
            reason = "第二帧未读到手牌栏"
            continue
        if label is not None:
            source = labeled_source(again, req)
            if source is None or max(abs(a-b) for a,b in zip(label,source)) > 3:
                reason = "两帧未能核实同一张客流或特效牌的标题位置"
                continue
        else:
            latest = sorted(card_boxes(again,hud[0]))
            if not same_boxes(boxes,latest):
                reason = "两帧之间手牌位置仍在移动"
                continue
            source = source_point(latest,names,req["hand"],req["name"])
        if not (0<target[0]<again.width and 0<target[1]<hud[0][1]):
            reason = "目标格不在当前可见棋盘内"
            continue
        check()
        return source, target
    raise ValueError(reason)


def gesture(req):
    # Keep the visual reader's planner module separate from the policy's frozen planner.
    import ctypes
    from result_screen import focus_game_client
    from scene_view import newest_artifact
    from visual_actions import readers
    readers()
    from window import Window,user,window_pid
    channel=Path(req["channel"])
    pid=int(channel.name.split("-",1)[0])
    ident=req["identity"]
    if ident["host"]!=channel.name:
        raise ValueError("目标宿主已变化")
    def check():
        latest=newest_artifact(channel)
        if latest is None:
            raise ValueError("找不到绑定快照")
        a=json.loads(latest.read_bytes())
        s=a["state"]
        if (a.get("host")!=channel.name or a.get("ticket")!=ident["ticket"] or s["revision"]!=ident["revision"]
                or s["CurrentPhase"]!=2 or not any(c.get("InstanceID")==req["source"] for c in s["HandCardsDetail"])
                or not any(c["Building"].get("InstanceID")==req["target"] and [c["GridX"],c["GridY"]]==req["cell"]
                           for c in s["GridBuildingsDetail"])):
            raise ValueError("牌、目标建筑或修订已变化")
    dpi=ctypes.windll.user32.SetThreadDpiAwarenessContext
    dpi.argtypes=[ctypes.c_void_p]
    dpi.restype=ctypes.c_void_p
    previous=dpi(-4)
    try:
        check()
        focus_game_client(pid)
        deadline=time.monotonic()+8
        while not user.GetForegroundWindow() or window_pid(user.GetForegroundWindow())!=pid:
            if time.monotonic()>=deadline:
                raise ValueError("游戏窗口尚未在前台")
            time.sleep(.15)
        window=Window(user.GetForegroundWindow())
        try:
            window.size=window.capture().size
            source,target=target_points(window,req,check)
        except (ValueError,RuntimeError) as exc:
            return dict(status="not_sent",route="visible_target_drag",reason=str(exc))
        window.play(source,target,drag=True)
        return dict(status="submitted",route="visible_target_drag",grid=req["cell"],source_point=source,target_point=target)
    finally:
        if previous:
            dpi(previous)


if __name__=="__main__":
    try:
        print(json.dumps(gesture(json.load(sys.stdin))))
    except Exception as exc:
        print(str(exc),file=sys.stderr)
        sys.exit(1)
