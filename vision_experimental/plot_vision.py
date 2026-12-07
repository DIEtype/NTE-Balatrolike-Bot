"""Recognize previously labelled empty tile faces in their own camera view."""
from functools import lru_cache
import json
from pathlib import Path

import numpy as np

from terrain import KINDS
from vision import grid_centers


@lru_cache(maxsize=1)
def _marked_faces():
    path=Path(__file__).with_name("game-plot-samples.json")
    return json.loads(path.read_text(encoding="utf8"))["samples"]


def game_samples(anchors,custom=None):
    """Orient the in-game coin and spire samples to the registered grid axes."""
    result={k:list(v) for k,v in (custom or {}).items()}
    basis=[]
    for point in anchors[1:3]:
        dx,dy=np.subtract(point,anchors[0])
        if not dx or not dy:return result
        index=0 if dx*dy>0 else 1
        basis.append((index,1 if dy>0 else -1))
    if basis[0][0]==basis[1][0]:return result
    permutation=[]
    for y in range(-2,3):
        for x in range(-2,3):
            canonical=[0,0]
            for offset,(axis,sign) in zip((x,y),basis):canonical[axis]=offset*sign
            permutation.append((canonical[1]+2)*5+canonical[0]+2)
    for kind,group in _marked_faces().items():
        result.setdefault(kind,[]).extend([[face[i] for i in permutation] for face in group])
    return result


def face_colors(library):
    colors=[]
    for group in library.values():
        for face in group:
            values=np.asarray(face)
            # Include the tile surface as well as the bright/dark parts of the printed mark.
            for section in np.array_split(values[np.argsort(values.mean(axis=1))],3):
                color=np.median(section,axis=0)
                if all(np.abs(color-c).mean()>8 for c in colors):colors.append(color)
    return colors


def tile_samples(image,anchors,w,h,cells):
    rgb=np.asarray(image.convert("RGB"),dtype=float)
    offsets=[(x,y) for y in (-.28,-.14,0,.14,.28) for x in (-.28,-.14,0,.14,.28)]
    keys={cell:[(cell[0]+dx,cell[1]+dy) for dx,dy in offsets] for cell in cells}
    projected=grid_centers(anchors,w,h,{c for points in keys.values() for c in points})
    result={}
    for cell,points in keys.items():
        xs,ys=np.asarray([projected[p] for p in points]).T
        if xs.min()<1 or ys.min()<1 or xs.max()>=image.width-1 or ys.max()>=image.height-1:
            continue
        values=np.median([rgb[ys+a,xs+b] for a,b in ((0,0),(0,1),(1,0),(-1,0),(0,-1))],axis=0)
        result[cell]=values.astype(int).tolist()
    return result


def extend_samples(library,image,anchors,w,h,labels):
    result={k:list(v) for k,v in library.items()}
    tiles=tile_samples(image,anchors,w,h,labels)
    for cell,kind in labels.items():
        if kind not in KINDS or cell not in tiles:continue
        group=result.setdefault(kind,[])
        if all(distance(sample,tiles[cell])>4 for sample in group):
            group.append(tiles[cell])
        result[kind]=group[-32:]
    return result


def distance(a,b):
    a,b=np.asarray(a,dtype=float),np.asarray(b,dtype=float)
    tint=0
    if min(np.ptp(v.mean(axis=1)) for v in (a,b))>45:
        # Lit symbols keep their local contrast when a part of the board is in shadow.
        offset=np.clip(np.median(a-b,axis=0),-14,14)
        a=a-offset
        tint=.2*np.abs(offset).mean()
    delta=np.abs(a-b).mean(axis=1)
    # A thin coloured motif can shift a few pixels while the tile stays the same.
    saturation=[np.percentile(np.ptp(v,axis=1),(50,75,90,95)) for v in (a,b)]
    chroma_difference=np.abs(saturation[0]-saturation[1]).mean()
    return float(.35*np.median(delta)+.35*np.mean(delta)+.3*chroma_difference+tint)


def recognize(image,anchors,w,h,cells,library):
    samples=tile_samples(image,anchors,w,h,cells)
    result={}
    for cell in cells:
        ranks=sorted((min(distance(sample,samples[cell]) for sample in group),kind)
                     for kind,group in library.items() if group and cell in samples)
        result[cell]=(ranks[0][1] if ranks and ranks[0][0]<=20 and
                      (len(ranks)==1 or ranks[1][0]-ranks[0][0]>=7) else None)
    return result
