"""Read the visible score HUD and preserve the raw and adjusted score estimates."""
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite
import re


HUD = ((.405, .036, .491, .101), (.509, .036, .595, .101))
# The human replay first wrapped slightly above half INT32_MAX. Keep
# headroom for HUD rounding and late settlement modifiers.
INT32_MAX = 2**31 - 1
SAFE_SINGLE_SCORE = 1_000_000_000
# Segment order: top, upper-left, upper-right, middle, lower-left, lower-right, bottom.
SEGMENTS = dict(zip("02345689", ("1110111", "1011101", "1011011", "0111010", "1101011",
                                 "1101111", "1111111", "1111011")))


def _hud_fields(image):
    import numpy as np
    from PIL import Image

    if image is None or image.width < 640 or not 1.69 <= image.width / image.height <= 1.86:
        return None
    fields = []
    for index, relative in enumerate(HUD):
        box = tuple(round(v * d) for v, d in zip(relative, (image.width, image.height) * 2))
        r, g, b = np.asarray(image.crop(box).convert("RGB"), dtype=np.int16).transpose(2, 0, 1)
        mask = ((b > 108) & (b - r > 83) & (g - r > 17) if index == 0
                else (r > 118) & (r - g > 50) & (r - b > 20))
        field = Image.fromarray(np.uint8(mask) * 255)
        bounds = field.getbbox()
        if not bounds:
            return None
        left, top, right, bottom = bounds
        if left < 1 or right >= field.width or bottom - top < max(8, image.height * .017):
            return None
        fields.append(field.crop(bounds))
    return fields


def _pixel_token(field):
    import numpy as np

    pixels = np.asarray(field) > 0
    edges = np.flatnonzero(np.diff(np.r_[False, pixels.any(axis=0), False])).reshape(-1, 2)
    chars = []
    for left, right in edges:
        glyph = pixels[:, left:right]
        ymax = np.flatnonzero(glyph.any(axis=1))
        top, bottom = ymax[0], ymax[-1] + 1
        width, height = right - left, bottom - top
        if height <= .36 * field.height and top >= .64 * field.height and width >= 2:
            chars.append(".")
            continue
        if top > .15 * field.height or bottom < .85 * field.height:
            return None
        glyph = glyph[top:bottom]
        if .16 <= width / height <= .37:
            # The font prints 1 as a full-height thin stem with a short top flag.
            if glyph[int(.3 * height):, -max(1, round(width / 3)):].mean() >= .70:
                chars.append("1")
                continue
            return None
        if not .42 <= width / height <= .94:
            return None
        middle = glyph[round(.29 * height):round(.84 * height)]
        if (glyph[:round(.22 * height)].mean(axis=1).max() >= .75
                and middle.mean(axis=1).max() <= .62):
            upper_ink = np.nonzero(glyph[round(.27 * height):round(.43 * height)])[1]
            lower_ink = np.nonzero(glyph[round(.71 * height):round(.88 * height)])[1]
            if (upper_ink.size and lower_ink.size and upper_ink.mean() >= .60 * width
                    and lower_ink.mean() <= .43 * width and upper_ink.mean() - lower_ink.mean() >= .25 * width):
                chars.append("7")
                continue
        # Sample ink in the centres of the seven strokes. The small cut-out
        # corners and anti-aliasing do not enter the samples.
        stroke_centres = ((.5, .10), (.14, .37), (.86, .37), (.5, .52),
                          (.14, .72), (.86, .72), (.5, .90))
        evidence = []
        for x, y in stroke_centres:
            x0, x1 = round((x - .075) * width), max(1, round((x + .075) * width))
            y0, y1 = round((y - .055) * height), max(1, round((y + .055) * height))
            evidence.append(glyph[y0:max(y0 + 1, y1), x0:max(x0 + 1, x1)].mean())
        # Printed corners and the crossbar of 4 can shift across raster sizes.
        for stroke, start, end in ((0, .04, .24), (3, .45, .64), (6, .81, .99)):
            band = glyph[round(start * height):round(end * height), round(.35 * width):round(.65 * width)]
            if band.size:
                evidence[stroke] = band.mean(axis=1).max()
        if any(.28 < strength < .70 for strength in evidence):
            return None
        strokes = "".join("1" if strength >= .70 else "0" for strength in evidence)
        match = next((symbol for symbol, shape in SEGMENTS.items() if shape == strokes), None)
        if match is None:
            return None
        chars.append(match)
    return "".join(chars)


