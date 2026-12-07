"""Bind two strategy-pack instances to visible icons by reading their hover titles."""
from functools import lru_cache
from pathlib import Path
from runtime_paths import VISION_ASSETS
import json
import re
import numpy as np
from threading import Event, Thread
from time import monotonic
from PIL import Image

from result_screen import visible_client
from visual_actions import readers


def _mark_offset(im, box, template):
    """Find one reference label in its own small neighbourhood at screenshot scale."""
    left, top, right, bottom = box
    rows, cols = template.shape
    dx, dy = (right - left) / cols, (bottom - top) / rows
    pad_x, pad_y = round(56 / dx), round(44 / dy)
    region = im.transform((cols + 2 * pad_x, rows + 2 * pad_y), Image.Transform.EXTENT,
                          (left - pad_x*dx, top - pad_y*dy, right + pad_x*dx, bottom + pad_y*dy),
                          Image.Resampling.BILINEAR).convert("L")
    patches = np.lib.stride_tricks.sliding_window_view(np.asarray(region, dtype=np.float32), (rows, cols))
    gray = patches - patches.mean(axis=(-2, -1), keepdims=True)
    gray /= np.maximum(10, patches.std(axis=(-2, -1), keepdims=True))
    distances = np.abs(gray.clip(-3, 3) - template).mean(axis=(-2, -1))
    y, x = np.unravel_index(distances.argmin(), distances.shape)
    return (x - pad_x) * dx, (y - pad_y) * dy


@lru_cache(maxsize=1)
def _active_count_mark(shop):
    with Image.open(VISION_ASSETS / "pack_count_selected.png") as label:
        return shop.signature(label, (0, 0, *label.size))


def _layout(image, selected, shop):
    if image is None or min(image.size) < 360 or not 1.69 <= image.width / image.height <= 1.86:
        raise ValueError("未取得前台游戏画面")
    im = image.convert("RGB")
    if im.size != (1920, 1080):
        im = im.resize((1920, 1080), Image.Resampling.LANCZOS)
    # Use the shop reader's captured 0/1 and 1/1 marks. This fast path does
    # not run Windows OCR while the policy is polling the page.
    marks = shop.assets()["marks"]
    zero = np.asarray(marks["pick0"])
    ones = (np.asarray(marks["pick1"]), _active_count_mark(shop))
    expected, contrary = (ones, (zero,)) if selected else ((zero,), ones)
    def labelled(frame):
        count = shop.signature(frame, shop.PACK_COUNT)
        return (shop.matches(frame, shop.PACK_PROMPT, "pack_prompt", .53)
                and min(np.abs(count-mark).mean() for mark in expected) < .34
                and all(np.abs(count-mark).mean() >= .34 for mark in contrary))
    transform = (1., 0., 0.)
    if not labelled(im):
        dx1, dy1 = _mark_offset(im, shop.PACK_PROMPT, np.asarray(marks["pack_prompt"]))
        cx1, cy1 = ((a+b)/2 for a,b in zip(shop.PACK_PROMPT[:2], shop.PACK_PROMPT[2:]))
        cx2, cy2 = ((a+b)/2 for a,b in zip(shop.PACK_COUNT[:2], shop.PACK_COUNT[2:]))
        for mark in expected:
            dx2, dy2 = _mark_offset(im, shop.PACK_COUNT, mark)
            scale = 1 + (dx2-dx1)/(cx2-cx1)
            if not .94 <= scale <= 1.06 or abs(dy1-dy2-(scale-1)*(cy1-cy2)) > 8:
                continue
            tx = dx1 + (1-scale)*cx1
            ty = (dy1+dy2)/2 + (1-scale)*(cy1+cy2)/2
            aligned = im.transform(im.size, Image.Transform.AFFINE, (scale,0,tx,0,scale,ty), Image.Resampling.BILINEAR)
            if labelled(aligned):
                im, transform = aligned, (scale, tx, ty)
                break
    if not labelled(im):
        raise ValueError("卡包选择数量未核实")
    points = shop.pack_points(im)
    if len(points) != 2:
        raise ValueError("需要双候选策略包")
    rings = shop.pack_selected(im, points)
    if len(rings) != int(selected):
        raise ValueError("选中环与卡包选择数量不一致")
    return im, points, rings, transform


def hover_pack_ready(image, *, selected=False):
    try:
        _layout(image, selected, readers()[1])
        return True
    except (ValueError, ImportError, OSError, RuntimeError):
        return False


@lru_cache(maxsize=1)
def _names(reference):
    rows = json.loads(reference.read_bytes())["cards"]["策略"]
    return {key.casefold(): row["name"] for key, row in rows.items()}


