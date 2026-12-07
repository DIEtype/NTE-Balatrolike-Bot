"""Read a compressed row using its individual white rims and exposed artwork."""
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import json
import colorsys
import numpy as np
from PIL import Image, ImageOps, ImageDraw, ImageFont
from scipy import ndimage, signal


@dataclass(frozen=True)
class Slot:
    x: int
    slope: float
    top: int
    bottom: int
    pitch: float
    end: int

    def left_at(self, y):
        return self.x + (y-self.top)*self.slope


def fan_slots(image, region, boxes):
    l,t,r,b=region
    heights=[y2-y for x,y,x2,y2 in boxes if y2-y>(b-t)*.46]
    if len(heights)<4 or (r-l)<(b-t):
        return []
    h=float(np.median(heights))
    anchors=[box for box in boxes if .84*h<box[3]-box[1]<1.17*h]
    if len(anchors)<4 or np.median([q[2]-q[0] for q in anchors])>.67*h:
        return []
    top=int(np.median([q[1] for q in anchors]))
    rows=top+np.linspace(.065,.48,30)*h
    yy=np.rint(rows-t).astype(int)[:,None]
    if yy.min()<0 or yy.max()>=b-t:
        return []
    values=np.min(np.asarray(image.crop(region).convert("RGB"),dtype=np.int16),axis=2)
    cols=np.arange(r-l)[None,:]
    slopes=np.linspace(-.18,.18,13)
    scores=[]
    for slope in slopes:
        xx=np.clip(cols+np.rint((rows-top)*slope).astype(int)[:,None],round(.08*h),r-l-1-round(.08*h))
        pale=values[yy,xx-round(.020*h)]
        inside=values[yy,xx+round(.019*h)]
        flank=values[yy,xx-round(.065*h)]
        contrast=np.minimum(pale-inside,pale-.70*flank-22)
        scores.append(np.median(np.maximum(0,contrast)*(pale>150),axis=0))
    scores=np.array(scores)
    best=scores.max(axis=0)
    peaks=signal.find_peaks(best,height=22,prominence=13,distance=max(1,.18*h))[0]
    diffs=np.diff(peaks)
    typical=diffs[(diffs>.32*h)&(diffs<.66*h)]
    if len(typical)<4:
        return []
    pitch=float(np.median(typical))
    # Every returned slot needs its own rim. A regular gap alone never creates a card.
    chains=[]
    for i,p in enumerate(peaks):
        chain=max((chains[j] for j in range(i) if .78*pitch<p-peaks[j]<1.23*pitch),
                  key=lambda path:(len(path),best[path].sum()),default=[])
        chains.append(chain+[p])
    if not chains:
        return []
    chain=max(chains,key=lambda path:(len(path),best[path].sum()))
    xs=np.array(chain)+l
    if len(xs)<6 or any(np.min(abs(xs-q[0]))>.50*pitch for q in anchors):
        return []
    # Do not substitute a partial run of rims for a longer hand.
    if any((.65*pitch<xs[0]-(p+l)<1.65*pitch or .65*pitch<p+l-xs[-1]<1.65*pitch)
           for p in peaks if best[p]>45):
        return []
    anchor_x=np.array([q[0] for q in anchors])
    def baseline(index):
        fit=np.polynomial.Polynomial.fit(anchor_x,[q[index] for q in anchors],min(2,len(set(anchor_x))-1))
        return np.rint(np.clip(fit(xs),min(q[index] for q in anchors)-.08*h,max(q[index] for q in anchors)+.12*h)).astype(int)
    tops,bottoms=baseline(1),baseline(3)
    tilt=[]
    for p in chain:
        good=slopes[scores[:,p]>=best[p]-.08*best[p]]
        tilt.append(float(np.mean(good)))
    # The photographed fan tilts progressively from left to right.
    smooth=np.polynomial.Polynomial.fit(xs,tilt,1)(xs).clip(-.23,.23)
    return [Slot(int(x),float(s),int(y),int(end),pitch,r) for x,s,y,end in zip(xs,smooth,tops,bottoms)]


