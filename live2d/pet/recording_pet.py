"""Elyms' on-screen commentary. Game producers supply observable decisions and results."""
import base64
import json
import threading
import time
from collections import deque
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont

from pet_motion import ACTING, COLS, COUNT, FPS, MOTION_DIR, TILE, system_gaze, loop_start, motion_frame, playback_key

ROOT = Path(__file__).resolve().parent
POSES = {
    "idle": "待机", "think": "正在思考", "plan": "正在寻找策略",
    "library": "正在查询知识库", "ask": "正在询问 GPT", "win": "通关！",
    "ready": "拿牌", "play": "出牌",
    "sl": "正在撬动SL按钮", "stunned": "呆住了",
}
SIZE = (640, 270)
REST = ("idle", "我在，随时可以开局。")


class Commentary:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.revision = 0
        self.cue = REST
        self.upcoming = deque()
        self.since = float("-inf")
        self.pose_since = self.clock()
        self.idle_intro = True

    def advance(self, now):
        while self.upcoming and self.upcoming[0][0] <= now:
            self.since, cue = self.upcoming.popleft()
            if cue[0] != self.cue[0]:
                self.pose_since = self.since
                self.idle_intro = False
            self.cue = cue
            self.revision += 1

    def action(self, pose, text):
        """Publish a solver/input phase immediately, discarding superseded narration."""
        if pose not in POSES:
            raise ValueError(pose)
        with self.lock:
            now = self.clock()
            self.upcoming.clear()
            if self.cue != (pose, text):
                self.upcoming.append((now, (pose, text)))
                self.advance(now)

    def say(self, pose, text):
        if pose not in POSES:
            raise ValueError(pose)
        with self.lock:
            now = self.clock()
            self.advance(now)
            start, latest = self.upcoming[-1] if self.upcoming else (self.since, self.cue)
            if latest == (pose, text):
                return
            if pose in ("ask", "win", "sl", "stunned") or latest[0] == "ask":
                self.upcoming.clear()
                start = now
            else:
                if len(self.upcoming) >= 2:
                    self.upcoming.pop()
                    start, latest = self.upcoming[-1]
                hold = 2.8 if latest[0] in ("win", "sl", "stunned") else 1.5
                start = max(now, start + hold)
            self.upcoming.append((start, (pose, text)))
            self.advance(now)

    def snapshot(self):
        return self.playback()[:3]

    def playback(self):
        return self.animation()[:4]

    def animation(self):
        with self.lock:
            now = self.clock()
            self.advance(now)
            return self.revision, *self.cue, now - self.pose_since, self.idle_intro


@lru_cache(maxsize=len(POSES))
def portrait(pose):
    # A key pose from the same artwork used by the live player.
    if pose in ACTING:
        return motion_frame(*playback_key(pose, 2.0, idle_intro=False))
    return motion_frame(pose, {"idle":0, "win":13}.get(pose,17))


@lru_cache(maxsize=12)
def font(size, bold=False):
    return ImageFont.truetype("msyhbd.ttc" if bold else "msyh.ttc", size)


def wrap(text, face, width):
    lines, line = [], ""
    for char in text:
        if char == "\n" or (line and face.getlength(line + char) > width):
            lines.append(line)
            line = ""
        if char != "\n":
            line += char
    if line:
        lines.append(line)
    return lines


