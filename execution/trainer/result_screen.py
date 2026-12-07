"""Recognize three independent labels on a visible, host-bound defeat screen."""
import ctypes
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path
from runtime_paths import VISION_ASSETS

import numpy as np
from PIL import Image, ImageGrab


SIZE = (1905, 1062)
LABELS = {"lost": (372, 212, 539, 270), "below": (1488, 403, 1576, 438),
          "again": (653, 847, 781, 884)}


def ink(image, name):
    pixels = np.asarray(image.convert("RGB")).astype(np.int16)
    r, g, b = pixels.transpose(2, 0, 1)
    if name == "below":
        return (r > 175) & (g > 65) & (b < 90) & (r - g > 48)
    if name == "lost":
        return (g > 123) & (b > 110) & (r > 190)
    # The game can invert the button fill on keyboard or mouse focus.
    return (r > 180) if np.median(r) < 110 else (r < 95)


@lru_cache(maxsize=1)
def reference():
    with np.load(VISION_ASSETS / "result_labels.npz", allow_pickle=False) as data:
        return {k: data[k] for k in LABELS}


def defeat_labels(image):
    if image is None or abs(image.width / image.height - SIZE[0] / SIZE[1]) > .065:
        return {}
    try:
        labels = reference()
    except FileNotFoundError:
        return {}
    image = image.resize(SIZE, Image.Resampling.BILINEAR)
    scores = {}
    for name, (x, y, right, bottom) in LABELS.items():
        ref = labels[name]
        margin = 10
        sample = ink(image.crop((x-margin, y-margin, right+margin, bottom+margin)), name)
        best = 0.
        for top in range(0, margin*2+1, 2):
            for left in range(0, margin*2+1, 2):
                patch = sample[top:top+ref.shape[0], left:left+ref.shape[1]]
                mass = int(ref.sum()) + int(patch.sum())
                if mass:
                    best = max(best, 2 * np.count_nonzero(patch & ref) / mass)
        scores[name] = round(best, 3)
    return scores


def visible_client(pid, point=None, size=None, *, read_cursor=False, hover_rect=None, screen_rect=None):
    """Read client pixels, or move the cursor within the same foreground client for an SDK pick."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetForegroundWindow.restype = wintypes.HWND
    user.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    user.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.WindowFromPoint.argtypes = [wintypes.POINT]
    user.WindowFromPoint.restype = wintypes.HWND
    prior = user.SetThreadDpiAwarenessContext(-4)
    try:
        hwnd = user.GetForegroundWindow()
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if not hwnd or owner.value != pid:
            return None
        rect, origin = wintypes.RECT(), wintypes.POINT()
        if not user.GetClientRect(hwnd, ctypes.byref(rect)) or not user.ClientToScreen(hwnd, ctypes.byref(origin)):
            return None
        if rect.right < 500 or rect.bottom < 300:
            return None
        if screen_rect is not None:
            if size != (rect.right,rect.bottom):return None
            l,t,r,b=screen_rect
            if not (0<=l<r<=1920 and 0<=t<b<=1080):return None
            return (origin.x+(l*rect.right+1919)//1920,origin.y+(t*rect.bottom+1079)//1080,
                    origin.x+r*rect.right//1920,origin.y+b*rect.bottom//1080)
        if hover_rect is not None:
            if size != (rect.right,rect.bottom):return None
            pos=wintypes.POINT()
            if not user.GetCursorPos(ctypes.byref(pos)):return None
            x=(pos.x-origin.x)*1920/rect.right
            y=(pos.y-origin.y)*1080/rect.bottom
            left,top,right,bottom=hover_rect
            if not (left<x<right and top<y<bottom):return None
            under=wintypes.DWORD()
            user.GetWindowThreadProcessId(user.WindowFromPoint(pos),ctypes.byref(under))
            return (pos.x,pos.y) if under.value==pid and hwnd==user.GetForegroundWindow() else None
        if read_cursor:
            pos=wintypes.POINT()
            if (size is not None and size!=(rect.right,rect.bottom)) or not user.GetCursorPos(ctypes.byref(pos)):
                return None
            return ((pos.x-origin.x)*1920/rect.right,(pos.y-origin.y)*1080/rect.bottom)
        if point is not None:
            if size != (rect.right,rect.bottom) or not (0<=point[0]<rect.right and 0<=point[1]<rect.bottom):
                return None
            x,y=origin.x+int(point[0]),origin.y+int(point[1])
            under=wintypes.DWORD()
            user.GetWindowThreadProcessId(user.WindowFromPoint(wintypes.POINT(x,y)),ctypes.byref(under))
            if under.value==pid and hwnd==user.GetForegroundWindow() and user.SetCursorPos(x,y):
                return x,y
            return None
        frame = ImageGrab.grab(bbox=(origin.x, origin.y, origin.x+rect.right, origin.y+rect.bottom), all_screens=True)
        return frame if hwnd == user.GetForegroundWindow() else None
    except OSError:
        return None
    finally:
        if prior:
            user.SetThreadDpiAwarenessContext(prior)


def result_pair(controls):
    by_window = {}
    for c in controls:
        if (c.get("owner") == "BlindResultWidget" and "balatrolikesceneform" in c.get("window","").lower()
                and c["category"] == 1 and not c.get("reasons") and not c.get("land")):
            by_window.setdefault(c["window"], []).append(c)
    pairs = []
    for items in by_window.values():
        again = [c for c in items if c["name"] == "Button_Continue"]
        leave = [c for c in items if c["name"] == "Button_Exit"]
        if len(again) == len(leave) == 1:
            pairs.append((again[0], leave[0]))
    return pairs[0] if len(pairs) == 1 else None


def focus_game_client(pid):
    """Transfer focus from the user-clicked trainer to the bound game's main window."""
    user=ctypes.WinDLL("user32",use_last_error=True)
    user.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    user.GetClassNameW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    user.IsWindowVisible.argtypes=[wintypes.HWND]
    user.SetForegroundWindow.argtypes=[wintypes.HWND]
    candidates=[]
    callback=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    @callback
    def inspect(hwnd,_):
        owner=wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
        if owner.value==pid and user.IsWindowVisible(hwnd):
            klass=ctypes.create_unicode_buffer(128)
            user.GetClassNameW(hwnd,klass,len(klass))
            if klass.value=="UnrealWindow":candidates.append(hwnd)
        return True
    user.EnumWindows(inspect,0)
    return len(candidates)==1 and bool(user.SetForegroundWindow(candidates[0]))
