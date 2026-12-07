"""Find the cleared-blind Continue control in the SDK catalog or the visible client."""
from functools import lru_cache
from pathlib import Path
from runtime_paths import VISION_ASSETS
import re


@lru_cache(maxsize=1)
def _reward_labels():
    import numpy as np
    from PIL import Image

    # Rows 3–5 of the PC navigation atlas: 继续, 通关奖励, 利息奖励.
    with Image.open(VISION_ASSETS / "pc_nav_labels.png") as atlas:
        labels = []
        for row, width, height in ((4, 120, 35), (5, 120, 35), (3, 62, 32)):
            patch = atlas.crop((0, row * 52, width, row * 52 + height)).convert("L")
            samples = np.asarray(patch.resize((width // 2, height // 2), Image.Resampling.BILINEAR),
                                 dtype=np.float64)
            centered = samples - samples.mean()
            labels.append(centered / np.linalg.norm(centered))
    return labels


def _label_center(image, area, template):
    import numpy as np
    from PIL import Image

    left, top, right, bottom = area
    patch = image.crop(area).resize(((right - left) // 2, (bottom - top) // 2),
                                    Image.Resampling.BILINEAR)
    pixels = np.asarray(patch, dtype=np.float64)
    height, width = template.shape
    patches = np.lib.stride_tricks.sliding_window_view(pixels, (height, width))
    # Integral sums keep normalization independent of text brightness and background.
    def sums(array):
        integral = np.pad(array.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
        return integral[height:, width:] - integral[:-height, width:] - integral[height:, :-width] + integral[:-height, :-width]

    length = np.sqrt(np.maximum(0.0, sums(pixels * pixels) - sums(pixels) ** 2 / template.size))
    dot = np.einsum("ijab,ab->ij", patches, template)
    scores = np.divide(dot, length, out=np.zeros_like(length), where=length > 0.001)
    y, x = np.unravel_index(scores.argmax(), scores.shape)
    if scores[y, x] > 0.72:
        return left + 2 * int(x) + width, top + 2 * int(y) + height
    return None


def reward_point(view, image):
    """Return the centre of the visible 继续 label in this client's pixel coordinates."""
    from PIL import Image

    if (view.get("identity", {}).get("phase") != 3
            or (view.get("level", {}).get("last_result") or {}).get("passed") is not True
            or image is None):
        return None
    width, height = image.size
    # Archived window chrome and cropped user captures shift the caption rows slightly.
    if width < 640 or height < 360 or not 1.69 <= width / height <= 1.86:
        return None
    normalized = image.convert("L").resize((1920, 1080), Image.Resampling.LANCZOS)
    areas = ((270, 480, 520, 600), (270, 557, 520, 681), (590, 790, 1280, 956))
    labels = []
    try:
        templates = _reward_labels()
    except FileNotFoundError:
        return None
    for area, template in zip(areas, templates):
        center = _label_center(normalized, area, template)
        if center is None:
            return None
        labels.append(center)
    clear, interest, button = labels
    if abs(clear[0] - interest[0]) > 24 or not 54 <= interest[1] - clear[1] <= 100:
        return None
    return round(button[0] * width / 1920), round(button[1] * height / 1080)


def _ui_key(value):
    text = str(value)
    return bool(re.fullmatch(r"[1-9][0-9]{0,19}", text)) and int(text) < 2**64


def open_shop_control(view, catalog):
    """Choose the unique reward control. A generic Continue can also restart a loss."""
    if (view.get("identity", {}).get("phase") != 3
            or (view.get("level", {}).get("last_result") or {}).get("passed") is not True
            or catalog.get("source") != "anomaly.nte.ui-buttons"
            or not _ui_key(catalog.get("frame"))):
        return None
    rows = [c for c in catalog.get("controls") or [] if isinstance(c, dict)
            and c.get("category") == 1 and c.get("reasons") == 0 and c.get("land") is False
            and c.get("owner") == "BlindResultWidget"
            and re.fullmatch(r"UI_BalatroLikeSceneForm_C(?:_[0-9]+)?", str(c.get("window", "")))]
    candidates = [c for c in rows if c.get("name") == "Button_Continue"
                  and str(c.get("text") or "").strip() in
                  ("", "继续", "领取过关奖励", "领取通关奖励", "领取奖励", "Continue", "Claim Reward")
                  and _ui_key(c.get("key"))]
    if len(candidates) != 1:
        return None
    button = candidates[0]
    # The observed loss dialog presents a continue/exit pair. It can linger
    # during page transitions; don't spend another run on that generic button.
    if any(c.get("name") == "Button_Exit" and c["window"] == button["window"] for c in rows):
        return None
    return button


def submit_open_shop(view, catalog, check, submit):
    """check() verifies revision; submit(op, selector) uses the existing public UI service."""
    control = open_shop_control(view, catalog)
    if control is None:
        raise ValueError("收益页没有唯一可核对的继续按钮，请手动进入商店")
    check()
    receipt = submit("reward", (catalog["frame"], control["key"]))
    return {**receipt, "route": "reward_widget", "widget": control["name"], "owner": control["owner"]}
