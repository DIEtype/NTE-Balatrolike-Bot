"""Read three chapter columns and the controls belonging to the active column."""
from dataclasses import dataclass, field
from functools import lru_cache
import json
import re
import unicodedata

import numpy as np
from PIL import Image
from scipy import ndimage
from vision import INPUTS, _ocr_crops, ocr


@dataclass(frozen=True)
class Preview:
    goals: tuple
    tags: tuple
    boss: str | None
    slot: int
    skip_point: tuple | None
    select_point: tuple | None = field(default=None,compare=False)

    @property
    def identity(self):
        return self.goals, self.tags, self.boss, self.slot


@lru_cache(maxsize=1)
def names():
    base = INPUTS / "outputs"
    files = list(base.glob("*/图鉴基线.json"))
    if len(files) != 1:
        raise ValueError("章节识别需要项目配套的图鉴基线")
    items = json.loads(files[0].read_bytes())["entries"].values()
    return {kind: {v["name"] for v in items if v["kind"] == kind} for kind in ("skip", "boss")}


def red_panel(image):
    small = image.convert("RGB").resize((480, 270), Image.Resampling.BILINEAR)
    r,g,b = np.asarray(small, dtype=np.int16).transpose(2,0,1)
    mask = (r-g>48) & (r-b>35) & (r>123)
    labels, _ = ndimage.label(ndimage.binary_closing(mask, iterations=2))
    found = []
    for box in ndimage.find_objects(labels):
        if box is None:
            continue
        y,x = box
        w,h = x.stop-x.start, y.stop-y.start
        if x.start>235 and 67<=w<=152 and 2.35<w/h<6 and y.start>103 and mask[box].mean()>.65:
            found.append((x.start/480, y.start/270, w/480, h/270))
    if len(found)==1:
        x,y,w,h=found[0]
        return x*image.width,y*image.height,w*image.width,h*image.height
    return None


def text_of(words):
    return "".join(unicodedata.normalize("NFKC", v["s"]).replace(" ","") for v in sorted(words,key=lambda v:v["x"]))


def locate(image):
    box = red_panel(image)
    if box is None:
        return None
    x,y,w,h = box
    pitch = w*1.155
    areas = []
    for slot in range(3):
        left=x-(2-slot)*pitch
        def crop(l,t,r,b,style):
            bounds=(max(0,round(left+w*l)),max(0,round(y+h*t)),
                    min(image.width,round(left+w*r)),min(image.height,round(y+h*b)))
            if bounds[0]>=bounds[2] or bounds[1]>=bounds[3]:
                raise ValueError("章节栏超出截图")
            areas.append((bounds, 620, style))
        crop(.01,-2.55,.84,-1.04,"caption")
        skew=(2-slot)*.115
        crop(.165,.14-skew,.64,.57-skew,"caption")
        crop(-.02,.97-skew,1.02,2.04-skew,"caption")
    return areas


def title_match(text, candidates):
    exact=[n for n in candidates if n in text]
    if len(exact)==1:
        return exact[0]
    # Restrict substitutions to visually verified OCR confusions in the Nov 24 clips.
    aliases={"佣堵问责":"拥堵问责"}
    return next((n for alt,n in aliases.items() if alt in text and n in candidates),None)


# Match compact grayscale gradients of known printed labels when Windows OCR
# drops characters. The search is restricted to the text band in each column.
from scipy.signal import correlate
from PIL import ImageFilter
import base64
import zlib


def gradient(image, scale):
    image=image.convert("RGB").getchannel("G")
    image=image.resize((max(1,round(image.width*scale)),max(1,round(image.height*scale))),Image.Resampling.BILINEAR)
    gray=np.asarray(image,dtype=np.float32)
    return gray-np.asarray(image.filter(ImageFilter.GaussianBlur(1.8)),dtype=np.float32)


@lru_cache(maxsize=1)
def labels_bank():
    from pathlib import Path
    path=INPUTS / "chapter_labels.json"
    bank=[]
    for row in json.loads(path.read_bytes())["labels"]:
        feature=np.frombuffer(zlib.decompress(base64.b64decode(row["data"])),dtype=np.int8).reshape(row["shape"]).astype(np.float32)
        feature-=feature.mean()
        bank.append((row["text"],feature))
    return bank