@lru_cache(maxsize=32)
def bubble(pose, text):
    im = Image.new("RGBA", (402, 214))
    if not text:
        return im
    d = ImageDraw.Draw(im)
    for size in (23, 21, 19, 17):
        face = font(size)
        lines = wrap(text, face, 335)
        if len(lines) <= 4:
            break
    if len(lines) > 4:
        lines = lines[:4]
        lines[-1] = lines[-1][:-1] + "…"
    bottom = 67 + len(lines) * (size+7)
    fill = "#F6FAFF"
    d.rounded_rectangle((19, 9, 398, bottom+5), 20, fill=(12, 25, 59, 125))
    d.rounded_rectangle((16, 4, 395, bottom), 20, fill=fill, outline="#8FA2D3", width=2)
    d.polygon([(18, 47), (2, 62), (18, 66)], fill="#8FA2D3")
    d.polygon([(19, 49), (5, 62), (19, 64)], fill=fill)
    d.text((37, 14), "曳尔沐", font=font(21, True), fill="#20325F")
    title = POSES[pose]
    accent = "#49388D" if pose != "win" else "#85500D"
    chip = "#E9E6FB" if pose != "win" else "#FFEBBC"
    d.rounded_rectangle((124, 15, 148+font(16, True).getlength(title), 42), 12, fill=chip)
    d.text((136, 17), title, font=font(16, True), fill=accent)
    d.line((37, 51, 369, 51), fill="#D7E2EE", width=1)
    for i, line in enumerate(lines):
        d.text((37, 57+i*(size+7)), line, font=face, fill="#192744")
    return im


def png(im):
    output = BytesIO()
    im.save(output, format="PNG")
    return output.getvalue()


@lru_cache(maxsize=len(POSES))
def portrait_png(pose):
    return png(portrait(pose))


@lru_cache(maxsize=32)
def bubble_url(pose, text):
    return "data:image/png;base64," + base64.b64encode(png(bubble(pose, text))).decode("ascii")


def frame(pose, text, elapsed=0):
    im = Image.new("RGBA", SIZE)
    im.alpha_composite(motion_frame(*playback_key(pose, elapsed)), (0, 27))
    im.alpha_composite(bubble(pose, text), (227, 17))
    return im


def start_obs(feed, port=18756):
    class OverlayRequest(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            mime = "application/json"
            if url.path == "/state":
                rev, pose, text, age, intro = feed.animation()
                if url.query == f"after={rev}":
                    self.send_response(204)
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                body = json.dumps(dict(rev=rev, pose=pose, age=age, paused=getattr(feed, "paused", False),
                                       idleIntro=intro, fps=FPS, count=COUNT,
                                       cols=COLS, tile=TILE, loopStart=loop_start(pose), acting=ACTING.get(pose),
                                       bubble=bubble_url(pose, text))).encode()
            elif url.path == "/":
                mime, body = "text/html; charset=utf-8", (ROOT / "elyms-overlay.html").read_bytes()
            elif url.path.startswith("/pose/") and url.path[6:] in POSES:
                mime, body = "image/png", portrait_png(url.path[6:])
            elif url.path == "/gaze":
                mime, body = "application/json", json.dumps(system_gaze()).encode("ascii")
            elif url.path.startswith("/cels/") and url.path[6:] in POSES:
                mime, body = "image/png", (MOTION_DIR / "cels" / (url.path[6:] + ".png")).read_bytes()
            elif url.path.startswith("/motion/") and url.path[8:] in POSES:
                mime, body = "image/webp", (MOTION_DIR / (url.path[8:] + ".webp")).read_bytes()
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), OverlayRequest)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .1}, daemon=True).start()
    return server


