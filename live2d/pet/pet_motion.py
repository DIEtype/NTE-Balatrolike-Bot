"""Playback of the pet's transparent motion atlases, shared by both Tk surfaces."""
import json
from functools import lru_cache
from pathlib import Path

from PIL import Image


MOTION_DIR = Path(__file__).resolve().parent / "elyms-motion"
TILE = 240
COLS = 8
COUNT = 64
FPS = 20
# Six independently drawn idle poses, exposed for a total of 64 ticks.
IDLE_CELS = tuple(i for i, ticks in enumerate((12,7,2,2,3,38)) for _ in range(ticks))
GAZE_ROWS = {"left":0, "right":1, "up":2, "down":3}


def gaze_direction(dx, dy, size):
    # Look only at a nearby pointer. A dead zone keeps the quiet frontal pose.
    distance = max(abs(dx), abs(dy))
    if distance < size * .12 or distance > size * 1.35:
        return None
    if abs(dx) >= abs(dy):
        return "left" if dx < 0 else "right"
    return "up" if dy < 0 else "down"


def screen_direction(x, y):
    if max(abs(x), abs(y)) < .14:
        return None
    if abs(x) >= abs(y):
        return "left" if x < 0 else "right"
    return "up" if y < 0 else "down"


def system_gaze():
    import sys
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes as W

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", W.DWORD), ("bounds", W.RECT), ("work", W.RECT), ("flags", W.DWORD)]

    user = ctypes.windll.user32
    p = W.POINT()
    if not user.GetCursorPos(ctypes.byref(p)):
        return None
    user.MonitorFromPoint.argtypes = [W.POINT, W.DWORD]
    user.MonitorFromPoint.restype = W.HANDLE
    monitor = user.MonitorFromPoint(p, 2)
    info = MonitorInfo()
    info.size = ctypes.sizeof(info)
    if not user.GetMonitorInfoW(W.HANDLE(monitor), ctypes.byref(info)):
        return None
    b = info.bounds
    return screen_direction(2*(p.x-b.left)/max(1,b.right-b.left)-1,
                            2*(p.y-b.top)/max(1,b.bottom-b.top)-1)


def loop_start(pose):
    # Play the entrance or reaction once, then repeat its quiet tail.
    return 32 if pose in ("sl", "win", "stunned", "ask") else 0


# Original atlas ticks remain available for fixed-tick callers. The solver's
# reading and reaction cues use the source strip, which allows an indefinite hold.
ACTING = json.loads((MOTION_DIR / "acting-timelines.json").read_text(encoding="utf-8"))


def playback_key(pose, seconds, gaze=None, idle_intro=True):
    score = ACTING.get(pose)
    if score is None:
        return pose, frame_index(pose, seconds), gaze
    time = max(0, int(seconds * 100 + 1e-7))
    section = score["entry"]
    if pose == "idle" and not idle_intro:
        time += section[-1][0]
    if time >= section[-1][0]:
        if "hold" in score:
            return "cels/" + score["art"], score["hold"] - 1, None
        time = (time - section[-1][0]) % score["loop"][-1][0]
        section = score["loop"]
    cel = next(cel for end, cel in section if time < end)
    if pose == "idle" and cel in (1, 6) and gaze in GAZE_ROWS:
        cel = 7 + GAZE_ROWS[gaze]
    return "cels/" + score["art"], cel - 1, None


def frame_index(pose, seconds):
    step = max(0, int(seconds * FPS))
    if step < COUNT:
        return step
    first = loop_start(pose)
    return first + (step - COUNT) % (COUNT - first)


@lru_cache(maxsize=2)
def _atlas(pose):
    extension = ".png" if pose.startswith("cels/") else ".webp"
    with Image.open(MOTION_DIR / (pose + extension)) as image:
        return image.convert("RGBA")


def motion_frame(pose, index, gaze=None):
    if pose.startswith("cels/"):
        x = index * TILE
        return _atlas(pose).crop((x, 0, x + TILE, TILE))
    if pose == "idle" and gaze in GAZE_ROWS:
        x, y = IDLE_CELS[index] * TILE, GAZE_ROWS[gaze] * TILE
        return _atlas("idle-look").crop((x, y, x+TILE, y+TILE))
    left, top = (index % COLS) * TILE, (index // COLS) * TILE
    return _atlas(pose).crop((left, top, left + TILE, top + TILE))
