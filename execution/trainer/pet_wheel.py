"""The pet's three-command XP-style wheel; execution stays in the existing trainer."""
import math
from functools import lru_cache
import tkinter as tk
from tkinter import ttk
from pet_alpha import AlphaCanvas


SIZE = 308
BLUE, LIGHT, INK = "#18559e", "#e4f1ff", "#183450"
ANGLES = (90, 210, 330)

# Shadow, body, highlight, and body opacity for each XP glass finish.
GLASS = {
    "blue": ("#163b75", "#2974bc", "#b6edff", 156),
    "green": ("#245834", "#489344", "#deffae", 159),
    "stop": ("#793521", "#bf5742", "#ffddae", 170),
    "disabled": ("#374d63", "#63778d", "#c5d5df", 147),
}


@lru_cache(maxsize=1)
def _glass_light():
    from PIL import Image
    # One continuous reflection across the three panes, lit from the upper left.
    values = bytearray()
    for y in range(SIZE):
        dy = y + 0.5 - SIZE/2
        for x in range(SIZE):
            dx = x + 0.5 - SIZE/2
            radius = math.hypot(dx, dy)
            bevel = min(1, max(0, (radius-57)/90))
            reflection = max(0, 1-abs(radius + dx*0.15 + dy*0.10 - 128)/24)
            light = 56 + 76*bevel - 0.18*dx - 0.25*dy + 73*reflection**2
            values.append(round(max(0, min(255, light))))
    return Image.frombytes("L", (SIZE, SIZE), bytes(values))


@lru_cache(maxsize=8)
def _glass_material(name, focused):
    from PIL import ImageOps
    shade, body, shine, opacity = GLASS[name]
    light = _glass_light()
    material = ImageOps.colorize(light, shade, shine, mid=body, midpoint=128)
    material.putalpha(light.point(lambda v: opacity + (16 if focused else 0) + (v-128)*0.14))
    return material


def sector(x, y):
    dx, dy = x-SIZE/2, SIZE/2-y
    distance = math.hypot(dx, dy)
    if distance < 53:
        return 3
    if not 58 <= distance <= 148:
        return None
    angle = math.degrees(math.atan2(dy, dx)) % 360
    return next((i for i,a in enumerate(ANGLES) if abs((angle-a+180)%360-180)<58), None)