def _identities(candidates, shop):
    if not isinstance(candidates, (tuple, list)) or len(candidates) != 2:
        raise ValueError("需要两个包内候选")
    names = _names(shop.ROOT / "shop-reference.json")
    titles = {}
    for card in candidates:
        uid = card.get("id")
        reference = names.get(str(card.get("card")).casefold())
        title = card.get("name") or reference
        if (not isinstance(uid, str) or not re.fullmatch("[0-9a-fA-F]{32}", uid) or not int(uid, 16)
                or not isinstance(title, str) or not re.search(r"[\u3400-\u9fff]", title)
                or (reference and title != reference) or title in titles
                or uid.lower() in {v.lower() for v in titles.values()}):
            raise ValueError("两个候选需要各自唯一的中文牌名和实例ID")
        titles[title] = uid
    return titles


def _wait(stop, deadline, seconds=0):
    if stop.wait(min(seconds, max(0, deadline - monotonic()))):
        raise ValueError("已停止选包悬停")
    if monotonic() >= deadline:
        raise TimeoutError("核对选包悬停标题超时")


def _box(im, point, shop):
    def above(box):
        x,y,r,b = box
        return (abs((x+r)/2-point[0]) < min(90, .21*(r-x)) and x < point[0] < r
                and 0 <= point[1]-b <= 220)
    full = shop.popup_box(im)
    if full and above(full):
        return full
    # The Anomaly bar can cover the upper border. Require a continuous bottom
    # and long vertical borders on *both* sides of the same component.
    a = np.asarray(im.resize((960,540), Image.Resampling.BILINEAR), dtype=np.int16)
    mask = (a.min(2) > 194) & (np.ptp(a, axis=2) < 32)
    found = []
    for box in shop.component_boxes(mask, 2):
        x,y,r,b = box
        if not (295 <= r-x <= 1150 and 92 <= b-y <= 480 and y > 45 and above(box)):
            continue
        border = mask[y//2:b//2, x//2:r//2]
        h,w = border.shape
        if (border[-8:].sum(1).max() > .70*w and border[:, :8].sum(0).max() > .66*h
                and border[:, -8:].sum(0).max() > .66*h):
            found.append(box)
    return found[0] if len(found) == 1 else None


def _read_tooltip(shop, im, box):
    """Match a printed header against the entire catalogue, independently of the pending pack."""
    x,y,r,b = box
    panel = im.crop((x+12,y+6,r-9,b-7))
    try:
        rows = shop.lines(shop.ocr(panel))
    except (OSError, RuntimeError, ValueError):
        rows = []
    def name(text):
        title = re.split(r"普通|稀有|史诗|传说", text, maxsplit=1)[0].strip("：:·[]【】《》()|「」")
        return title if shop.catalog().get(title) == "策略" else None
    title = name(rows[0]) if rows else None
    if not title:
        header = panel.crop((0,0,int(.65*panel.width), min(65, panel.height)))
        title = name("".join(shop.lines(shop.ocr(header.resize((2*header.width, 2*header.height))))))
    if not title:
        raise ValueError("未唯一识别画面中的策略牌标题")
    # Full, specific printed effect text can identify a badge even when its
    # small glyphs are illegible. No detected badge is recorded as unknown.
    effects = []
    aliases = {"提供+50基础积分":"闪箔", "提供+1倍率":"全息", "总倍率×1.5":"多彩",
               "额外触发一次效果":"银河", "不占用策略":"免占位"}
    try:
        badges = sum(1 for _ in shop.tag_patches(im, box))
    except Exception:
        # Badge evidence is optional once the printed card title is known.
        return {"title": title, "visible_effects": None}
    for row in (rows[1:][-badges:] if badges else []):
        for tag in shop.TAGS:
            if row.startswith(tag):
                effects.append("多彩" if tag == "炫彩" else tag)
        for phrase, tag in aliases.items():
            if phrase in row:
                effects.append(tag)
    return {"title": title, "visible_effects": list(dict.fromkeys(effects)) or None}


def _title(shop, im, box, stop, deadline):
    # Only a captured image is processed here. OCR can finish after a
    # cancellation without moving the cursor or submitting any input.
    done, result = Event(), []
    def read():
        try:
            result.append(_read_tooltip(shop, im, box))
        except Exception as error:
            result.append(error)
        finally:
            done.set()
    Thread(target=read, daemon=True).start()
    while not done.is_set():
        _wait(stop, deadline, .08)
    _wait(stop, deadline)
    if isinstance(result[0], Exception):
        raise ValueError(f"未读清策略牌的悬停标题：{result[0]}") from result[0]
    return result[0]


def _check_positions(points, binding):
    for point, original in zip(points, binding["icons"], strict=True):
        if max(abs(x - y) for x, y in zip(point, original)) > 5:
            raise ValueError("卡包图标位置已变化")


def hover_pack_points(pid, stop, candidates, target_uid, *, selected=False):
    shop = readers()[1]
    titles = _identities(candidates, shop)
    if target_uid not in titles.values():
        raise ValueError("当前卡包没有指定的候选实例")
    deadline = monotonic() + 30
    _wait(stop, deadline)
    first = visible_client(pid)
    _, _, initial_rings, placement = _layout(first, selected, shop)
    size = first.size

    def client_point(point):
        scale, tx, ty = placement
        return shop.client((scale*point[0]+tx, scale*point[1]+ty), size)

    def move(point):
        _wait(stop, deadline)
        if visible_client(pid, client_point(point), size) is None:
            raise ValueError("游戏窗口位置或焦点已变化")

    def frame():
        _wait(stop, deadline)
        raw = visible_client(pid)
        if raw is None or raw.size != size:
            raise ValueError("选包期间游戏窗口已变化")
        im, points, rings, current = _layout(raw, selected, shop)
        if rings != initial_rings:
            raise ValueError("悬停核对期间选中标记已变化")
        if any(abs((current[0]-placement[0])*x+current[1]-placement[1]) > 6 for x in (320,1600)) or abs(
                (current[0]-placement[0])*496+current[2]-placement[2]) > 6:
            raise ValueError("选包期间可见画面的缩放或位置已变化")
        return im, points

    def park():
        move((1500, 720))
        for delay in (.26, .20, .25, .35):
            _wait(stop, deadline, delay)
            im, points = frame()
            if all(_box(im, p, shop) is None for p in points):
                return im, points
        raise ValueError("移开鼠标后原悬浮框仍可见")

    _, icons = park()
    binding = dict(size=size, icons=icons, points={}, slots={}, tooltip_observations={})

    def show_title(i):
        point = icons[i]
        move(point)
        for delay in (.36, .20, .27, .35):
            _wait(stop, deadline, delay)
            im, current = frame()
            _check_positions(current, binding)
            box = _box(im, current[i], shop)
            if box:
                return im, box
        raise ValueError(f"第{i+1}个图标上方未发现与它对应的悬浮框")

    for i, point in enumerate(icons):
        if selected and i not in initial_rings:
            continue
        im, box = show_title(i)
        try:
            observation = _title(shop, im, box, stop, deadline)
        except (ValueError, TimeoutError) as error:
            raise type(error)(f"第{i+1}个图标读取悬浮框时未完成：{error}") from error
        title = observation["title"]
        uid = titles.get(title)
        if uid is None or uid in binding["points"]:
            raise ValueError(f"悬浮标题「{title}」与本包两个候选无法唯一配对")
        binding["points"][uid] = client_point(point)
        binding["slots"][uid] = i
        binding["tooltip_observations"][uid] = observation
        if selected and uid != target_uid:
            raise ValueError(f"当前选中的是「{title}」，与策略目标不同，保留当前选择")
        if i == 0 and not selected:
            _, current = park()
            _check_positions(current, binding)
    # Leave the target's tooltip visible. The actual click must re-read its
    # printed title from a fresh frame; hovering and foil can change all RGB samples.
    if not selected and binding["slots"][target_uid] == 0:
        park()
        show_title(0)
    return binding


def hover_pack_target(image, binding, uid, *, selected=False, stop=None):
    """Read the bound title before clicking; verify its sole selection ring afterwards."""
    if image is None or image.size != binding["size"] or uid not in binding["slots"]:
        return None
    try:
        shop = readers()[1]
        im, points, rings, placement = _layout(image, selected, shop)
        _check_positions(points, binding)
        slot = binding["slots"][uid]
        if selected:
            if rings != {slot}:
                return None
        else:
            box = _box(im, points[slot], shop)
            if box is None:
                raise ValueError("点击前目标位置没有对应牌名的悬浮框")
            title = _title(shop, im, box, stop if stop is not None else Event(), monotonic() + 15)["title"]
            expected = binding["tooltip_observations"][uid]["title"]
            if title != expected:
                raise ValueError(f"点击前目标标题已变为「{title}」，原目标为「{expected}」")
        scale, tx, ty = placement
        x, y = points[binding["slots"][uid]]
        current = shop.client((scale*x+tx, scale*y+ty), image.size)
        saved = binding["points"][uid]
        if max(abs(a-b) for a,b in zip(saved, current)) > max(4, image.width/240):
            return None
        return saved
    except (ValueError, ImportError, OSError, RuntimeError):
        if selected:
            return None
        raise