def matching(image,rect,scale,allowed):
    region=image.crop(rect)
    pixels=gradient(region,scale)
    hits={}
    for label,kernel in labels_bank():
        if label not in allowed or any(a<b for a,b in zip(pixels.shape,kernel.shape)):
            continue
        h,w=kernel.shape
        integral=np.pad(pixels,((1,0),(1,0))).cumsum(0).cumsum(1)
        squares=np.pad(pixels*pixels,((1,0),(1,0))).cumsum(0).cumsum(1)
        def sums(a):return a[h:,w:]-a[:-h,w:]-a[h:,:-w]+a[:-h,:-w]
        var=np.maximum(1,sums(squares)-sums(integral)**2/kernel.size)
        corr=correlate(pixels,kernel,mode="valid",method="fft")/(np.sqrt(var)*np.linalg.norm(kernel))
        y,x=np.unravel_index(np.argmax(corr),corr.shape);score=float(corr[y,x])
        if score>=.80 and (label not in hits or score>hits[label][0]):
            point=(round(rect[0]+(x+w/2)/scale),round(rect[1]+(y+h/2)/scale))
            hits[label]=(score,point)
    return hits


def read_preview(image):
    areas=locate(image)
    if areas is None:
        return None
    readings=_ocr_crops(image,areas)
    scale=240/red_panel(image)[2]
    catalog=names()
    scores=[];titles=[];buttons=[]
    whole=None
    for slot in range(3):
        digits,title,control=readings[3*slot:3*slot+3]
        figures=[(v["h"],int(raw.replace(",",""))) for v in digits
                 if re.fullmatch(r"[1-9]\d{0,8}|[1-9]\d{0,2}(?:,\d{3}){1,2}",raw:=unicodedata.normalize("NFKC",v["s"]))
                 and v["h"]>.18*(areas[3*slot][0][3]-areas[3*slot][0][1])]
        if not figures:
            if whole is None:
                whole=ocr(image)
            l,t,r,b=areas[3*slot][0]
            for word in whole:
                raw=unicodedata.normalize("NFKC",word["s"])
                if (l<word["x"]+word["w"]/2<r and t<word["y"]+word["h"]/2<b
                        and word["h"]>(b-t)*.22 and re.fullmatch(r"[1-9]\d{0,8}|[1-9]\d{0,2}(?:,\d{3}){1,2}",raw)):
                    figures.append((word["h"],int(raw.replace(",",""))))
            if not figures:
                return None
        figures.sort(reverse=True)
        if len(figures)>1 and figures[1][0]>.7*figures[0][0]:
            return None
        scores.append(figures[0][1])
        label=text_of(title)
        choices=catalog["skip" if slot<2 else "boss"]
        title_name=title_match(label,choices)
        rect=areas[3*slot+1][0]
        extended=(rect[0],max(0,rect[1]-12),rect[2],min(image.height,rect[3]+12))
        hits=sorted(matching(image,extended,scale,choices).items(),key=lambda pair:-pair[1][0])
        visual=hits[0][0] if hits and (len(hits)==1 or hits[0][1][0]-hits[1][1][0]>.07) else None
        titles.append(None if visual and title_name and visual!=title_name else visual or title_name)
        # Only standalone controls on a common baseline, in the active card footer.
        chunks=[]
        for word in sorted(control,key=lambda v:v["x"]):
            if chunks and abs(word["y"]-chunks[-1][-1]["y"])<word["h"]*.7 and word["x"]-(chunks[-1][-1]["x"]+chunks[-1][-1]["w"]) < word["h"]*.85:
                chunks[-1].append(word)
            else:
                chunks.append([word])
        points={}
        for chunk in chunks:
            label=text_of(chunk)
            if label in ("选择","跳过"):
                points[label]=(round((chunk[0]["x"]+chunk[-1]["x"]+chunk[-1]["w"])/2),
                               round(sum(q["y"]+q["h"]/2 for q in chunk)/len(chunk)))
        for name,(_,point) in matching(image,areas[3*slot+2][0],scale,{"选择","跳过"}).items():
            if name in points and abs(points[name][0]-point[0])>image.width*.025:
                return None
            points.setdefault(name,point)
        if "选择" in points:
            buttons.append((slot,points))
    if len(buttons)!=1 or scores!=sorted(scores):
        return None
    slot,points=buttons[0];target=points.get("跳过")
    if target and (slot==2 or target[0]<=points["选择"][0] or abs(target[1]-points["选择"][1])>image.height*.04):
        return None
    if target:
        x,y=target
        dx=max(3,round(image.width*.022));dy=max(2,round(image.height*.013))
        luma=np.asarray(image.crop((x-dx,y-dy,x+dx,y+dy)).convert("L"))
        dark,light=np.percentile(luma,(20,95))
        if dark>150 or light<178 or light-dark<65:
            target=None
    return Preview(tuple(scores),tuple(titles[:2]),titles[2],slot,target,points["选择"])
