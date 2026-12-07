"""Locate newly opened game menu buttons using enabled and grey reference crops."""
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.signal import fftconvolve


def menu_folder(profile, size):
    return Path(profile)/f"menu-{size[0]}x{size[1]}"


def read_pair(folder, action):
    refs=[]
    for state in ("可用","灰色"):
        path=folder/f"{action}-{state}.png"
        if not path.is_file():
            return None
        with Image.open(path) as im:
            refs.append(im.convert("RGB"))
    return tuple(refs)


def candidates(image, ref):
    """Locate by mean squared luminance error, then verify full-resolution RGB."""
    sw,sh=image.size
    rw,rh=ref.size
    if not (10<=rw<=sw and 8<=rh<=sh):
        return []
    def half_gray(im):
        size=tuple(max(1,(v+1)//2) for v in im.size)
        return np.asarray(im.convert("L").resize(size,Image.Resampling.BILINEAR),dtype=np.float32)
    screen,stamp=half_gray(image),half_gray(ref)
    h,w=stamp.shape
    # A flat patch cannot identify which menu command it represents.
    if stamp.std()<8:
        return []
    integral=np.pad((screen**2).cumsum(0,dtype=np.float64).cumsum(1),((1,0),(1,0)))
    sums=integral[h:,w:]-integral[:-h,w:]-integral[h:,:-w]+integral[:-h,:-w]
    error=(sums + (stamp**2).sum() - 2*fftconvolve(screen,stamp[::-1,::-1],mode="valid"))/(h*w)
    rgb=np.asarray(image.convert("RGB"),dtype=np.int16)
    target=np.asarray(ref,dtype=np.int16)
    hits=[]
    for _ in range(6):
        y,x=np.unravel_index(error.argmin(),error.shape)
        # Odd-pixel alignments can differ sharply after downsampling. The
        # full-resolution RGB check below decides whether to accept a hit.
        if error[y,x]>max(32,stamp.std()*.85)**2:
            break
        error[max(0,y-h//2):y+h//2+1,max(0,x-w//2):x+w//2+1]=np.inf
        best=(float("inf"),0,0)
        for top in range(max(0,2*y-2),min(sh-rh,2*y+2)+1):
            for left in range(max(0,2*x-2),min(sw-rw,2*x+2)+1):
                diff=np.abs(rgb[top:top+rh,left:left+rw]-target).mean()
                best=min(best,(diff,left,top))
        if best[0]<=14:
            diff,left,top=best
            hits.append((diff,(left,top,left+rw,top+rh)))
    return hits


def enabled_button(before, current, pair, action):
    # A matching caption on the HUD must not be treated as an open menu.
    hits=[]
    for state,ref in zip(("可用","灰色"),pair):
        for error,box in candidates(current,ref):
            old=np.asarray(before.crop(box).convert("RGB"),dtype=np.int16)
            now=np.asarray(current.crop(box).convert("RGB"),dtype=np.int16)
            if np.abs(old-now).mean()>=10:
                hits.append((error,state,box))
    hits.sort()
    if not hits:
        raise ValueError(f"未识别到新菜单中的「{action}」")
    best,state,box=hits[0]
    if state=="灰色":
        raise ValueError(f"「{action}」为灰色")
    x,y,r,b=box
    center=((x+r)//2,(y+b)//2)
    for err,other,box2 in hits[1:]:
        a,t,c,d=box2
        same=abs((a+c)//2-center[0])<=4 and abs((t+d)//2-center[1])<=4
        if not same or (other!=state and err-best<5):
            raise ValueError(f"「{action}」位置或可用状态不明确")
    return center

