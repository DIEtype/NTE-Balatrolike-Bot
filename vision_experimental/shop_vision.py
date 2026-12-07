"""Screen observations for the recorded PC card shop, in normalized 1920×1080 coordinates."""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import json
import re
import unicodedata

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage
from vision import INPUTS, ocr
from guide_policy import ROWS_BY_NAME, VOUCHERS, MANUAL

class Unreadable(ValueError):pass

def normal(frame):
    if abs(frame.width/frame.height-16/9)>.025:raise Unreadable("商店尚未核实这个画面比例")
    return frame if frame.size==(1920,1080) else frame.resize((1920,1080),Image.Resampling.LANCZOS)

def client(point,size):
    return tuple(round(v*s/ref) for v,s,ref in zip(point,size,(1920,1080)))

def clean(s):
    return unicodedata.normalize("NFKC",s).replace(" ","")

def lines(words):
    rows=[]
    for w in sorted(words,key=lambda w:w["y"]+w["h"]/2):
        y=w["y"]+w["h"]/2
        if not rows or abs(y-rows[-1][0])>max(6,w["h"]*.56):
            rows.append((y,[]))
        rows[-1][1].append(w)
    return [clean("".join(w["s"] for w in sorted(row,key=lambda w:w["x"]))) for _,row in rows]

def read_fields(frame,areas):
    # One OCR process for a neutral shelf, including isolated numbers and captions.
    strips=[]
    for x,y,r,b in areas:
        part=frame.crop((x,y,r,b)).convert("L")
        part=ImageOps.autocontrast(part,cutoff=1)
        strips.append(part.resize((part.width*2,part.height*2),Image.Resampling.BICUBIC))
    out=Image.new("L",(max(p.width for p in strips)+28,sum(p.height+16 for p in strips)+16),255)
    offsets=[];y=8
    for strip in strips:
        out.paste(strip,(12,y));offsets.append((y,y+strip.height));y+=strip.height+16
    words=ocr(out)
    return ["".join(lines([w for w in words if a<=w["y"]+w["h"]/2<b])) for a,b in offsets]

@lru_cache(maxsize=1)
def catalog():
    data=json.loads((INPUTS/"shop-reference.json").read_bytes())
    names={v["name"]:kind for kind,rows in data["cards"].items() for v in rows.values()}
    names.update({n:"券" for n in VOUCHERS})
    from reference_engine.play.scoring import ROWS
    for k,v in ROWS.items():
        if k.startswith("Coupons/"):names[v["label"]]="券"
    return names

def shop_landmarks(im):
    a=np.asarray(im)
    for x in (750,1500):
        r,g,b=map(int,a[170,x,:3])
        if g-r<55 or b-r<45:return False
    return all(a[y,x,:3].min()>140 for x,y in ((1290,991),(1805,993)))

def component_boxes(mask,step=1):
    labels,_=ndimage.label(mask)
    for box in ndimage.find_objects(labels):
        if box:
            y,x=box
            yield (x.start*step,y.start*step,x.stop*step,y.stop*step)

