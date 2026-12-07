"""Only consider paying for plain ecological growth when the visible deck can support it."""
from card_model import CARDS
from v90 import effects, name


def has_growth_source(deck):
    plants = [CARDS.get(name(c), {}).get("props", {}) for c in deck]
    nature = [p for p in plants if p.get("BldType") == "Nature"]
    return any(not aura.get("bRequireAdjacentOtherNature") or len(nature) >= 2
               for plant in nature for aura in plant.get("Auras", []))


class NatureMarket:
    def market(self, state, groups, phase):
        section, field = ("pack", "candidates") if phase == "pack" else ("shop", "offers")
        shelf = state.get(section) or {}
        cards = shelf.get(field) or []
        if any(name(c) == "GreenArchive" and not effects(c) for c in cards):
            if not has_growth_source(state.get("deck") or []):
                allowed = [c for c in cards if name(c) != "GreenArchive" or effects(c)]
                state = dict(state, **{section: dict(shelf, **{field: allowed})})
        return super().market(state, groups, phase)

