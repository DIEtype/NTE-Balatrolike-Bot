"""Locate the two printed card titles on an already verified standard pack page."""
import math
import re
import subprocess
import unicodedata


def _text(value):
    return "".join(unicodedata.normalize("NFKC", value).split()) if isinstance(value, str) else ""


def _title_runs(words, width, height):
    """Windows OCR can split a Chinese title into one box per character."""
    runs = []
    for word in words:
        if not isinstance(word, dict) or not (label := _text(word.get("s"))):
            continue
        coords = [word.get(k) for k in ("x", "y", "w", "h")]
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in coords):
            continue
        x, y, w, h = coords
        if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > width + 1 or y + h > height + 1:
            continue
        if runs:
            prev, left, top, right, bottom = runs[-1]
            old_h = bottom - top
            size = min(old_h, h)
            if (max(old_h, h) <= 1.65 * size
                    and abs(y + h / 2 - (bottom + top) / 2) <= 0.46 * size
                    and -0.3 * size <= x - right <= 0.85 * size):
                runs[-1] = (prev + label, left, min(top, y), max(right, x + w), max(bottom, y + h))
                continue
        runs.append((label, x, y, x + w, y + h))
    return runs


def _screen_words(image):
    from visual_actions import readers
    _, shop, _ = readers()
    return shop.ocr(image)


def pack_points(image, candidates):
    """Return {instance ID: client pixel (x, y)} only for two distinct, uniquely printed titles."""
    from PIL import Image

    if image is None or not isinstance(candidates, (list, tuple)) or len(candidates) != 2:
        return None
    titles = {}
    for card in candidates:
        if not isinstance(card, dict):
            return None
        uid, title = card.get("id"), _text(card.get("name"))
        if (not isinstance(uid, str) or not re.fullmatch(r"[0-9A-Fa-f]{32}", uid)
                or int(uid, 16) == 0 or len(title) < 2 or not re.search(r"[\u3400-\u9fff]", title)
                or title in titles or uid.lower() in (x.lower() for x in titles.values())):
            return None
        titles[title] = uid
    width, height = image.size
    if width < 640 or height < 360 or not 1.65 <= width / height <= 1.90:
        return None
    resized = image.convert("RGB").resize((1920, round(height * 1920 / width)), Image.Resampling.LANCZOS)
    try:
        words = _screen_words(resized)
    except (OSError, ImportError, RuntimeError, ValueError, subprocess.SubprocessError):
        return None
    if not isinstance(words, list):
        return None
    runs = _title_runs(words, *resized.size)
    centers = {}
    for title, uid in titles.items():
        hits = [row for row in runs if title in row[0]]
        if len(hits) != 1 or hits[0][0] != title:
            return None
        _, left, top, right, bottom = hits[0]
        centers[uid] = ((left + right) / (2 * resized.width), (top + bottom) / (2 * resized.height))
    (x1, y1), (x2, y2) = centers.values()
    if (not all(0.05 <= x <= 0.95 and 0.13 <= y <= 0.90 for x, y in centers.values())
            or abs(x1 - x2) < 0.10 or abs(y1 - y2) > 0.055):
        return None
    return {uid: (round(x * width), round(y * height)) for uid, (x, y) in centers.items()}


def _one_selected_icon(image):
    from PIL import Image
    from visual_actions import readers

    _, shop, _ = readers()
    normal = image.convert("RGB").resize((1920, 1080), Image.Resampling.LANCZOS)
    if shop.pack_count(normal) != (1, 1):
        return None
    icons = shop.pack_points(normal)
    if len(icons) != 2:
        return None
    selected = shop.pack_selected(normal, icons)
    if len(selected) != 1:
        return None
    return icons, next(iter(selected))


def selected_pack_id(image, candidates):
    """Read the single selected icon and match it to the separately recognized card titles."""
    if image is None:
        return None
    try:
        selection = _one_selected_icon(image)
    except (OSError, ImportError, RuntimeError, ValueError, subprocess.SubprocessError):
        return None
    if selection is None:
        return None
    titles = pack_points(image, candidates)
    if titles is None:
        return None
    icons, index = selection
    by_icon = {}
    for uid, (x, y) in titles.items():
        nx, ny = 1920 * x / image.width, 1080 * y / image.height
        nearby = [i for i, (cx, cy) in enumerate(icons)
                  if abs(cx - nx) <= 70 and abs(cy - ny) <= 152]
        if len(nearby) != 1 or nearby[0] in by_icon:
            return None
        by_icon[nearby[0]] = uid
    return by_icon.get(index)
