"""Tk adapter. All character reactions happen on the panel's existing UI thread."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
import tkinter as tk
from tkinter import ttk

from runtime_paths import PET_ROOT
from pet_alpha import AlphaCanvas
from pet_reactions import Cue, Reactions, REST, SEARCH
from pet_wheel import PetWheel
from pet_replay import EXAMPLES, replay_clip
from scene_view import Tables


def character_window(root, feed, open_wheel):
    from PIL import Image
    from recording_pet import FPS, bubble, motion_frame, playback_key, system_gaze
    win = tk.Toplevel(root)
    win.title("曳尔沐 · 录屏桌宠")
    win.overrideredirect(True)
    win.attributes("-topmost", True)
    win.geometry(f"480x203+20+{max(0,win.winfo_screenheight()-290)}")
    canvas = AlphaCanvas(win,480,203)
    canvas.pack(fill="both",expand=True)
    previous_rev = previous_key = bubble_image = portrait = timer = None

    def paint():
        nonlocal previous_rev, previous_key, bubble_image, portrait, timer
        rev,pose,text,elapsed,intro = feed.animation()
        gaze = system_gaze() if pose=="idle" else None
        key = playback_key(pose,elapsed,gaze,idle_intro=intro)
        if rev != previous_rev or key != previous_key:
            if key != previous_key:
                portrait = motion_frame(*key).resize((180,180),Image.Resampling.LANCZOS)
            if rev != previous_rev:
                bubble_image = bubble(pose,text).resize((302,161),Image.Resampling.LANCZOS) if text else None
            frame = Image.new("RGBA",(480,203))
            frame.alpha_composite(portrait,(0,20))
            if bubble_image is not None:
                frame.alpha_composite(bubble_image,(170,13))
            canvas.present(frame)
            previous_rev,previous_key = rev,key
        timer = win.after(1000//FPS,paint)

    def stop(event):
        if event.widget is win and timer is not None:
            win.after_cancel(timer)
    win.bind("<Destroy>",stop)
    def press(event):
        canvas.drag_offset = event.x_root-win.winfo_x(), event.y_root-win.winfo_y()
    def drag(event):
        dx,dy = canvas.drag_offset
        win.geometry(f"{event.x_root-dx:+d}{event.y_root-dy:+d}")
    canvas.bind("<Button-1>",press)
    canvas.bind("<B1-Motion>",drag)
    canvas.bind("<Button-3>",lambda e:open_wheel(e.x_root,e.y_root))
    canvas.bind("<Double-Button-1>",lambda e:open_wheel(e.x_root,e.y_root))
    try:
        paint()
    except (OSError,tk.TclError):
        win.destroy()
        raise
    return win


class TrainerPet(ttk.Frame):
    def __init__(self, parent, *, execution_only=False):
        super().__init__(parent)
        self.timers = {}
        self.live = self.opened = False
        self.last = REST
        self.until = 0
        self.cue_file = None
        self.source = {}
        self.tables = Tables()
        self.brain = Reactions(self.name)
        self.controls = None
        self.wheel = PetWheel(parent)
        self.started_ns = time.time_ns()
        self.reward_scope = None
        self.label = tk.StringVar(value="曳尔沐")
        self.details = tk.StringVar()
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        ttk.Label(bar, textvariable=self.label).pack(side="left")
        self.preview = ttk.Menubutton(bar, text="换局回放 ▾")
        menu = tk.Menu(self.preview, tearoff=False)
        for i, (label, _, _) in enumerate(EXAMPLES):
            menu.add_command(label=label, command=lambda idx=i: self.play(idx))
        menu.add_separator()
        menu.add_command(label="结束回放", command=self.reset_view)
        self.preview.configure(menu=menu)
        if not execution_only:
            self.preview.pack(side="right")
        root = PET_ROOT
        if (root / "recording_pet.py").is_file():
            sys.path.append(str(root))
            try:
                from recording_pet import PetControls
                wheel=self.wheel
                class WheelControls(PetControls):
                    def toggle(controls):
                        if controls.window is not None and controls.window.winfo_exists():
                            controls.window.destroy()
                            controls.window=None
                            wheel.close()
                        else:
                            controls.window=character_window(controls.root,controls.feed,wheel.open)
                self.controls = WheelControls(self.winfo_toplevel(), bar, port=18757)
                ttk.Button(bar, text="桌宠轮盘", command=self.compact).pack(side="right",padx=3)
            except (ImportError, OSError) as exc:
                self.details.set(f"桌宠资源未载入 · {exc}")
        else:
            self.details.set("桌宠资源未找到 · 可用ELYMS_PET_ROOT指定目录")
        ttk.Label(self, textvariable=self.details, wraplength=720).pack(anchor="w")
        self.bind("<Destroy>", self.destroyed, add="+")
        self.publish(REST)

    def name(self, key):
        return (self.tables.definition(key).get("name") or key) if key else "这张牌"

    def clear_timer(self, key):
        timer = self.timers.pop(key, None)
        if timer is not None:
            self.after_cancel(timer)

    def later(self, key, ms, fn):
        self.clear_timer(key)
        def call():
            self.timers.pop(key, None)
            fn()
        self.timers[key] = self.after(ms, call)

    def destroyed(self, event):
        if event.widget is self:
            self.wheel.close()
            for key in list(self.timers):
                self.clear_timer(key)

    def publish(self, cue, source=None):
        changed = self.last != cue
        self.last, self.until = cue, time.monotonic() + (cue.ttl if cue.text else 0)
        if source is not None:
            self.source = source
        self.label.set("曳尔沐" + ("　" + cue.text if cue.text else ""))
        if self.controls:
            self.controls.feed.action(cue.pose, cue.text)
        if changed and self.cue_file:
            stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            entry = dict(self.source, time=stamp, pose=cue.pose, text=cue.text)
            try:
                self.cue_file.parent.mkdir(exist_ok=True, parents=True)
                with self.cue_file.open("a", encoding="utf8") as stream:
                    stream.write(json.dumps(entry,ensure_ascii=False)+"\n")
            except OSError as exc:
                self.cue_file = None
                self.details.set(f"桌宠时间记录未写入 · {exc}")

    def display(self, cue, source=None):
        self.clear_timer("expire")
        self.publish(cue, source)
        self.later("expire", round(cue.ttl * 1000), lambda: self.publish(REST))

    def reset_view(self):
        for key in list(self.timers):
            self.clear_timer(key)
        self.details.set("")
        self.publish(REST)
        self.cue_file = None
        self.source = {}

    def show_pet(self):
        if self.controls and not (self.controls.window and self.controls.window.winfo_exists()):
            try:
                self.controls.toggle()
            except (OSError, ImportError, tk.TclError) as exc:
                self.details.set(f"桌宠窗口未打开 · {exc}")

    def compact(self):
        self.show_pet()
        win = self.controls.window if self.controls else None
        if win and win.winfo_exists():
            self.winfo_toplevel().iconify()
            win.deiconify()
            win.update_idletasks()
            self.wheel.open(win.winfo_rootx()+90,win.winfo_rooty()+110)

    def observe_reward(self, artifact, mtime_ns):
        """The existing scene viewer also receives manual, lower-difficulty runs."""
        if mtime_ns < self.started_ns or "replay" in self.timers:
            return
        from strategy_contract import _display_difficulty
        from scene_view import level_view
        raw = artifact.get("state") or {}
        if raw.get("CurrentPhase") not in (3,8) or (raw.get("LastResult") or {}).get("bPassed") is not True:
            self.reward_scope = None
            return
        difficulty = _display_difficulty(raw.get("SelectedFlowID"), self.tables)
        prompt = self.brain.challenge(difficulty)
        if not prompt or artifact.get("status") not in ("ok","empty_hand"):
            return
        level = level_view(artifact,self.tables)
        if level.get("act") != 8 or level.get("blind_type") != 2:
            return
        scope = (artifact.get("host"),raw.get("SessionID"),(raw.get("LastResult") or {}).get("ResultID"))
        if scope != self.reward_scope:
            self.reward_scope = scope
            self.offer(Cue("win","24关过了！"+prompt,10,2.7),
                       {"status":"observed_reward","observation":artifact.get("ticket"),"difficulty":difficulty})

    def begin(self, logfile=None):
        self.reset_view()
        if logfile:
            self.cue_file = logfile.parent / "pet" / logfile.name
        self.live = True
        self.preview.state(["disabled"])
        if not self.opened:
            self.show_pet()
            self.opened = True

    def finish(self):
        self.live = False
        self.clear_timer("thinking")
        if self.last == SEARCH:
            self.display(REST)
        self.preview.state(["!disabled"])

    def observe(self, row):
        self.clear_timer("thinking")
        source = {k:row[k] for k in ("status","observation","revision","ticket") if k in row}
        if row["status"] == "reading":
            if row.get("stage") == "board":
                self.later("thinking", 850, lambda: self.offer(SEARCH, source))
            return
        if row["status"] in ("ready","blocked","error","dispatch_failed","stopped"):
            self.clear_timer("shelf_line")
        if row["status"] == "considering":
            if row.get("phase") == 2:
                self.later("thinking", 850, lambda: self.offer(SEARCH, source))
            return
        if row["status"] == "ready" and self.last == SEARCH:
            self.publish(REST)
        if row["status"] == "ready" and self.brain.previous_phase != row.get("phase"):
            if row.get("phase") != 4:
                self.clear_timer("shop")
            if self.last.priority < 7:
                self.publish(REST)
        cue = self.brain.read(row)
        if cue is not None:
            if cue.priority >= 7 or row["status"]=="outcome" and row.get("phase") not in (None,4):
                self.clear_timer("shelf_line")
            if self.brain.in_shop and cue.priority == 3 and self.last.priority == 10 and time.monotonic() < self.until:
                self.later("shop", max(0,round((self.until-time.monotonic())*1000)), lambda: self.display(cue, source))
            elif row["status"]=="ready" and self.brain.in_shop and 4<=cue.priority<self.last.priority<=6:
                # Give a named purchase one beat. Drop the waiting line if the shelf moves on.
                hold = self.until-self.last.ttl+1-time.monotonic()
                if hold > 0:
                    self.later("shelf_line",round(hold*1000),lambda:self.display(cue,source))
                else:
                    self.display(cue,source)
            else:
                self.offer(cue, source)

    def offer(self, cue, source=None):
        if time.monotonic() >= self.until or cue.priority >= self.last.priority:
            self.display(cue, source)

    def play(self, example):
        if self.live:
            return
        self.reset_view()
        self.show_pet()
        frames = iter(replay_clip(example, self.name))
        def advance():
            shot = next(frames, None)
            if shot is None:
                self.publish(REST)
                self.details.set("本地回放结束")
                return
            cue, meta, move, detail, rule = shot
            self.publish(cue)
            self.details.set(f"本地回放 · {meta}　{move}\n{detail}　{rule}")
            self.later("replay", round(cue.ttl*1000) if cue.text else 850, advance)
        advance()