def wheel_image(version, busy, focus=None):
    from PIL import Image, ImageDraw, ImageFont
    from recording_pet import motion_frame, playback_key
    scale = 4
    side = SIZE*scale
    pic = Image.new("RGBA",(side,side))
    d = ImageDraw.Draw(pic)
    center = side/2
    def xy(radius, angle):
        a = math.radians(angle)
        return center+scale*radius*math.cos(a), center-scale*radius*math.sin(a)
    def ring(radius, fill, outline=None):
        r=scale*radius
        d.ellipse((center-r,center-r,center+r,center+r),fill=fill,outline=outline,width=scale)
    def text(x,y,label,size,bold=False):
        font=ImageFont.truetype("msyhbd.ttc" if bold else "msyh.ttc",size*scale)
        d.text((x,y),label,font=font,anchor="mm",fill="white",
               stroke_width=round(0.8*scale),stroke_fill="#173554")
    for i,angle in enumerate(ANGLES):
        disabled = busy and i<2
        name = ("blue","blue","stop" if busy else "green")[i]
        focused = i == focus and not disabled
        material = _glass_material("disabled" if disabled else name, focused)
        def wedge(inner,outer):
            return ([xy(outer,n) for n in range(angle-57,angle+58)] +
                    [xy(inner,n) for n in range(angle+57,angle-58,-1)])
        d.polygon(wedge(57,149),fill="#142f52bc")
        mask = Image.new("L", pic.size)
        ImageDraw.Draw(mask).polygon(wedge(58.5,147.5),fill=255)
        bounds = mask.getbbox()
        pane = material.resize((bounds[2]-bounds[0],bounds[3]-bounds[1]),
                               Image.Resampling.BILINEAR,box=tuple(v/scale for v in bounds))
        pic.paste(pane, bounds[:2], mask.crop(bounds))
        def arc(radius, start, stop, color, width):
            d.line([xy(radius,n) for n in range(start,stop+1)],fill=color,width=width)
        arc(146,angle-56,angle+56,"#def6ffac",scale)
        arc(144,angle+6,angle+50,"#ffffffd8",scale)
        arc(60,angle-55,angle+55,"#d1e9ff92",scale)
        if focused:
            arc(140,angle-50,angle+50,"#ffea95",2*scale)
        x,y=xy(102,angle)
        s=scale
        if i==0:
            d.rounded_rectangle((x-12*s,y-17*s,x+12*s,y-4*s),radius=2*s,fill="#ffde83",outline=INK,width=s)
            d.rectangle((x-10*s,y-19*s,x-2*s,y-16*s),fill="#ffde83")
        elif i==2 and busy:
            d.rounded_rectangle((x-7*s,y-18*s,x+7*s,y-4*s),radius=2*s,
                                fill="#fff1dc",outline=INK,width=s)
        else:
            d.polygon([(x-7*s,y-19*s),(x+5*s,y-11*s),(x-7*s,y-3*s)],
                      fill="#fff6d7",outline=INK,width=max(1,s//2))
            if i==1: d.line((x+8*s,y-18*s,x+8*s,y-4*s),fill=LIGHT,width=3*s)
        text(x,y+10*s,("选版本","执行一步","停止" if busy else "连续执行")[i],15,True)
    ring(54,"#205c99ce","#132c50d4")
    ring(51,"#bbdffb94","#f1faffdc")
    sprite=motion_frame(*playback_key("idle",0)).convert("RGBA").resize(
        (79*scale,79*scale),Image.Resampling.LANCZOS)
    pic.alpha_composite(sprite,(int(center-sprite.width/2),int(center-45*scale)))
    d.rounded_rectangle((center-33*scale,center+22*scale,center+33*scale,center+40*scale),
                        radius=7*scale,fill=BLUE)
    text(center,center+30*scale,"回面板" if focus==3 else version[:10],11,True)
    return pic.resize((SIZE,SIZE),Image.Resampling.LANCZOS)


class PetWheel:
    def __init__(self, tab):
        self.tab = tab
        self.root = tab.winfo_toplevel()
        self.window = self.picker = None
        self.images = {}
        self.focus = None

    def busy(self):
        return self.tab.active() or self.tab.buttons[0].instate(["disabled"])

    def close(self):
        if self.window is not None:
            self.window.destroy()
            self.window = None
        self.images.clear()

    def open(self,x,y):
        self.close()
        if self.picker is not None and self.picker.winfo_exists():
            self.picker.lift()
            return
        w = self.window = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost",True)
        x=max(0,min(x-SIZE//2,w.winfo_screenwidth()-SIZE))
        y=max(0,min(y-SIZE//2,w.winfo_screenheight()-SIZE))
        w.geometry(f"{SIZE}x{SIZE}+{x}+{y}")
        self.canvas=AlphaCanvas(w,SIZE,SIZE)
        self.canvas.pack(fill="both",expand=True)
        self.focus=None
        try:
            self.paint(None)
        except (OSError,tk.TclError):
            self.close()
            self.root.deiconify()
            self.tab.show("桌宠轮盘未能显示，请使用面板上的执行按钮。")
            return
        self.canvas.bind("<Motion>",lambda e:self.paint(sector(e.x,e.y)))
        self.canvas.bind("<Button-1>",lambda e:self.select(sector(e.x,e.y)))
        w.bind("<Escape>",lambda e:self.close())
        w.bind("<Button-3>",lambda e:self.close())
        w.bind("<Right>",lambda e:self.paint(((self.focus or 0)+1)%3))
        w.bind("<Left>",lambda e:self.paint(((self.focus or 0)-1)%3))
        w.bind("<Tab>",lambda e:self.paint(0 if self.focus is None else (self.focus+1)%4))
        w.bind("<Return>",lambda e:self.select(self.focus))
        w.focus_force()

    def paint(self,focus):
        self.focus=focus
        busy=self.busy()
        self.displayed_busy=busy
        label=self.tab.selection.get().split(" · ")[-1]
        key=label,busy,focus
        if key not in self.images:
            self.images[key]=wheel_image(*key)
        if self.canvas.image is not self.images[key]:
            self.canvas.present(self.images[key])
        self.canvas.configure(cursor="hand2" if focus is not None and not (busy and focus in (0,1)) else "")

    def select(self,choice):
        if self.displayed_busy != self.busy():
            self.paint(choice)
            return
        if choice is None or self.busy() and choice in (0,1):
            return
        if choice==0:
            x,y=self.window.winfo_x(),self.window.winfo_y()
            self.close()
            self.versions(x,y)
            return
        self.close()
        if choice==3:
            self.root.deiconify()
            self.root.lift()
        elif self.busy():
            self.tab.stop.set()
        else:
            self.tab.begin("step" if choice==1 else "run")

    def versions(self,x,y):
        w=self.picker=tk.Toplevel(self.root)
        w.title("曳尔沐 · 选择策略版本")
        w.attributes("-topmost",True)
        w.resizable(False,False)
        w.geometry(f"+{max(0,min(x,w.winfo_screenwidth()-410))}+{max(0,min(y,w.winfo_screenheight()-160))}")
        w.configure(bg=LIGHT)
        tk.Label(w,text="策略版本",font=("Microsoft YaHei UI",12,"bold"),anchor="w",
                 bg=BLUE,fg="white",padx=14,pady=5).pack(fill="x")
        value=tk.StringVar(w,value=self.tab.selection.get())
        combo=ttk.Combobox(w,state="readonly",width=36,textvariable=value,values=list(self.tab.choices))
        combo.pack(padx=14,pady=10)
        def apply():
            if not self.busy():
                self.tab.selection.set(value.get())
                self.tab.change_policy()
            w.destroy()
        ttk.Button(w,text="使用此版本",command=apply).pack(anchor="e",padx=14,pady=(0,10))
        w.bind("<Escape>",lambda e:w.destroy())
        w.bind("<Return>",lambda e:apply())
        combo.focus_set()