def read_visible_preview(image):
    fields = _hud_fields(image)
    if fields is None:
        return {"status": "hud_not_visible"}
    chips, mult = tokens = [_pixel_token(field) for field in fields]
    evidence = {"tokens": tokens, "method": "pixel_glyph_ocr", "client_size": list(image.size)}
    if (not chips or not mult or not re.fullmatch(r"[0-9]{1,12}", chips)
            or not re.fullmatch(r"[0-9]{1,8}\.[0-9]{1,3}", mult)):
        return {"status": "ocr_unreadable", **evidence}
    return {"status": "observed", **evidence, "chips": int(chips), "multiplier": float(mult)}


def active_business_tax(level):
    return level.get("blind_type") == 2 and (level.get("boss") or {}).get("id") == "BusinessTax"


def preview_product(chips, multiplier, *, taxed):
    if not all(type(value) in (int, float) and isfinite(value) and value >= 0 for value in (chips, multiplier)):
        return None
    product = Decimal(str(chips)) * Decimal(str(multiplier))
    factor = Decimal(".75") if taxed else Decimal(1)
    adjusted = product * factor
    return {"raw_product": float(product), "score_factor": float(factor), "adjusted_product": float(adjusted),
            "adjusted_score": int(adjusted.to_integral_value(rounding=ROUND_HALF_UP))}


def record_preview(view, visible=None):
    board = view["board"]
    taxed = active_business_tax(view["level"])
    native = preview_product(board.get("settlement_chips"), board.get("settlement_multiplier"), taxed=taxed)
    visual = preview_product(visible.get("chips"), visible.get("multiplier"), taxed=taxed) if visible else None
    if visible is not None:
        board["preview_ocr"] = {**visible, **(visual or {})}
    board["preview_native_product"] = native
    board["preview_policy_score"] = board.get("settlement_preview")
    if taxed:
        # The display excludes the tax. Never tax an engine estimate whose
        # inputs are unavailable or apply the factor to points already booked.
        board["preview_policy_score"] = int(native["adjusted_product"]) if native is not None else None


def comparison(board, actual):
    sources = {"ocr": board.get("preview_ocr"), "native": board.get("preview_native_product")}
    return {key: {"estimate": estimate["adjusted_score"], "actual_minus_estimate": actual - estimate["adjusted_score"]}
            for key, estimate in sources.items() if isinstance(estimate, dict) and "adjusted_score" in estimate}


def settlement_overflow_risk(view):
    board = view["board"]
    score, plays = board.get("blind_score"), board.get("plays")
    if type(score) is not int or score < 0 or type(plays) is not int or plays <= 0:
        return None
    readings = (board.get("preview_native_product"), board.get("preview_ocr"))
    positive = [r for r in readings if isinstance(r, dict) and (r.get("raw_product") or 0) > 0
                and (r.get("adjusted_product") or 0) > 0]
    for reading in positive:
        raw, added = reading["raw_product"], reading["adjusted_product"]
        if raw >= SAFE_SINGLE_SCORE or score + added >= INT32_MAX:
            return {"booked": score, "raw": int(raw), "added": int(added)}
    # A 0×1 frame during a settlement animation is missing evidence. It
    # cannot certify one more settlement when the banked score is already high.
    if not positive and score >= SAFE_SINGLE_SCORE and view["legal"].get("CanFinishCurrentBlind") is True:
        return {"booked": score, "raw": None, "added": None}
    return None
