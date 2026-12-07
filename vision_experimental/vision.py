from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import json
import os
import subprocess
import tempfile

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage
from fan_hand import card_styles, fan_slots, footer_readings, recognize_slot, rank_by_memory

ROOT = Path(__file__).resolve().parent
INPUTS = Path(os.environ.get("NTE_BOT_VISION_INPUTS", ROOT / "local-inputs"))


def ocr(image):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "labels.png"
        image.save(path)
        args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", str(ROOT / "ocr.ps1"), str(path)]
        proc = subprocess.run(args, capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        if proc.returncode:
            raise RuntimeError(proc.stderr.decode("utf-8", "replace").strip()[-1400:])
        return json.loads(proc.stdout.decode("utf-8-sig"))


@dataclass(frozen=True)
class Card:
    name: str
    center: tuple
    raw: str
    label_point: tuple | None = None
    candidates: tuple = ()
    evidence: str = ""

    @property
    def click_point(self):
        return self.label_point or self.center


@lru_cache(maxsize=1)
def catalog_hand_names():
    groups = json.loads((INPUTS / "shop-reference.json").read_text(encoding="utf8"))["cards"]
    return frozenset(card["name"] for group in ("建筑", "功能") for card in groups[group].values())


def card_boxes(image, region):
    left, top, right, bottom = region
    crop = image.crop(region).convert("RGB")
    rgb = np.array(crop, dtype=float)
    high, low = rgb.max(axis=2), rgb.min(axis=2)
    height = bottom - top
    radius = max(1, round(height/140))
    chroma = high - low
    colored = (high > 100) & (chroma > .13 * high)
    def components(threshold, min_fill):
        original = colored & (chroma > threshold)
        # Keep a narrow vertical seam between overlapping cards. Closing in
        # both axes would turn a crowded hand into one connected rectangle.
        mask = ndimage.binary_closing(original,structure=np.ones((3,1)),iterations=radius)
        labels, _ = ndimage.label(mask)
        for i, box in enumerate(ndimage.find_objects(labels), 1):
            if box is None:
                continue
            ys, xs = box
            w, h = xs.stop-xs.start, ys.stop-ys.start
            if h < height*.32 or w < height*.13 or not .30 < w/h < 1.55:
                continue
            member = labels[box] == i
            if np.count_nonzero(member) < w*h*min_fill:
                continue
            if threshold>=45 or np.median(chroma[box][member])>=38:
                yield (left+xs.start, top+ys.start, left+xs.stop, top+ys.stop)
    # Separate the colorful field from the pale footer, even on a tinted display.
    # Recover lower-saturation cards such as the purple bicycle station separately.
    result = list(components(45, .40))
    for box in components(24, .40):
        x,y,r,b = box
        if any(x < (u+v)/2 < r and y < (s+t)/2 < b for u,s,v,t in result):
            continue
        footer = crop.crop((x-left+int(.18*(r-x)), b-top,
                            r-left-int(.18*(r-x)), b-top+max(2,int(.13*(r-x)))))
        pixels = np.asarray(footer, dtype=np.int16)
        pale = (pixels.min(axis=2)>115) & (np.ptp(pixels,axis=2)<48)
        if pale.mean() >= .45:
            result.append(box)
    return sorted(result)


def same_boxes(first, second):
    if len(first)!=len(second):return False
    return all(max(abs(u-v) for u,v in zip(a,b)) <= max(2,(a[2]-a[0])*.025)
               for a,b in zip(first,second))


def icon_vector(image, box):
    x,y,r,b = box
    w,h = r-x,b-y
    icon = image.crop((x+.15*w,y+.13*h,r-.15*w,b-.12*h)).convert("RGB").resize((10,10))
    data = np.asarray(icon, dtype=float)
    # Robust to changes in monitor exposure. Keep the shape and the frame hue.
    data -= np.percentile(data, 15)
    data /= max(25, np.percentile(data, 90))
    return np.clip(data, -.5, 1.5).ravel()


def is_action_panel(image, box):
    """Check ambiguous right-edge art for the stacked settlement and exchange labels."""
    x,y,r,b=box
    w,h=r-x,b-y
    pad=max(3,round(h*.065))
    left,top=max(0,x-pad),max(0,y-pad)
    crop=image.crop((left,top,min(image.width,r+w),min(image.height,b+pad)))
    crop=ImageOps.autocontrast(ImageOps.grayscale(crop))
    words=ocr(crop.resize((2*crop.width,2*crop.height),Image.Resampling.BICUBIC))
    rows=[[],[]]
    for word in words:
        wx=left+(word["x"]+word["w"]/2)/2
        wy=top+(word["y"]+word["h"]/2)/2
        if not y<=wy<=b:
            continue
        row=int(wy>=y+h*.52)
        rows[row].append((wx,wy,word["s"]))
    # OCR may split 牌 into radicals. Require both controls at the same
    # horizontal position, inside the suspect box, before dropping a candidate.
    upper,lower=(sorted(row) for row in rows)
    settle=[(wx,wy) for i,(wx,wy,s) in enumerate(upper) if
            "结算" in s or (s=="结" and i+1<len(upper) and upper[i+1][2]=="算"
            and abs(upper[i+1][1]-wy)<h*.10 and upper[i+1][0]-wx<w*.45)]
    return any(x<=ux<=r and x<=lx<=r and abs(ux-lx)<w*.3 and ly-uy>h*.25
               for ux,uy in settle for lx,ly,s in lower if s.startswith("换"))


def control_pair(image):
    """Find the blue settlement control stacked above the salmon exchange control."""
    width,height=image.size
    ratio=min(1.,480/width)
    thumb=image.convert("RGB").resize((round(width*ratio),round(height*ratio)),Image.Resampling.BILINEAR)
    r,g,b=np.asarray(thumb,dtype=np.int16).transpose(2,0,1)
    def buttons(mask):
        mask[:int(thumb.height*.25),:]=False
        mask[:,:int(thumb.width*.38)]=False
        mask=ndimage.binary_closing(mask,iterations=1)
        labels,n=ndimage.label(mask)
        hits=[]
        for index,sl in enumerate(ndimage.find_objects(labels),1):
            if sl is None:continue
            sy,sx=sl
            w,h=sx.stop-sx.start,sy.stop-sy.start
            if w>=thumb.width*.037 and h>=5 and 1.65<w/h<4.5 and np.count_nonzero(labels[sl]==index)>.48*w*h:
                hits.append((sx.start,sy.start,w,h))
        return hits
    blue_mask=(b-r>30)&(b-g>15)&(r>65)&(b>148)
    salmon_mask=(r-g>20)&(r-b>17)&(b>70)&(g>70)
    salmon=buttons(salmon_mask & (r>134))
    def paired(mask,lower):
        return [(x,y,w,h) for x,y,w,h in buttons(mask) for a,t,z,k in lower
                if abs(a+z/2-x-w/2)<.18*w and .68*w<=z<=1.35*w and .63*h<=k<=1.5*h
                and -.2*h<=t-y-h<=.68*h]
    pairs=paired(blue_mask,salmon)
    if not pairs:
        # A blue card can touch the settlement button when the hand fans out.
        pairs=paired(blue_mask & (g-r<30),salmon)
    if not pairs:
        # The Nov 26 PC capture renders the inactive exchange button in dark rose.
        # Restrict this second palette to the actual lower-right action column.
        lower=[box for box in buttons(salmon_mask & (r>100) & (abs(g-b)<20))
               if box[0] >= thumb.width*.70 and box[1] >= thumb.height*.67]
        pairs=paired(blue_mask,lower) or paired(blue_mask & (g-r<30),lower)
    if len(pairs)!=1:
        return None
    return tuple(round(v/ratio) for v in pairs[0])



def registered_hand_region(image, region, original_controls):
    current=control_pair(image)
    if original_controls is None or current is None:
        return None
    x,y,w,h=original_controls
    cx,cy,cw,ch=current
    scale=cw/w
    if not .5<=scale<=2 or not .72<=ch/(h*scale)<=1.38:
        return None
    # A flashing badge and the rounded corners can change the visible blue width
    # several pixels even while the button, hand and camera remain stationary.
    if abs(cw-w)<=max(2,.037*w) and abs(ch-h)<=max(1,.025*h):
        scale=1.
    mapped=tuple(round((v-(x,y)[i%2])*scale+(cx,cy)[i%2]) for i,v in enumerate(region))
    l,t,r,b=mapped
    return mapped if 0<=l<r<=image.width and 0<=t<b<=image.height else None


@lru_cache(maxsize=1)
def _icon_bank():
    data = json.loads((INPUTS / "icons.json").read_text(encoding="utf8"))
    return {name: np.atleast_2d(refs) for name, refs in data.items()}


def _icon_name(image, box, names):
    v = icon_vector(image, box)
    ranked = sorted((np.abs(refs-v).mean(axis=1).min(), name)
                    for name, refs in _icon_bank().items())
    (distance, nearest), (second, _) = ranked[:2]
    separated = second-distance > .055 or (distance < .11 and distance < .70*second)
    if nearest in names and distance < .14 and separated:
        return nearest
    return None


def _name_hits(words, names):
    """Match adjacent OCR glyphs on the same baseline, retaining both copies of a name."""
    rows = []
    for word in sorted(words, key=lambda w:w["x"]):
        cy = word["y"] + word["h"]/2
        row = next((line for line in rows
                    if abs(cy-line[-1][1]) < max(4,word["h"]*.65)
                    and -.45*word["h"] <= word["x"]-line[-1][2] < word["h"]*.85), None)
        if row is None:
            row = []
            rows.append(row)
        text = word["s"].replace(" ", "")
        for i, ch in enumerate(text):
            unit = word["w"]/len(text)
            row.append((ch,cy,word["x"]+(i+1)*unit,unit))
    for row in rows:
        text = "".join(ch[0] for ch in row)
        if "一咖舍" in names and "一珈舍" not in names:
            # Equal-length replacement keeps the OCR glyph coordinates intact.
            text=text.replace("一珈舍","一咖舍")
        i = 0
        while i < len(row):
            name = next((n for n in names if text.startswith(n,i)), None)
            if name is None:
                i += 1
                continue
            first, last = row[i], row[i+len(name)-1]
            yield name, ((first[2]-first[3]+last[2])/2,(first[1]+last[1])/2)
            i += len(name)


def _local_contrast(image, light_text):
    gray = np.asarray(image.convert("L"), dtype=float)
    detail = gray - ndimage.gaussian_filter(gray, 3)
    sign = -1 if light_text else 1
    return Image.fromarray(np.clip(180 + sign*5*detail, 0, 255).astype(np.uint8))


def _ocr_crops(image, areas):
    # One Windows OCR call, with each line mapped back to original window pixels.
    crops = []
    for rect, target_width, style in areas:
        src = image.crop(rect)
        if style == "caption":
            src = ImageOps.autocontrast(src.convert("L"), cutoff=1)
        else:
            src = _local_contrast(src, style=="button")
        scale = min(target_width/src.width, 2.5)
        size = (max(1,round(src.width*scale)), max(1,round(src.height*scale)))
        crops.append(src.resize(size, Image.Resampling.LANCZOS))
    sheet = Image.new("L",(max(p.width for p in crops)+24,sum(p.height+24 for p in crops)),"white")
    offsets = []
    top = 8
    for pic in crops:
        sheet.paste(pic,(12,top))
        offsets.append(top)
        top += pic.height+24
    words = ocr(sheet)
    results = []
    for (rect,_,_), pic, top in zip(areas,crops,offsets):
        sx,sy = (rect[2]-rect[0])/pic.width,(rect[3]-rect[1])/pic.height
        results.append([dict(s=w["s"],x=rect[0]+(w["x"]-12)*sx,y=rect[1]+(w["y"]-top)*sy,
                             w=w["w"]*sx,h=w["h"]*sy) for w in words
                        if top <= w["y"]+w["h"]/2 < top+pic.height and w["x"]<pic.width+12])
    return results


def _on_card_footer(image, point, region, *, gray_art=False):
    x,y = map(round,point)
    h = max(4,round((region[3]-region[1])*.045))
    sample = np.asarray(image.crop((x-2*h,y-h,x+2*h,y+h)).convert("RGB"),dtype=np.int16)
    pale = (sample.min(axis=2)>125) & (np.ptp(sample,axis=2)<50)
    above = np.asarray(image.crop((x-h,y-6*h,x+h,y-2*h)).convert("RGB"),dtype=np.int16)
    if pale.mean()<=.5:return False
    if (np.ptp(above,axis=2)>42).mean()>.25:return True
    return gray_art and np.percentile(above.mean(axis=2),95)-np.percentile(above.mean(axis=2),5)>90


def _footer_rect(image, box):
    """Find the printed line inside a pale card footer at its current scale."""
    x,y,r,b = box
    w,h = r-x,b-y
    left,top = x+round(.1*w), b-round(.045*h)
    crop = image.crop((left,top,r-round(.1*w),b+round(.255*h))).convert("L")
    gray = np.asarray(crop,dtype=np.int16)
    k = max(3,round(.065*h))
    background = ndimage.grey_closing(gray,size=(k,k))
    ink = (background-gray>12) & (background>130)
    join = np.ones((3,max(3,round(w*.043))),dtype=bool)
    groups,_ = ndimage.label(ndimage.binary_dilation(ink,structure=join))
    candidates = []
    for sl in ndimage.find_objects(groups):
        if sl is None:
            continue
        sy,sx = sl
        if not .17*w<sx.stop-sx.start<=.84*w or not .042*h<sy.stop-sy.start<.21*h:
            continue
        cx,cy = (sx.start+sx.stop)/2,(sy.start+sy.stop)/2
        if abs(cx-crop.width/2)<=.22*w and .025*h<=top+cy-b<=.24*h:
            error = abs(cx-crop.width/2)/w + abs(top+cy-b-.105*h)/h
            candidates.append((error,sl))
    if not candidates:
        return None
    sy,sx = min(candidates,key=lambda item:item[0])[1]
    pad = max(2,round(.021*h))
    return (left+sx.start-pad,top+sy.start-pad,left+sx.stop+pad,top+sy.stop+pad)


def _inside_read_card(image,box,loose,height):
    """Attribute a disconnected foil stripe only inside two visible card rims."""
    x,y,r,b=box
    if not loose or b-y>=.7*height or r-x>=.5*height:
        return False
    for card in loose:
        cx,cy=card.click_point
        if max(abs(cx-x),abs(cx-r))>.57*height or not .35*height<cy-b<1.1*height:
            continue
        left=max(0,round(cx-.64*height))
        right=min(image.width,round(cx+.64*height))
        top=max(0,round(cy-.88*height))
        bottom=min(image.height,round(cy-.30*height))
        if right-left<5 or bottom<=top:
            continue
        pale=np.asarray(image.crop((left,top,right,bottom)).convert("RGB")).min(axis=2)>208
        rows=np.linspace(0,bottom-top-1,24).astype(int)[:,None]
        cols=np.arange(right-left)[None,:]
        rails=np.zeros(right-left,dtype=bool)
        for slope in (-.16,-.08,0,.08,.16):
            xs=cols+np.rint((rows-(bottom-top)/2)*slope).astype(int)
            rails|=(pale[rows,xs.clip(0,right-left-1)] & (xs>=0) & (xs<right-left)).mean(axis=0)>.88
        rails=np.flatnonzero(rails)+left
        lhs=rails[(rails<cx-.35*height)&(rails<=x+.04*height)]
        rhs=rails[(rails>cx+.35*height)&(rails>=r-.04*height)]
        if len(lhs) and len(rhs) and not np.any(abs(rails-cx)<.29*height):
            return True
    return False


def read_hand_view(image, region, names, *, memory=None):
    """Return the page and visible card instances; positions are window pixels."""
    names = sorted(set(names),key=lambda n:(-len(n),n))
    left,top,right,bottom=region
    controls = control_pair(image)
    # The calibrated hand is an initial search band. More cards can fan out
    # past its sides. The live action column bounds the right side.
    strip = region
    if controls and abs(right-controls[0]) < (right-left)*.45:
        strip = (max(0,left-round(.35*(right-left))),top,
                 max(right,min(image.width,controls[0])),bottom)
    candidates = card_boxes(image,strip)
    anchors = [box for box in candidates if left <= (box[0]+box[2])/2 <= right]
    baseline = np.median([b for x,y,r,b in anchors]) if anchors else None
    height = np.median([b-y for x,y,r,b in anchors]) if anchors else None
    boxes = [box for box in candidates if left <= (box[0]+box[2])/2 <= right or
             (anchors and abs(box[3]-baseline)<.31*height and .65*height<box[3]-box[1]<1.5*height
              and _footer_rect(image,box) is not None)]
    areas = []
    footers = [_footer_rect(image,box) for box in boxes]
    for (x,y,r,b),footer in zip(boxes,footers):
        w = r-x
        rect = footer or (x,b-round(.08*w),r,min(image.height,b+round(.35*w)))
        areas.append((rect,365,"caption"))
    # Independently read the hand strip so a legible footer still works when
    # neighboring illustrations overlap or have no separate color component.
    areas.append((strip,1600,"strip"))
    # A foil or gray illustration may have no complete color component. Read
    # just the printed baseline as well, without the art competing for OCR.
    title_band=(left,top+round(.68*(bottom-top)),strip[2],bottom)
    areas.append((title_band,1900,"caption"))
    if controls:
        x,y,w,h = controls
        areas.append(((x,y,min(image.width,x+w),min(image.height,y+2*h)),round(w*1.45),"button"))
        areas.append(((int(image.width*.27),int(image.height*.59),int(image.width*.65),int(image.height*.86)),850,"button"))
    readings = _ocr_crops(image,areas)
    if controls:
        buttons,prompt = ("".join(w["s"] for w in line).replace(" ","") for line in readings[-2:])
        if not boxes and not any(k in buttons+prompt for k in ("使用","已选","跳过","请选择你想要的牌")):
            rect,width,_=areas[-2]
            crop=_local_contrast(image.crop(rect),True)
            height=round(crop.height*width/crop.width)
            isolated=crop.resize((width,height),Image.Resampling.BICUBIC)
            buttons="".join(w["s"] for w in ocr(isolated)).replace(" ","")
        if "使用" in buttons:
            page = "灵感施放"
        elif "已选" in buttons or "跳过" in buttons or "请选择你想要的牌" in prompt:
            page = "卡包选牌"
        else:
            page = "对局候选"
    else:
        page = "场景未确认"
    if page in ("对局候选","场景未确认"):
        slots=fan_slots(image,strip,boxes)
        if slots:
            words,fragments=footer_readings(image,slots,ocr)
            following=slots[1:]+[None]
            labels=[recognize_slot(image,s,nxt,word,fragment,names,INPUTS)
                    for s,nxt,word,fragment in zip(slots,following,words,fragments)]
            labels=rank_by_memory(labels,memory)
            hand=[]
            for s,nxt,word,label in zip(slots,following,words,labels):
                h=s.bottom-s.top
                def inside(y):
                    right=nxt.left_at(y)-.05*h if nxt else min(s.end,s.left_at(y)+.87*h)
                    return (round((s.left_at(y)+right)/2),round(y))
                hand.append(Card(label.name,inside(s.top+.52*h)," / ".join(dict.fromkeys(word)),
                                 inside(s.bottom+.09*h),label.candidates,label.evidence))
            return page,hand
    all_hits = [[] for _ in boxes]
    loose = []
    hits_seen=[]
    for name,p in (*_name_hits(readings[len(boxes)],names),*_name_hits(readings[len(boxes)+1],names)):
        if any(n==name and abs(p[0]-q[0])<.085*(bottom-top)
               and abs(p[1]-q[1])<.075*(bottom-top) for n,q in hits_seen):
            continue
        gray=card_styles(INPUTS).get(name)==(True,None)
        if not _on_card_footer(image,p,strip,gray_art=gray):
            continue
        hits_seen.append((name,p))
        matches = [(abs(p[0]-(x+r)/2), i) for i,(x,y,r,b) in enumerate(boxes)
                   if x <= p[0] <= r and b-.18*(b-y) <= p[1] <= b+.42*(b-y)]
        if matches:
            all_hits[min(matches)[1]].append((name,p))
        else:
            loose.append(Card(name,tuple(map(round,p)),name,tuple(map(round,p))))
    cards = []
    retries = []
    retry_slots = []
    art_height=max((b-y for x,y,r,b in boxes),default=0)
    for i,box in enumerate(boxes):
        x,y,r,b = box
        words = readings[i]
        raw = "".join(w["s"] for w in sorted(words,key=lambda w:w["x"])).replace(" ","")
        hits = [(n,p) for n,p in _name_hits(words,names) if x<=p[0]<=r] + all_hits[i]
        labels = {n for n,_ in hits}
        match = _icon_name(image,box,names)
        if match:
            labels.add(match)
        name = next(iter(labels)) if len(labels)==1 else "?"
        point = next((tuple(map(round,p)) for n,p in hits if n==name),None)
        if name!="?" and footers[i]:
            l,t,end,base=footers[i]
            if point is None or (l<=point[0]<=end and t<=point[1]<=base):
                point=((l+end)//2,(t+base)//2)
        if controls and x <= controls[0]+controls[2]/2 <= r and controls[1] <= (y+b)/2 <= controls[1]+2*controls[3]:
            continue
        if (name=="?" and box==boxes[-1] and right-r<=max(4,(b-y)*.04)
                and is_action_panel(image,box)):
            continue
        if name=="?" and not hits:
            if _inside_read_card(image,box,loose,art_height):
                continue
            retry_slots.append((len(cards),match))
            retries.append(((x,b-round(.07*(r-x)),r,b+round(.36*(r-x))),365,"caption"))
        cards.append(Card(name,((x+r)//2,(y+b)//2),raw,point))
    # A raised card or a pale cost badge can hide part of the narrow title.
    # Retry those cases with the whole footer, without lowering icon thresholds.
    if retries:
        for (i,match),words in zip(retry_slots,_ocr_crops(image,retries)):
            hits=list(_name_hits(words,names))
            found={n for n,_ in hits}
            if len(found)==1:
                name,p=hits[0]
                if match in (None,name):
                    cards[i]=Card(name,cards[i].center,"".join(w["s"] for w in words),tuple(map(round,p)))
    cards.extend(loose)
    return page, sorted(cards,key=lambda c:c.click_point[0])


def read_hand(image, region, names, *, memory=None):
    page,cards = read_hand_view(image,region,names,memory=memory)
    if page in ("灵感施放","卡包选牌"):
        raise RuntimeError(f"当前为{page}，请在对局手牌出现后出牌。")
    return cards


def grid_centers(corners, width, height, cells=None):
    # The anchors always describe the original rectangle, even after buying land.
    dst = np.array(corners, dtype=float)
    src = [(0,0),(width-1,0),(0,height-1),(width-1,height-1)]
    rows, targets = [], []
    for (x,y),(u,v) in zip(src,dst):
        rows.extend(([x,y,1,0,0,0,-u*x,-u*y], [0,0,0,x,y,1,-v*x,-v*y]))
        targets.extend((u,v))
    try:
        a = np.linalg.solve(rows,targets)
    except np.linalg.LinAlgError as exc:
        raise ValueError("四个基准格无法确定棋盘，请按次序重新选择。") from exc
    def project(x,y):
        d=a[6]*x+a[7]*y+1
        if abs(d)<1e-8:
            raise ValueError("格子超出有效投影范围，请重新核对四个基准格。")
        return (round((a[0]*x+a[1]*y+a[2])/d),round((a[3]*x+a[4]*y+a[5])/d))
    if cells is None:
        cells = ((x,y) for y in range(height) for x in range(width))
    return {cell: project(*cell) for cell in cells}


def signature(image, center, radius):
    x, y = center
    crop = image.crop((x-radius,y-radius,x+radius+1,y+radius+1)).convert("RGB")
    return np.asarray(crop.resize((8,8)), dtype=np.int16)


def changed(first, second):
    return float(np.abs(first-second).mean()) > 17


def tooltip_name(image, previous, names, *, above=None):
    """Read the heading of a newly opened dark building tooltip."""
    rgb=np.asarray(image.convert("RGB"),dtype=np.int16)
    old=np.asarray(previous.convert("RGB"),dtype=np.int16)
    dark=(rgb.max(axis=2)<154) & (rgb.max(axis=2)-rgb.min(axis=2)<75)
    delta=(np.abs(rgb-old).mean(axis=2)>28)
    # Work at quarter resolution to connect text holes while retaining panel edges.
    mask=ndimage.binary_closing((dark & delta)[::4,::4],iterations=2)
    labels,_=ndimage.label(mask)
    panels=[]
    for box in ndimage.find_objects(labels):
        if not box:continue
        ys,xs=box
        w,h=4*(xs.stop-xs.start),4*(ys.stop-ys.start)
        if w>.10*image.width and h>.06*image.height and .8<w/h<4.5 and mask[box].mean()>.52:
            panels.append((w*h,(4*xs.start,4*ys.start,4*xs.stop,4*ys.stop)))
    if above:
        px,py=above
        panels=[p for p in panels if p[1][0]<=px<=p[1][2] and
                -.02*image.height<=py-p[1][3]<=.32*image.height]
    for _,(x,y,r,b) in sorted(panels,reverse=True)[:2]:
        title=image.crop((x,y,r,y+int((b-y)*.33)))
        title=ImageOps.autocontrast(ImageOps.grayscale(title))
        title=title.resize((title.width*2,title.height*2),Image.Resampling.LANCZOS)
        words=ocr(title)
        if above:
            # The description can mention other cards. Accept only a name at the start
            # of the top line of the panel that appeared above this particular slot.
            headings=[w for w in words if w["x"]<.55*title.width and any("\u4e00"<=c<="\u9fff" for c in w["s"])]
            if not headings:continue
            baseline=min(w["y"]+.5*w["h"] for w in headings)
            words=sorted((w for w in words if abs(w["y"]+.5*w["h"]-baseline)<.7*w["h"]),
                         key=lambda w:w["x"])
        raw="".join(w["s"] for w in words).replace(" ","")
        found=[n for n in names if (raw.startswith(n) if above else n in raw)]
        if len(found)==1:return found[0]
    return None
