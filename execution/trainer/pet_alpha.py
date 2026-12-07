"""Present a Pillow RGBA frame on a borderless Tk window using Windows per-pixel alpha."""
import ctypes as C
from ctypes import wintypes as W
from functools import lru_cache
import tkinter as tk


class BitmapInfo(C.Structure):
    # BITMAPINFOHEADER, 32-bit BI_RGB (no palette).
    _fields_ = [("size", W.DWORD), ("width", W.LONG), ("height", W.LONG),
                ("planes", W.WORD), ("depth", W.WORD), ("compression", W.DWORD),
                ("image_size", W.DWORD), ("xppm", W.LONG), ("yppm", W.LONG),
                ("used", W.DWORD), ("important", W.DWORD)]


class Blend(C.Structure):
    _fields_ = [(n, C.c_ubyte) for n in ("operation", "flags", "opacity", "source_alpha")]


@lru_cache(maxsize=1)
def drawing_api():
    user = C.WinDLL("user32", use_last_error=True)
    gdi = C.WinDLL("gdi32", use_last_error=True)
    def declare(fn, result, *args):
        fn.argtypes, fn.restype = args, result
    declare(user.GetAncestor, W.HWND, W.HWND, W.UINT)
    declare(user.GetWindowLongW, W.LONG, W.HWND, C.c_int)
    declare(user.SetWindowLongW, W.LONG, W.HWND, C.c_int, W.LONG)
    declare(user.UpdateLayeredWindow, W.BOOL, W.HWND, W.HDC, C.POINTER(W.POINT),
            C.POINTER(W.SIZE), W.HDC, C.POINTER(W.POINT), W.DWORD, C.POINTER(Blend), W.DWORD)
    declare(gdi.CreateCompatibleDC, W.HDC, W.HDC)
    declare(gdi.CreateDIBSection, W.HBITMAP, W.HDC, C.POINTER(BitmapInfo), W.UINT,
            C.POINTER(C.c_void_p), W.HANDLE, W.DWORD)
    declare(gdi.SelectObject, W.HGDIOBJ, W.HDC, W.HGDIOBJ)
    declare(gdi.DeleteObject, W.BOOL, W.HGDIOBJ)
    declare(gdi.DeleteDC, W.BOOL, W.HDC)
    return user, gdi


class AlphaCanvas(tk.Canvas):
    """Tk handles hit testing and gestures; the compositor receives premultiplied BGRA."""
    def __init__(self, window, width, height):
        super().__init__(window, width=width, height=height, highlightthickness=0, bd=0)
        self.dimensions = width, height
        self.dc = self.bitmap = self.previous = None
        self.bits = C.c_void_p()
        self.image = None
        self.restore = None
        self.photo = None
        self.bind("<Destroy>", self._destroy)
        self.bind("<Map>", self._map)

    def _map(self, event):
        # Tk may recreate its native wrapper after iconify/deiconify.
        if self.image is not None and self.restore is None:
            self.restore = self.after_idle(self._restore)

    def _restore(self):
        self.restore = None
        self.present(self.image)

    def _destroy(self, event):
        if self.restore is not None:
            self.after_cancel(self.restore)
            self.restore = None
        self._release()

    def _release(self):
        if self.dc:
            _, gdi = drawing_api()
            if self.previous:
                gdi.SelectObject(self.dc, self.previous)
            if self.bitmap:
                gdi.DeleteObject(self.bitmap)
            gdi.DeleteDC(self.dc)
            self.dc = self.bitmap = self.previous = None

    def present(self, image):
        if image.mode != "RGBA" or image.size != self.dimensions:
            raise ValueError("桌宠画面尺寸或透明通道不匹配")
        if self.photo is None:
            try:
                self._upload(image)
                self.image = image
                return
            except OSError:
                self._release()
        # Keep the controls usable on displays that reject layered-window drawing.
        from PIL import Image, ImageTk
        key = "#ff00f5"
        if self.photo is None:
            self.winfo_toplevel().attributes("-transparentcolor", key)
            self.configure(bg=key)
            self.create_image(0,0,anchor="nw",tags="fallback")
        keyed = Image.new("RGB", image.size, key)
        keyed.paste(image,mask=image.getchannel("A").point(lambda a:255 if a>=128 else 0))
        self.photo = ImageTk.PhotoImage(keyed,master=self)
        self.itemconfigure("fallback",image=self.photo)
        self.image = image

    def _upload(self, image):
        user, gdi = drawing_api()
        if self.dc is None:
            width, height = self.dimensions
            info = BitmapInfo(C.sizeof(BitmapInfo), width, -height, 1, 32)
            self.dc = gdi.CreateCompatibleDC(None)
            if not self.dc:
                raise C.WinError(C.get_last_error())
            self.bitmap = gdi.CreateDIBSection(self.dc, C.byref(info), 0, C.byref(self.bits), None, 0)
            if not self.bitmap:
                raise C.WinError(C.get_last_error())
            self.previous = gdi.SelectObject(self.dc, self.bitmap)
            if not self.previous:
                raise C.WinError(C.get_last_error())
        # GA_ROOT selects our own outer Tk window, including on 64-bit Windows.
        hwnd = user.GetAncestor(self.winfo_id(), 2)
        style = user.GetWindowLongW(hwnd, -20)
        if not style & 0x80000:  # WS_EX_LAYERED
            C.set_last_error(0)
            if not user.SetWindowLongW(hwnd, -20, style | 0x80000) and C.get_last_error():
                raise C.WinError(C.get_last_error())
        pixels = image.convert("RGBa").tobytes("raw", "BGRa")
        C.memmove(self.bits, pixels, len(pixels))
        size, origin, blend = W.SIZE(*image.size), W.POINT(0,0), Blend(0,0,255,1)
        if not user.UpdateLayeredWindow(hwnd, None, None, C.byref(size), self.dc, C.byref(origin),
                                        0, C.byref(blend), 2):
            raise C.WinError(C.get_last_error())