class PetControls:
    def __init__(self, root, bar, port=18756, manual_clear=False):
        import tkinter as tk
        from tkinter import ttk
        self.root, self.port = root, port
        self.feed = Commentary()
        self.server = self.window = None
        button = ttk.Menubutton(bar, text="录屏桌宠 ▾")
        menu = tk.Menu(button, tearoff=False)
        menu.add_command(label="显示 / 收起曳尔沐", command=self.toggle)
        menu.add_command(label="复制 OBS 浏览器源地址", command=self.copy_obs)
        menu.add_command(label="预览桌宠动作", command=lambda: preview_poses(self.root))
        if manual_clear:
            menu.add_command(label="标记画面未通关", command=lambda: self.feed.say("stunned", "啊……这次没过。"))
            menu.add_command(label="标记画面已通关", command=lambda: self.feed.say("win", "过啦！这一关已经达标。"))
        button.configure(menu=menu)
        button.pack(side="right", padx=3)
        root.bind("<Destroy>", self.close, add="+")

    def close(self, event):
        if event.widget is self.root and self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def copy_obs(self):
        from tkinter import messagebox
        try:
            if not self.server:
                self.server = start_obs(self.feed, self.port)
        except OSError as exc:
            messagebox.showerror("录屏桌宠", f"本机录制地址未能开启。{exc}", parent=self.root)
            return
        address = f"http://127.0.0.1:{self.server.server_port}/"
        self.root.clipboard_clear()
        self.root.clipboard_append(address)
        messagebox.showinfo("录屏桌宠", f"地址已复制　{address}\n在 OBS 添加浏览器源，宽 640、高 270。", parent=self.root)

    def toggle(self):
        import tkinter as tk
        from PIL import ImageTk
        if self.window is not None and self.window.winfo_exists():
            self.window.destroy()
            self.window = None
            return
        win = self.window = tk.Toplevel(self.root)
        key = "#ff00f5"
        win.title("曳尔沐 · 录屏桌宠")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=key)
        win.attributes("-transparentcolor", key)
        win.geometry(f"480x203+20+{max(0,win.winfo_screenheight()-290)}")
        canvas = tk.Canvas(win, bg=key, highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        sprite = canvas.create_image(0, 0, anchor="nw")
        card = canvas.create_image(170, 13, anchor="nw")
        canvas.coords(sprite, 0, 20)
        revision, last_frame = -1, None
        def paint():
            nonlocal revision, last_frame
            rev, pose, text, elapsed, intro = self.feed.animation()
            if rev != revision:
                revision = rev
                canvas.bubble = ImageTk.PhotoImage(bubble(pose,text).resize((302,161), Image.Resampling.LANCZOS))
                canvas.itemconfigure(card, image=canvas.bubble)
            look = system_gaze() if pose == "idle" else None
            keyframe = playback_key(pose, elapsed, look, idle_intro=intro)
            if last_frame != keyframe:
                last_frame = keyframe
                tile = motion_frame(*keyframe).resize((180,180), Image.Resampling.LANCZOS)
                canvas.portrait = ImageTk.PhotoImage(tile, master=win)
                canvas.itemconfigure(sprite, image=canvas.portrait)
            win.paint_timer = win.after(1000 // FPS, paint)
        def stop(event):
            if event.widget is win:
                win.after_cancel(win.paint_timer)
        win.bind("<Destroy>", stop)
        def press(e):
            canvas.drag = e.x_root-win.winfo_x(), e.y_root-win.winfo_y()
        def drag(e):
            dx,dy = canvas.drag
            win.geometry(f"{e.x_root-dx:+d}{e.y_root-dy:+d}")
        canvas.bind("<Button-1>", press)
        canvas.bind("<B1-Motion>", drag)
        canvas.bind("<Button-3>", lambda _: self.toggle())
        paint()


def preview_poses(root):
    """Preview production cels independently of ongoing solver commentary."""
    import tkinter as tk
    from tkinter import ttk
    from PIL import ImageTk

    win = tk.Toplevel(root)
    win.title("曳尔沐 · 动作预览")
    face = tk.Label(win, bg="#eeeaf5", borderwidth=0, highlightthickness=0, padx=0, pady=0)
    face.pack(padx=18, pady=12)
    buttons = ttk.Frame(win, padding=(8, 0, 8, 10))
    buttons.pack()
    pose = "idle"
    intro = True
    since = time.monotonic()
    last = None
    timer = None

    def select(name):
        nonlocal pose, since, intro
        if name != pose:
            intro = False
            pose, since = name, time.monotonic()

    for i, (name, title) in enumerate(POSES.items()):
        ttk.Button(buttons, text=title, command=lambda n=name: select(n)).grid(
            row=i//4, column=i%4, sticky="ew", padx=2, pady=2)

    def paint():
        nonlocal last, timer
        look = system_gaze() if pose == "idle" else None
        key = playback_key(pose, time.monotonic()-since, look, idle_intro=intro)
        if key != last:
            face.portrait = ImageTk.PhotoImage(motion_frame(*key), master=win)
            face.configure(image=face.portrait)
            last = key
        timer = win.after(1000//FPS, paint)

    def close(event):
        if event.widget is win and timer is not None:
            win.after_cancel(timer)
    win.bind("<Destroy>", close)
    paint()
    return win
