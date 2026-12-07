"""Identify a chapter or pause overlay before interpreting a visible game board."""
import unicodedata
from collections import defaultdict

import numpy as np
from PIL import Image
from scipy import ndimage

from vision import ocr


def _panel(mask, min_w, min_h):
    labels,_=ndimage.label(ndimage.binary_closing(mask,iterations=1))
    for box in ndimage.find_objects(labels):
        if box is None:
            continue
        ys,xs=box
        if xs.stop-xs.start>=min_w and ys.stop-ys.start>=min_h and mask[box].mean()>.48:
            return True
    return False


def _film_edge(small):
    gray=np.asarray(small.convert("L"),dtype=int)
    highlights=gray-ndimage.grey_opening(gray,size=(1,11))>21
    labels,_=ndimage.label(highlights)
    holes=[]
    for i,box in enumerate(ndimage.find_objects(labels),1):
        if box is None:continue
        ys,xs=box
        w,h=xs.stop-xs.start,ys.stop-ys.start
        if xs.start>155 and 2<=w<=9 and 2<=h<=9 and .55<=w/h<=1.6 and (labels[box]==i).mean()>.62:
            holes.append(((xs.start+xs.stop)/2,(ys.start+ys.stop)/2))
    for x in range(156,314,2):
        column=sorted(y for cx,y in holes if abs(cx-x)<2.5)
        if len(column)<9 or column[-1]-column[0]<54:continue
        gaps=np.diff(column)
        pitch=np.median(gaps)
        if 5<=pitch<=13 and (np.abs(gaps-pitch)<pitch*.24).sum()>=7:
            return True
    return False


def page_kind(image):
    small=image.convert("RGB").resize((320,180),Image.Resampling.BILINEAR)
    r,g,b=np.asarray(small,dtype=np.int16).transpose(2,0,1)
    header=(g-r>48)&(b-r>35)&(g>108)
    red=(r-g>48)&(r-b>42)&(r>124)
    beige=(r>145)&(g>128)&(r-b>15)&(r-g>=0)&(g-b>=0)
    chapter=_panel(header[:85],24,6) and _panel(red[52:,128:],19,6)
    pause=_panel(beige[:,168:],24,38)
    if pause and _film_edge(small):
        return "暂停菜单"
    if not chapter and not pause:
        return None
    lines=defaultdict(list)
    words=ocr(image)
    # Windows OCR can split a label into individual ideographs and emit words in
    # column-major order. Adjacent characters in one local line belong together.
    for word in words:
        y=word["y"]+word["h"]/2
        line=next((k for k in lines if abs(y-k)<max(4,word["h"]*.48)),y)
        lines[line].append(word)
    labels=[]
    for row in lines.values():
        chunk=""
        end=None
        for word in sorted(row,key=lambda w:w["x"]):
            if end is not None and word["x"]-end>max(12,word["h"]*1.5):
                labels.append(chunk)
                chunk=""
            chunk+=unicodedata.normalize("NFKC",word["s"]).replace(" ","").lower()
            end=word["x"]+word["w"]
        labels.append(chunk)
    if pause and any(any(s in word for s in ("暂停游戏","继续游戏","保存并退出","pause_play_speed","crt效果")) for word in labels):
        return "暂停菜单"
    markers=("跳过奖励","所需分数","boss","通关奖励","底关")
    if chapter and sum(any(s in word for word in labels) for s in markers)>=2:
        return "章节预览"
    return None


def require_board(image):
    stage=page_kind(image)
    if stage:
        raise ValueError(f"当前为{stage}，等待进入空盘出牌页面。")
