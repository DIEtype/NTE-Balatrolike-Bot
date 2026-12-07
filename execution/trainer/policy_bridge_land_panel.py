"""Drive the land shop through the existing Anomaly UI buttons."""
from uuid import uuid4

import n10_run as host
from policy_bridge_land import purchase_terms


def named_button(catalog, name, owner):
    # The trainer's click_nth matches substrings in either the name or caption.
    # Require the same singleton match before using that public UI command.
    matches = [c for c in catalog.get("controls", []) if c.get("category") == 1
               and (name in c.get("name", "") or name in c.get("text", ""))]
    if len(matches) != 1:
        return None
    button = matches[0]
    if (button.get("name") != name or button.get("owner") != owner or button.get("reasons") != 0
            or not button.get("window", "").startswith("BPUI_BalatroLikeShopMain_C_")):
        return None
    return button


def open_premium_panel(channel, view, xy, stop):
    purchase_terms(view, *xy)
    catalog = host._controls(channel, stop)
    name = "Button_ExpandHighValue"
    if not named_button(catalog, name, "ShopLandPanel"):
        raise ValueError("商店没有唯一可点击的高价值地块商品")
    if stop.is_set() or channel.name != view["identity"]["host"]:
        raise ValueError("购地宿主已变化或本轮已停止")
    return host.collector_receipt(channel, view, uuid4().hex, "click_nth", [name, 0], stop)


def land_page(catalog):
    """The same Confirm button is disabled before a tile has been picked."""
    owner = "ShopLandPanel"
    if named_button(catalog, "Button_ExpandHighValue", owner):
        return "shelf"
    cancel = named_button(catalog, "Button_CancelPurchase", owner)
    if not cancel:
        return "unknown"
    confirm = [c for c in catalog.get("controls", []) if c.get("window") == cancel["window"]
               and c.get("owner") == owner and c.get("name") == "Button_ConfirmPurchase"]
    if len(confirm) == 1 and confirm[0].get("category") == 2:
        return "choose"
    if named_button(catalog, "Button_ConfirmPurchase", owner):
        return "selected"
    return "unknown"


def wait_page(channel, stop, expected):
    for pause in (0, .15, .3, .6, 1):
        if stop.wait(pause):
            raise ValueError("选地已停止")
        catalog = host._controls(channel, stop)
        if land_page(catalog) == expected:
            return catalog
    raise ValueError(f"地块面板未进入预期状态 {expected}")


def click_panel_button(channel, view, name, expected_page, stop):
    catalog = host._controls(channel, stop)
    if (channel.name != view["identity"]["host"] or stop.is_set() or land_page(catalog) != expected_page
            or not named_button(catalog, name, "ShopLandPanel")):
        raise ValueError("地块面板或按钮状态已变化")
    return host.collector_receipt(channel, view, uuid4().hex, "click_nth", [name, 0], stop)