def footer_readings(image,slots,ocr):
    sheet=Image.new("L",(440,90*len(slots)+10),255)
    copies=[]
    fragments=[]
    for i,slot in enumerate(slots):
        h=slot.bottom-slot.top
        y=slot.bottom+.16*h
        left=round(slot.left_at(y)+.035*h)
        right=round(slots[i+1].left_at(y)-.033*h) if i+1<len(slots) else min(slot.end,round(slot.left_at(y)+.96*h))
        rect=(left,round(slot.bottom+.035*h),max(left+1,right),round(slot.bottom+.30*h))
        crop=ImageOps.autocontrast(image.crop(rect).convert("L"),cutoff=1)
        a=np.asarray(crop)
        mask=(a<110)
        # Remove the sloping lower border of this card and the rim of its neighbour.
        ink=ndimage.label(mask)[0]
        keep=np.zeros_like(mask)
        for j,part in enumerate(ndimage.find_objects(ink),1):
            if part is None:continue
            ys,xs=part
            if ys.start>.59*crop.height or ys.stop-ys.start>.68*crop.height or xs.stop-xs.start>.88*crop.width:
                continue
            if xs.start<.02*crop.width or (xs.start>.92*crop.width and xs.stop==crop.width):
                continue
            keep[part]|=ink[part]==j
        if keep.any():
            ys,xs=np.where(keep)
            pix=Image.fromarray(np.where(ndimage.binary_dilation(keep),a,255).astype(np.uint8))
            crop=pix.crop((xs.min(),ys.min(),xs.max()+1,ys.max()+1))
            # Keep the right-hand visible extent for comparing clipped prefixes.
            observed=pix.crop((xs.min(),ys.min(),pix.width,ys.max()+1))
            scale=276/h
            observed=observed.resize((max(1,round(observed.width*scale)),max(1,round(observed.height*scale))),Image.Resampling.BILINEAR)
            fragments.append(np.asarray(observed)<145)
        else:
            fragments.append(None)
        ratio=min(360/crop.width,42/max(crop.height,.07*h))
        crop=crop.resize((max(1,round(crop.width*ratio)),max(1,round(crop.height*ratio))),Image.Resampling.LANCZOS)
        repeat=1 if i==len(slots)-1 else min(3,400//(crop.width+5))
        for j in range(max(1,repeat)):
            sheet.paste(crop,(12+j*(crop.width+5),18+90*i))
        copies.append((crop.width+5,max(1,repeat)))
    groups=[[[] for _ in range(n)] for _,n in copies]
    for w in ocr(sheet):
        i=int((w["y"]+w["h"]/2)//90)
        if 0<=i<len(slots):
            word=w["s"].replace(" ","")
            for k,ch in enumerate(word):
                x=w["x"]+(k+.5)*w["w"]/len(word)
                j=int((x-12)//copies[i][0])
                if 0<=j<len(groups[i]):
                    groups[i][j].append((x,ch))
    return [[s for copy in group if (s:="".join(ch for _,ch in sorted(copy)))] for group in groups],fragments


@lru_cache(maxsize=256)
def printed_prefix(name):
    refs=[]
    for face in ("C:/Windows/Fonts/msyh.ttc","C:/Windows/Fonts/simhei.ttf"):
        if not Path(face).exists():continue
        for size in (27,30,33,36):
            im=Image.new("L",(size*3,size*2))
            font=ImageFont.truetype(face,size)
            ImageDraw.Draw(im).text((1,1),name[:2],fill=255,font=font,anchor="lt")
            a=np.asarray(im)>80
            ys,xs=np.where(a)
            if len(xs):
                refs.append(a[ys.min():ys.max()+1,xs.min():xs.max()+1])
    return refs


def prefix_matches(fragment,names):
    if fragment is None or fragment.sum()<8:
        return []
    ranked=[]
    for name in names:
        best=0.
        for ref in printed_prefix(name):
            width=min(fragment.shape[1],ref.shape[1],62)
            a,b=fragment[:,:width],ref[:,:width]
            if width<9 or not a.any() or not b.any():continue
            a=a[np.flatnonzero(a.any(axis=1))[0]:np.flatnonzero(a.any(axis=1))[-1]+1]
            b=b[np.flatnonzero(b.any(axis=1))[0]:np.flatnonzero(b.any(axis=1))[-1]+1]
            if max(a.shape[0],b.shape[0])>1.6*min(a.shape[0],b.shape[0])+2:continue
            b=np.asarray(Image.fromarray(b).resize((width,a.shape[0]),Image.Resampling.NEAREST))
            near_a=ndimage.maximum_filter(a,size=3)
            near_b=ndimage.maximum_filter(b,size=3)
            # Cover both sets of strokes; a missing vertical must penalise a candidate.
            score=.5*((a*near_b).sum()/a.sum()+(b*near_a).sum()/b.sum()) if b.any() else 0.
            best=max(best,score)
        ranked.append((round(float(best),3),name))
    return sorted(ranked,reverse=True)


@lru_cache(maxsize=2)
def reference_art(root):
    folder=Path(root)/"核查/原生素材_20261125"
    index=folder/"图片清单.json"
    if not index.is_file():
        return {}
    result={}
    for r in json.loads(index.read_bytes())["rows"]:
        if r["table"] not in ("DT_BuildingCards","DT_EmpowerCards") or r["field"]!="Common.IconTexture" or not r["file"]:
            continue
        source=folder/r["file"]
        if not source.is_file():
            continue
        with Image.open(source) as art:
            rgba=art.convert("RGBA")
            # Cache render scales in card-height units; retain the native texture canvas.
            samples=[]
            for width in (44,48,52,56,60,64):
                ref=np.asarray(rgba.resize((width,width),Image.Resampling.LANCZOS),dtype=np.int16)
                y,x=np.where(ref[:,:,3]>195)
                take=(x%3==0)&(y%3==0)
                x,y=x[take],y[take]
                samples.append((x-width//2,y-width//2,ref[y,x,:3]))
            result[r["label"]]=samples
    return result


def art_matches(image,slot,following,root,names=None):
    h=slot.bottom-slot.top
    unit=h/72
    tile=np.asarray(image.transform((72,72),Image.Transform.AFFINE,
                    (unit,unit*slot.slope,slot.x,-unit*slot.slope*.45,unit,slot.top),
                    Image.Resampling.BILINEAR).convert("RGB"),dtype=np.int16)
    cy,cx=np.indices((72,72))
    px=slot.x+unit*(cx+slot.slope*cy)
    py=slot.top+unit*(cy-slot.slope*.45*cx)
    end=following.left_at(py)-.05*h if following else slot.end
    visible=(px<end)&(cy>8)&(cy<66)&(cx>3)&(cx<66)
    ranked=[]
    for name,scales in reference_art(root).items():
        if names is not None and name not in names:continue
        distance=255.
        for dx,dy,colors in scales:
            for ox in (28,30,32,34,36):
                for oy in (33,35,37,39,41):
                    xs,ys=ox+dx,oy+dy
                    valid=(xs>=0)&(xs<72)&(ys>=0)&(ys<72)
                    valid&=visible[ys.clip(0,71),xs.clip(0,71)]
                    if valid.sum()<25:
                        continue
                    actual=tile[ys[valid],xs[valid]]
                    ref=colors[valid]
                    if ref.std()<16:
                        continue
                    # A photographed display shifts the black/white levels. Keep chroma differences.
                    diff=actual-ref
                    err=np.abs(diff-np.clip(np.mean(diff,axis=0),-30,30))
                    distance=min(distance,float(np.minimum(err,120).mean()))
        ranked.append((round(distance,2),name))
    return sorted(ranked)


@lru_cache(maxsize=2)
def card_styles(root):
    index=Path(root)/"核查/原生素材_20261125/图片清单.json"
    if not index.is_file():return {}
    styles={}
    for r in json.loads(index.read_bytes())["rows"]:
        if r["field"]=="Common.HandBackgroundTexture":
            hue=next((angle for token,angle in (("Blue",205),("Orange",24),("Yellow",53),
                         ("Green",148),("Purple",278)) if token in r["package"]),None)
            styles[r["label"]]=(r["table"]=="DT_BuildingCards",hue)
    return styles


def style_evidence(image,slot):
    h=slot.bottom-slot.top
    tile=image.transform((72,72),Image.Transform.AFFINE,(h/72,h/72*slot.slope,slot.x,
                         -h/72*slot.slope*.45,h/72,slot.top),Image.Resampling.BILINEAR)
    pixels=np.asarray(tile.convert("RGB"),dtype=float)
    rgb=np.median(pixels[4:11,18:25],axis=(0,1))/255
    hue,sat,value=colorsys.rgb_to_hsv(*rgb)
    patch=pixels[4:17,3:15]
    variation=float(np.max(np.percentile(patch,90,axis=(0,1))-np.percentile(patch,10,axis=(0,1))))
    return hue*360 if sat>.32 and value>.4 else None, variation


@dataclass(frozen=True)
class Reading:
    name: str
    candidates: tuple
    evidence: str


def recognize_slot(image,slot,following,observed,fragment,names,root):
    full={n for n in names if n in observed}
    if len(full)==1:
        return Reading(full.pop(),(),"完整牌名 OCR")
    if len(full)>1:
        return Reading("?",tuple(sorted(full)),"同一槽的完整牌名有冲突")
    # A clipped caption can still distinguish a card within the complete catalog.
    # Corroborate its first two characters with the independent category artwork.
    styles=card_styles(root)
    prefixes={w[:2] for w in observed if len(w)>=2}
    peers={n for n in set(names)|styles.keys() if n[:2] in prefixes}
    if len(peers)==1:
        candidate=next(iter(peers))
        if candidate in names and candidate in styles:
            building,expected=styles[candidate]
            hue,variation=style_evidence(image,slot)
            building_style=(building and variation>34 and hue is not None and expected is not None
                            and abs((hue-expected+180)%360-180)<22)
            function_style=(not building and hue is not None and variation<20)
            if building_style or function_style:
                return Reading(candidate,(),"唯一两字前缀与类别图案一致")
    glyphs=prefix_matches(fragment,names)
    if not glyphs:
        return Reading("?",(),"牌名被遮挡")
    glyph=dict((n,s) for s,n in glyphs)
    prefix={n for n in names if any(text.startswith(n[0]) for text in observed)}
    best=glyphs[0][0]
    likely={n for n in names if glyph[n]>=max(.69,best-.07)}|prefix
    if not likely:
        return Reading("?",(),"露出的字形不足")
    art=art_matches(image,slot,following,root,likely)
    hue,variation=style_evidence(image,slot)
    winners={}
    photographed={n for distance,n in art if distance<255}
    for name in likely:
        building,expected=styles.get(name,(None,None))
        color_ok=hue is not None and expected is not None and abs((hue-expected+180)%360-180)<28
        no_grid=building is False and variation<24 and hue is not None
        textual=(glyph[name]>=.76 or name in prefix)
        if art and art[0][1]==name and art[0][0]<=38 and textual:
            gap=(art[1][0]-art[0][0]) if len(art)>1 else float("inf")
            missing_peer=any(glyph[peer]>=glyph[name]-.025 and peer[:1]==name[:1]
                             and not (building is True and variation>50 and styles.get(peer,(None,None))[0] is False)
                             for peer in likely-photographed)
            if gap>=6 and not missing_peer:
                winners[name]="露出插画与牌名字形"
        if glyph[name]==best and best>=.85:
            rival=max((s for s,n in glyphs if n!=name),default=0.)
            if no_grid and name in prefix and best-rival>=.03:
                winners[name]="牌名残字与功能牌左上角"
            if color_ok and best-rival>=.07 and (name in prefix or best-rival>=.10):
                winners[name]="牌名残字与类别底色"
    if len(winners)==1:
        name,reason=next(iter(winners.items()))
        return Reading(name,(),reason)
    ordered=tuple(n for _,n in glyphs if n in likely)
    return Reading("?",ordered,"露出的牌名或插画有歧义")


def rank_by_memory(readings,memory):
    """Seen counts are lower bounds. Even a permanent deck may omit temporary cards."""
    if not memory or not any(r.candidates for r in readings):
        return readings
    seen,config,_=memory()
    counts=Counter(config.get("cards",())) if config.get("complete") else Counter(seen)
    if not counts:return readings
    available=counts-Counter(r.name for r in readings if r.name!="?")
    return [Reading(r.name,tuple(sorted(r.candidates,key=lambda n:-available[n])),
                    r.evidence+"；按本局剩余记忆排序") if r.candidates else r for r in readings]
