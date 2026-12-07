"""Shared plot placement rules. Coordinates are stable across terrain changes."""
PLAIN = "普通地"
PREMIUM = "高价值"
RIVER = "河景"
MONUMENT = "城市纪念碑"
KINDS = (PLAIN, PREMIUM, RIVER, MONUMENT)
UNBUILDABLE = frozenset((RIVER, MONUMENT))


def plot_targets(owned, special, kind):
    from planner import border
    if kind not in KINDS:
        raise ValueError(f"未知地块：{kind}")
    rim = border(frozenset(owned))
    # Buying plain land on existing plain land cannot improve the board.
    return rim if kind == PLAIN else rim | (owned-special)