def popup_box(im):
    a=np.asarray(im.resize((960,540),Image.Resampling.BILINEAR),dtype=np.int16)
    mask=(a.min(2)>194)&(np.ptp(a,axis=2)<32)
    found=[]
    for x,y,r,b in component_boxes(mask,2):
        if not (295<=r-x<=1150 and 92<=b-y<=660 and y>80):continue
        # A real tooltip has a connected white frame on all four sides.
        sub=mask[y//2:b//2,x//2:r//2]
        if sub[:8].sum(1).max()<.65*sub.shape[1] or sub[-8:].sum(1).max()<.65*sub.shape[1]:continue
        vertical=np.where(sub.sum(0)>.6*sub.shape[0])[0]
        if not len(vertical):continue
        left=x+2*int(vertical[0]); right=(1920 if r>=1918 else x+2*int(vertical[-1]))
        if right-left>.66*(r-x):found.append((left,y,right,b))
    if len(found)>1:raise Unreadable("多个说明框重叠")
    return found[0] if found else None

@dataclass(frozen=True)
class Info:
    name:str
    kind:str
    edition:str=""
    shown:float|None=None

TAGS=("银河","全息","闪箔","多彩","炫彩","负片","免占位","闪亮")

def tag_patches(im,box):
    x,y,r,b=box
    a=np.asarray(im.crop((x+12,y+74,min(r,x+165),b-9)),dtype=int)
    colorful=(np.ptp(a,axis=2)>29)&(a.max(2)>95)
    ys=np.where((colorful[:,8:37].sum(1)>=14)&(colorful[:,63:115].sum(1)>=16))[0]
    for run in np.split(ys,np.where(np.diff(ys)>1)[0]+1):
        if not 11<=len(run)<=45:continue
        mid=run[len(run)//2]
        xs=np.where(colorful[mid-3:mid+4].sum(0)>=4)[0]
        groups=np.split(xs,np.where(np.diff(xs)>16)[0]+1)
        if not len(xs) or not len(groups[0]) or groups[0][0]>22:continue
        end=min(137,xs[-1]+1)
        start=xs[0]
        if not 85<=end-start<=133:continue
        # The title glyphs stay white with a dark outline on animated foil backgrounds.
        center=x+12+(end+start)//2
        w=round((end-start)*.22);h=round(len(run)*.47)
        part=im.crop((center-w,y+74+mid-h,center+w+1,y+74+mid+h+1))
        mask=np.asarray(part.convert("L").resize((32,16)))>213
        yield mask

def rack_arrow(im,box,point):
    x,y,r,b=box
    if not 75<x-point[0]<150:return False
    for dx,min_height,max_height in ((22,15,36),(32,5,23)):
        section=np.asarray(im.crop((x-dx,y+10,x-dx+1,b-10)),int)[:,0]
        ys=np.where((section.min(1)>195)&(np.ptp(section,axis=1)<32))[0]
        spans=(g for g in np.split(ys,np.where(np.diff(ys)>1)[0]+1) if min_height<=len(g)<=max_height)
        if not any(abs(y+10+(g[0]+g[-1])/2-point[1])<=7 for g in spans):return False
    return True

def tooltip(im,point,expected=None,title_hint=None):
    box=popup_box(im)
    if not box:raise Unreadable("未见完整商品说明框")
    x,y,r,b=box;px,py=point
    if px<130 and not rack_arrow(im,box,point):raise Unreadable("说明框指向了别的策略槽位")
    # Shelf/rack tips appear to either side. Pack tips are above the hovered disc.
    side=(min(abs(px-x),abs(px-r))<=255 and y-35<=py<=b+40)
    above=(x<=px<=r and 0<=py-b<=220)
    if not (side or above):raise Unreadable("说明框与悬停位置不对应")
    panel=im.crop((x+10,y+8,r-9,b-8))
    rows=lines(ocr(panel))
    if not rows:raise Unreadable("说明框未读到标题")
    header="".join(lines(ocr(panel.crop((0,0,min(panel.width-30,int(panel.width*.63)),min(64,panel.height))))))
    packs={"策略卡包":"策略包","建筑卡包":"建筑包","功能卡包":"功能包","灵感卡包":"灵感包"}
    candidates=set()
    for raw in (header,rows[0]):
        title=re.split(r"普通|稀有|史诗|传说|\d选\d",raw)[0].strip("：:·[]【】《》()|「」")
        if title in catalog():candidates.add((title,catalog()[title]))
        if title_hint in catalog() and title in (title_hint+"有",title_hint+"通",title_hint+"诗"):
            candidates.add((title_hint,catalog()[title_hint]))
        for k,v in packs.items():
            if title in (k,"标准"+k,"巨型"+k,"超级"+k,"基础"+k):candidates.add((v,"包"))
    if not candidates and rows[0][-1:] in {"有","通","诗"}:
        # The full line sometimes joins the last rarity glyph to the name.
        # Confirm it independently in a larger crop of the left half of the header.
        left=panel.crop((0,0,panel.width//2,min(62,panel.height)))
        left=ImageOps.expand(left.resize((2*left.width,2*left.height)),border=14,fill="white")
        check="".join(lines(ocr(left))).strip("：:·[]【】《》()|「」")
        if check==rows[0][:-1] and check in catalog():candidates.add((check,catalog()[check]))
    if len(candidates)!=1:raise Unreadable("未唯一识别说明框标题："+header+" / "+rows[0])
    name,kind=candidates.pop()
    if expected and kind!=expected:raise Unreadable(f"期待{expected}，读到{kind} {name}")
    tags=[("多彩" if t=="炫彩" else t) for t in TAGS if any(row.startswith(t) for row in rows[1:])]
    for row in rows[1:]:
        for phrase,tag in (("提供+50基础积分","闪箔"),("提供+1倍率","全息"),("总倍率×1.5","多彩"),
                           ("额外触发一次效果","银河"),("不占用策略","免占位")):
            if phrase in row and tag not in tags:tags.append(tag)
    if kind in ("建筑","功能","策略"):
        patches=list(tag_patches(im,box))
        for patch in patches:
            ranked=sorted((min((patch!=np.array(v)).mean() for v in refs),k) for k,refs in assets()["tags"].items())
            if ranked[0][0]<.18 and ranked[1][0]-ranked[0][0]>.035:tags.append(ranked[0][1])
        if len(set(tags))<len(patches):raise Unreadable(name+" 有未读清的词条")
    shown=None
    for row in rows[1:]:
        if name in MANUAL and "当前成长" in row:
            pattern=(r"[+＋]([0-9.]+)积分" if name=="冰淇淋" else
                     r"[xX×]([0-9.]+)倍率" if name in {"工资帽","精致生活"} else r"[+＋]([0-9.]+)倍率")
            match=re.search(pattern,row)
            if match:shown=float(match[1])
    return Info(name,kind,"+".join(sorted(set(tags))),shown)

def sell_panel(im,point,expected):
    """Resolve the arrow, title, quoted coin amount and sell button on the same panel."""
    box=popup_box(im)
    if not shop_landmarks(im) or not box:raise Unreadable("未见商店中的策略出售面板")
    x,y,r,b=box
    if not rack_arrow(im,box,point):raise Unreadable("出售面板指向了别的槽位")
    info=tooltip(im,point,"策略",expected.name)
    if info!=expected:raise Unreadable("待售实例的牌名、词条或当前成长发生变化")
    panel=im.crop(box)
    words=ocr(panel)
    rows=lines(words)
    if not any("出售价格" in v for v in rows) or not rows or rows[-1]!="出售":
        raise Unreadable("未同时读到出售价格和出售按钮")
    word_y=max(w["y"]+w["h"]/2 for w in words)
    button=(round((x+r)/2)+min(56,(r-x)//10),round(y+word_y))
    if not b-92<=button[1]<=b-33:raise Unreadable("出售按钮不在面板底部")
    band_top=button[1]-97
    region=im.crop((x+int(.44*(r-x)),band_top,r-22,button[1]-38))
    red,green,blue=np.asarray(region,int).transpose(2,0,1)
    mask=(red>160)&(green>116)&(green<235)&(blue<green-30)
    coins=[q for q in component_boxes(mask) if 11<=q[2]-q[0]<=25 and 14<=q[3]-q[1]<=27]
    if len(coins)!=1:raise Unreadable("策略售价的金币图标未核实")
    l,t,right,bot=coins[0]
    edge=x+int(.44*(r-x))+right
    crop=im.crop((edge+1,band_top+t-5,edge+68,band_top+bot+5))
    price=digits(crop)
    return price,button

@lru_cache(maxsize=1)
def assets():
    return json.loads((INPUTS / "shop_hud.json").read_bytes())

def glyphs(part):
    a=np.asarray(part.convert("RGB"),dtype=np.int16)
    level=a.min(2); peak=float(np.percentile(level,98))
    mask=(level>max(85,peak-55))&(np.ptp(a,axis=2)<47)
    groups=ndimage.find_objects(ndimage.label(mask.any(0))[0])
    result=[]
    for group in groups:
        chunk=mask[:,group[0]];ys=np.where(chunk.any(1))[0]
        if not len(ys):continue
        shape=chunk[ys[0]:ys[-1]+1]
        h,w=shape.shape
        if h<9 or w<3:continue
        im=Image.fromarray(shape.astype("uint8")*255).resize((14,22),Image.Resampling.BOX)
        result.append((w/h,(np.asarray(im)>127).ravel()))
    return result

def digits(part):
    seen=glyphs(part)
    if not seen or len(seen)>6:raise Unreadable("价格或余额数字被遮挡")
    chars=[]
    for ratio,bits in seen:
        scores={}
        for ch,ar,s in assets()["digits"]:
            ref=np.frombuffer(s.encode("ascii"),dtype="uint8")==49
            dist=float((bits!=ref).mean()+.17*abs(ar-ratio))
            scores[ch]=min(dist,scores.get(ch,10))
        first,second=sorted(scores,key=scores.get)[:2]
        if scores[first]>.19 or scores[second]-scores[first]<.023:raise Unreadable("金额数字不能唯一匹配")
        chars.append(first)
    return int("".join(chars))

def signature(im,box):
    a=np.asarray(im.crop(box).convert("L").resize((44,15),Image.Resampling.BILINEAR),dtype=float)
    return np.clip((a-a.mean())/max(10,a.std()),-3,3)

def matches(im,box,key,limit=.37):
    return np.abs(signature(im,box)-np.array(assets()["marks"][key])).mean()<limit

def pack_art(im,point):
    x,y=point
    return np.asarray(im.crop((x-47,y-45,x+47,y+45)).convert("RGB").resize((20,20),Image.Resampling.BILINEAR),dtype=int)

def known_pack(im,point):
    sample=pack_art(im,point)
    ranked=sorted((np.abs(sample-np.asarray(ref)).mean(),name) for name,ref in assets()["packs"].items())
    if ranked[0][0]<10 and ranked[1][0]-ranked[0][0]>9:return ranked[0][1]

def sealed_pack(im):
    if shop_landmarks(im) or not matches(im,(871,285,1049,315),"open_prompt",.45):return False
    text=read_fields(im,[(680,196,1240,355)])[0]
    return "策略卡包" in text and "点击打开卡包" in text

def chapter_after_exit(im):
    from chapter_screen import page_kind
    if shop_landmarks(im):return False
    if page_kind(im)=="章节预览":return True
    fields=read_fields(im,[(210,340,544,410),(763,340,1100,410),(1325,340,1670,410),(1285,604,1640,682)])
    return all("通关所需分数" in s for s in fields[:3]) and "boss" in fields[3].lower()

def buy_button(im,i):
    x,cy=POINTS[i]
    a=np.asarray(im.crop((x-75,cy+20,x+76,PRICE_Y[i]-27)),dtype=int)
    r,g,b=a.transpose(2,0,1)
    mask=(r>185)&(g>103)&(g<220)&(b<99)
    for l,t,right,bot in component_boxes(mask):
        if not (118<=right-l<=150 and 26<=bot-t<=48):continue
        y=cy+20+bot-17
        if any(matches(im,(x-22,y-12+k,x+23,y+10+k),"buy",.49) for k in range(-3,4)):
            return x,y

REFRESH_LABEL=(1174,184,1298,219)
EXIT_LABEL=(1657,967,1784,1019)

CENTERS=(702,898,1094,1290)
# index 0 is the voucher; 1..4 are the upper row and 5..8 the lower row.
POINTS=((410,652),)+tuple((x,y) for y in (411,705) for x in CENTERS)
PRICE_Y=(854,)+(552,)*4+(844,)*4

def physical_offer(im,i):
    x,y=POINTS[i]
    if not i:return "券"
    if i>=7:return "包"
    a=np.asarray(im)
    # Printed cards have a very light footer, where medallions have the dark shelf background.
    footer=a[y+61:y+74,x-60:x+60]
    return "牌" if (footer.min(2)>155).mean()>.38 else "策略"

def coin(im,x,y):
    a=np.asarray(im.crop((x-90,y-15,x+83,y+16)),dtype=np.int16)
    red,green,blue=a.transpose(2,0,1)
    mask=(red>92)&(green>62)&(blue<green-21)&(red>blue+51)
    boxes=[q for q in component_boxes(mask) if q[2]-q[0]>=12 and q[3]-q[1]>=15]
    if len(boxes)!=1:return None
    return x-90+boxes[0][2]

def empty_slot(im,x,y):
    # An empty direct slot shows a centered grey diagonal slash on a dark unbroken tile.
    a=np.asarray(im.crop((x-44,y-43,x+45,y+44)).convert("L"),dtype=int)
    xx,yy=np.meshgrid(np.arange(89)-44,np.arange(87)-43)
    slash=max(a[(abs(xx+yy-offset)<3)&(abs(xx)<25)].mean() for offset in range(-12,17))
    return a.max()<125 and a.std()<18 and slash>a.mean()+4

def numeric(text):
    if not re.fullmatch(r"[0-9]{1,6}",text):raise Unreadable("数字未读清："+repr(text))
    return int(text)

@dataclass(frozen=True)
class Shelf:
    gold:int
    fee:int
    prices:tuple   # None = empty, -1 = sold
    captions:tuple

def shelf(im,*,captions_enabled=True):
    if not shop_landmarks(im):raise Unreadable("不在可操作的卡牌商店")
    # Read labels of both controls as well as their colored panels before mapping clicks.
    refresh_coin=coin(im,1358,201)
    if refresh_coin is None:raise Unreadable("刷新价格被遮挡")
    if not matches(im,REFRESH_LABEL,"refresh") or not matches(im,EXIT_LABEL,"exit"):
        raise Unreadable("商店操作按钮未核实")
    gold=digits(im.crop((113,48,207,91)))
    fee=digits(im.crop((refresh_coin+1,182,1381,221)))
    captions=[];prices=[None]*9;names=[""]*9;areas=[]
    for i,((x,cy),y) in enumerate(zip(POINTS,PRICE_Y)):
        edge=coin(im,x,y)
        if edge is None:
            if i in (5,6) and empty_slot(im,x,cy):continue
            raise Unreadable(f"货位 {i} 的价格被遮挡或未读清")
        price_rect=(edge+2,y-17,x+76,y+16)
        sold=any(matches(im,(edge+4+dx,y-15+dy,edge+81+dx,y+16+dy),"sold")
                 for dx in (0,2,-2,4,-4) for dy in (0,-1,1))
        prices[i]=-1 if sold else digits(im.crop(price_rect))
        if captions_enabled and prices[i]>=0 and physical_offer(im,i)=="牌":
            x,cy=POINTS[i];captions.append(i);areas.append((x-66,cy+69,x+65,cy+98))
    for i,t in zip(captions,read_fields(im,areas) if areas else ()):
        t=t.strip("[]【】()|「」")
        if catalog().get(t) in ("建筑","功能","灵感"):names[i]=t
    return Shelf(gold,fee,tuple(prices),tuple(names))

def rack_points(im):
    """Fit the two visible sides of each badge, including the compressed full rack."""
    a=np.asarray(im,dtype=np.int16)
    region=a[280:736,64:126]
    bright=(region.max(2)>154)|(np.ptp(region,axis=2)>50)
    active=np.where(bright.sum(1)>8)[0]
    if not len(active):return ()
    top=active[0]+280
    options=[]
    for n in range(1,13):
        pitch=min(70,350/max(1,n-1))
        centers=np.rint(689-pitch*np.arange(n)).astype(int)
        if abs(centers[-1]-42-top)>15:continue
        ys=np.arange(centers[-1]-31,724)
        radius=np.sqrt(np.maximum(0,43**2-(ys[:,None]-centers)**2)).max(1)
        strip=np.abs(a[ys,42:96]-a[ys,45:46]).mean(2)>24
        left=np.where(strip.any(1),strip.argmax(1)+42,95)
        error=np.minimum(np.abs(95-radius-left),10).mean()
        options.append((error,tuple((95,int(v)) for v in centers)))
    options.sort()
    if not options or options[0][0]>4.2 or len(options)>1 and options[1][0]-options[0][0]<.32:
        raise Unreadable("左侧策略栏仍在移动或槽距未核实")
    return options[0][1]

def icon_pixels(im):
    return np.asarray(im.convert("RGB").resize((32,32),Image.Resampling.BILINEAR),dtype=np.float32)

@lru_cache(maxsize=1)
def icon_library():
    entries=[]
    for sub in ("公开原图","实拍"):
        for f in sorted((INPUTS/"核查/策略图标补全_20261125"/sub).glob("*.png")):
            if f.stem in ROWS_BY_NAME:
                with Image.open(f) as im:entries.append((f.stem,icon_pixels(im)))
    return tuple(n for n,_ in entries),np.stack([a for _,a in entries])

def icon_guess(im,point,radius,overlap=False):
    names,templates=icon_library()
    yy,xx=np.mgrid[0:32,0:32]
    zone=((xx-15.5)**2+(yy-15.5)**2<13**2)
    if overlap:zone&=yy>=12
    library=templates[:,zone]
    x,y=point;costs=[]
    for scale in (.94,1.02,1.10):
        r=round(radius*scale)
        sample=icon_pixels(im.crop((x-r,y-r,x+r,y+r)))[zone]
        diff=np.abs(library-sample).mean(2)
        # Trim some pixels affected by the edition overlay, CRT or pointer.
        costs.append(np.minimum(diff,88).mean(1))
    best={}
    for name,v in zip(names,np.min(costs,axis=0)):best[name]=min(v,best.get(name,999))
    first,second=sorted(best,key=best.get)[:2]
    return first if best[first]<31 and best[second]-best[first]>5 else None

def pack_points(im):
    a=np.asarray(im)
    mask=a[423:567,320:1600].min(2)>162
    xs=np.where(mask.sum(0)>18)[0]
    if not len(xs):raise Unreadable("未读到策略包候选")
    groups=np.split(xs,np.where(np.diff(xs)>22)[0]+1)
    if not all(80<len(g)<=145 for g in groups) or not 2<=len(groups)<=5:
        raise Unreadable("卡包候选图标不完整")
    return tuple((int((g[0]+g[-1])/2+320),496) for g in groups)

PACK_COUNT=(1610,889,1729,939)
PACK_PROMPT=(851,936,1069,977)
def pack_selected(im,points):
    actual=pack_points(im)
    if len(actual)!=len(points) or any(abs(a[0]-p[0])>5 for a,p in zip(actual,points)):
        raise Unreadable("卡包候选位置已变")
    yy,xx=np.mgrid[-70:70,-70:70]
    ring=(xx**2+yy**2>53**2)&(xx**2+yy**2<69**2)
    chosen=set()
    for i,(x,y) in enumerate(actual):
        r,g,b=np.asarray(im.crop((x-70,y-70,x+70,y+70)),dtype=int).transpose(2,0,1)
        ratio=((r>165)&(r-g>65)&(b-g>16))[ring].mean()
        if ratio>.28:chosen.add(i)
        elif ratio>.1:raise Unreadable("选牌高亮仍在变化")
    return chosen

def pack_count(im):
    if shop_landmarks(im) or not matches(im,PACK_PROMPT,"pack_prompt",.53):return None
    for count,key in (((0,1),"pick0"),((1,1),"pick1")):
        if matches(im,PACK_COUNT,key,.34):return count
    t=read_fields(im,[(1598,883,1742,942)])[0]
    m=re.search(r"([012])/([12])",t)
    if m and int(m[1])<=int(m[2]):return int(m[1]),int(m[2])
    raise Unreadable("未读清卡包已选数量")
