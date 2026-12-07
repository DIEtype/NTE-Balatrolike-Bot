"""Read visible hand slots/regions in a client-area image using the existing desktop detector."""
from runtime_paths import VISUAL_HELPER
from math import ceil, floor
import sys


def read_hand_frame(image, *, checkpoint, captured_at, evidence, hwnd, foreground, include_label_regions=False):
    helper = str(VISUAL_HELPER)
    if helper not in sys.path:
        sys.path.insert(0, helper)
    from auto_board import hand_hud
    from vision import card_boxes, catalog_hand_names, read_hand_view
    from PIL import Image

    norm = image.convert("RGB").resize((1920,1080), Image.Resampling.LANCZOS)
    hud = hand_hud(norm)
    frame = dict(checkpoint, at=captured_at, evidence=evidence, hwnd=hwnd, foreground=foreground,
                 viewport=list(image.size), hand_view=None, hand_slots=None, widgets={"hand":[]})
    if not hud or checkpoint.get("phase") != "Playing":
        return frame
    mode, cards = read_hand_view(norm,hud[0],catalog_hand_names())
    frame.update(hand_view=mode, hand_slots=[c.name for c in cards])
    if include_label_regions and mode=="对局候选":
        from vision import ROOT, _on_card_footer, card_styles
        labels=[]
        for i,card in enumerate(cards):
            if not card.label_point or card.name not in catalog_hand_names():continue
            x,y=card.label_point
            if any(abs(other.click_point[0]-x)<24 for j,other in enumerate(cards) if j!=i):continue
            if not _on_card_footer(norm,(x,y),hud[0],gray_art=card_styles(ROOT).get(card.name)==(True,None)):continue
            rect=[ceil((x-5)*image.width/1920),ceil((y-4)*image.height/1080),
                  floor((x+5)*image.width/1920),floor((y+4)*image.height/1080)]
            if rect[0]<rect[2] and rect[1]<rect[3]:
                labels.append(dict(position=i+1,name=card.name,visible_rect=rect))
        frame["widgets"]["hand_labels"]=labels
    boxes = sorted(card_boxes(norm,hud[0]))
    if mode != "对局候选" or len(boxes) != len(cards):
        return frame
    # Exclude adjacent overlapping faces and the outside quarter of the measured face.
    # A missing outline or a centre outside its own outline contributes no region.
    for i,(card,(x,y,r,b)) in enumerate(zip(cards,boxes,strict=True)):
        dx,dy = (r-x)//4,(b-y)//4
        left = max(x+dx, boxes[i-1][2] if i else x)
        right = min(r-dx, boxes[i+1][0] if i+1 < len(boxes) else r)
        px,py = card.center
        if not (left <= px < right and y+dy <= py < b-dy):
            continue
        rect = [ceil(left*image.width/1920),ceil((y+dy)*image.height/1080),
                floor(right*image.width/1920),floor((b-dy)*image.height/1080)]
        frame["widgets"]["hand"].append(dict(position=i+1,name=card.name,visible_rect=rect))
    return frame


def read_position_frame(image, *, checkpoint, captured_at, evidence, hwnd, foreground):
    """Read all four surfaces against the same client pixels and capture metadata."""
    from .surface_frame import read_surface_frame

    capture = dict(checkpoint=checkpoint, captured_at=captured_at, evidence=evidence,
                   hwnd=hwnd, foreground=foreground)
    frame = read_surface_frame(image, **capture)
    if frame["page"] == "Playing" and not frame.get("transition"):
        hand = read_hand_frame(image, **capture)
        popup = (frame["surface_diagnostics"].get("popup") or {}).get("rect")
        widgets = []
        for widget in hand["widgets"]["hand"]:
            x,y,r,b = widget["visible_rect"]
            if not popup or r <= popup[0] or popup[2] <= x or b <= popup[1] or popup[3] <= y:
                widgets.append(widget)
        frame.update(hand_view=hand["hand_view"], hand_slots=hand["hand_slots"])
        frame["widgets"]["hand"] = widgets
    return frame
