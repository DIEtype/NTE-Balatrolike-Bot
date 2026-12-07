"""Turn a collector artifact into the three in-run views the trainer needs.

The artifact only carries what the component exported: ids, raw enum bytes,
numbers. Names, descriptions and effects come from the build's data tables, so
this module is the single join point. Nothing here guesses a value: a field the
artifact does not contain stays missing, and an enum value with no established
label is shown as its raw number.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from math import isclose, isfinite
from os import scandir
from pathlib import Path

# The installer stages the 608116 tables under the trainer runtime directory.
_DATA_CANDIDATES = (
    Path(__file__).resolve().parent / "model" / "data" / "ntedata-608116",
)

CARD_TABLES = (
    ("DT_BuildingCards.json", "建筑"), ("DT_EmpowerCards.json", "特效卡"),
    ("DT_JokerCards.json", "策略"), ("DT_PhantomCards.json", "幻象"),
    ("DT_Coupons.json", "券"), ("DT_CardPacks.json", "卡包"),
)
# IDs corroborated by the 0.3.35 strategy/placement model, its rule replay,
# and the three negative materials in 608116 DT_GameFlowConfigs (N5/7/9).
# AttachEffectVisuals is a map: iteration order does not encode ordinals.
EFFECT_IDS = {0: "Laser", 1: "Shiny", 2: "Hologram", 4: "Glass", 5: "Hardened", 6: "Digital",
              7: "Steel", 10: "NegativeFilm",
              11: "Silver", 13: "Galaxy", 15: "Energy", 16: "Nail", 17: "Pollution",
              18: "ShortRental", 19: "Debt", 22: "Temporary", 23: "Mirage", 24: "GalaxyRetrigger"}

# Evidence for these labels, not guesses:
#   * EHTBalatroBlindType is declared Small, Big, Boss in DA_BalatroLike; the
#     observed runs show 0 on the first blind and 1 on the second.
#   * These four phases have been observed on the selection, play, reward
#     and shop pages respectively.
BLIND_TYPES = {0: "小关", 1: "大关", 2: "Boss"}
PHASES = {1: "选关", 2: "牌局中", 3: "通关奖励", 4: "商店"}


def blind_label(value) -> str:
    return BLIND_TYPES.get(value, f"类型 {value}" if value is not None else "未知")


def phase_label(value) -> str:
    return PHASES.get(value, f"阶段 {value}" if value is not None else "未知")


class Tables:
    """Lazily loaded config rows, keyed the way the game keys them."""

    def __init__(self, data: Path | None = None):
        self._root = data or next((p for p in _DATA_CANDIDATES if p.is_dir()), None)
        self._cache: dict[str, dict] = {}
        self._definitions: dict[str, dict] = {}
        self._labels: dict[str, str] | None = None

    @property
    def available(self) -> bool:
        return self._root is not None

    def rows(self, name: str) -> dict:
        if self._root is None:
            return {}
        if name not in self._cache:
            path = self._root / name
            if not path.is_file():
                self._cache[name] = {}
                return {}
            document = json.loads(path.read_text(encoding="utf-8-sig"))
            self._cache[name] = document[0]["Rows"]
        return self._cache[name]

    @staticmethod
    def _text(value) -> str:
        if isinstance(value, dict):
            return str(value.get("LocalizedString") or value.get("SourceString") or "")
        return str(value or "")

    def _row(self, table: str, key: str):
        rows = self.rows(table)
        if not isinstance(key, str) or not key:
            return None
        if key in rows:
            return rows[key]
        # UE preserves the spelling observed at runtime; table exports can use
        # different capitalization, e.g. Icecream in the pack vs IceCream.
        matches = [row for name, row in rows.items() if name.casefold() == key.casefold()]
        return matches[0] if len(matches) == 1 else None

    def named(self, table: str, key: str) -> dict | None:
        if not key:
            return None
        row = self._row(table, key)
        if row is None:
            return {"id": key, "name": "", "description": ""}
        common = row.get("Common", row)
        return {"id": key, "name": self._text(common.get("DisplayName")),
                "description": self._text(common.get("Description"))}

    def skip_tag(self, tag_id: str) -> dict | None:
        return self.named("DT_SkipTags.json", tag_id)

    def boss(self, boss_id: str) -> dict | None:
        return self.named("DT_BossConfig.json", boss_id)

    def card(self, card_id: str) -> dict | None:
        return self.named("DT_BuildingCards.json", card_id)

    def joker(self, card_id: str) -> dict | None:
        return self.named("DT_JokerCards.json", card_id)

    def kind(self, card_id: str) -> str:
        return self.definition(card_id)["kind"]

    def definition(self, card_id: str) -> dict:
        if card_id not in self._definitions:
            definition = {"name": "", "kind": "未知"}
            for table, kind in CARD_TABLES:
                row = self._row(table, card_id)
                if row is None:
                    continue
                common = row.get("Common", row)
                definition = {
                    "name": self._text(common.get("DisplayName")), "kind": kind,
                    "width": row.get("BuildWidth"), "height": row.get("BuildHeight"),
                    "base_capacity": row.get("BaseCapacity"), "conversion_rate": row.get("ConversionRate"),
                    "building_type": _enum_name(row.get("BldType")), "empower_type": _enum_name(row.get("EmpowerType")),
                    "copy_mode": _enum_name(row.get("CopyMode")), "can_copy": row.get("bCanAbilityCopy"),
                    "base_chips": row.get("InitialChips"), "base_mult": row.get("InitialMult"),
                    "base_xmult": row.get("InitialXMult"), "static_effects": common.get("Effects"),
                    "extra_hand_size": row.get("ExtraHandSize"),
                }
                break
            self._definitions[card_id] = definition
        return self._definitions[card_id]

    def effect_labels(self, effects):
        if not isinstance(effects, list):
            return None
        if self._labels is None:
            path = self._root / "DA_BalatroLike.json" if self._root else None
            self._labels = {}
            if path and path.is_file():
                asset = json.loads(path.read_text(encoding="utf-8-sig"))[0]["Properties"]
                for row in asset.get("AttachEffectVisuals", []):
                    self._labels[_enum_name(row["Key"])] = self._text(row["Value"].get("DisplayName"))
        labels = []
        for value in effects:
            name = EFFECT_IDS.get(value) if type(value) is int else _enum_name(value)
            labels.append(self._labels.get(name) or name or str(value))
        return labels

    def effect_details(self, effects):
        labels = self.effect_labels(effects)
        if labels is None:
            return None
        details = []
        for raw, label in zip(effects, labels):
            key = EFFECT_IDS.get(raw) if type(raw) is int else _enum_name(raw)
            row = self.rows("DT_EffectSets.json").get(key) or {}
            details.append({"raw": raw, "key": key, "name": label,
                            "description": self._text(row.get("Description"))})
        return details

    def coupon(self, content_id: str) -> dict | None:
        return self.named("DT_Coupons.json", content_id)

    def pack(self, content_id: str) -> dict:
        """A pack's rule row: draw counts, categories, rarity floor, price."""
        row = self.rows("DT_CardPacks.json").get(content_id) or {}
        return {"name": self._text(row.get("DisplayName")),
                "cost": row.get("Cost"),
                "card_count": row.get("CardCount"),
                "candidate_count": row.get("CandidateCount"),
                "categories": row.get("AllowCategories"),
                "min_rarity": (row.get("MinRarity") or "").split("::")[-1] or None}


def _state(artifact: dict) -> dict:
    value = artifact.get("state")
    return value if isinstance(value, dict) else {}


def _enum_name(value):
    return value.rsplit("::", 1)[-1] if isinstance(value, str) else None


@lru_cache(maxsize=1)
def _display_tables():
    return Tables()


def pack_effect_text(card, *, compact=False):
    effects = card.get("effects")
    if not isinstance(effects, list):
        return "附效未读"
    if not effects:
        return "无附效"
    details = card.get("effect_details")
    if not isinstance(details, list) or len(details) != len(effects):
        # Older exported observations retain the original AttachEffects array.
        details = _display_tables().effect_details(effects)
    names = []
    for detail in details:
        name = detail["name"] if detail["key"] else f"附效码{detail['raw']}"
        description = detail["description"]
        names.append(f"{name}（{description}）" if description and not compact else name)
    return "、".join(names)


def _settlement_joker_basis(steps):
    """Summarize runtime multiplier steps whose source is known."""
    factors, additions = {}, {}
    previous_mult = None
    additive_basis = None
    dynamic_xmult = {"BigSpender", "RefinedLifestyle", "HologramProjection", "SmallThingsAddUp"}
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        mult = step.get("RunningMult")
        if type(mult) not in (int, float) or not isfinite(mult) or mult <= 0:
            previous_mult = None
            continue
        source, operation = step.get("SourceID"), step.get("Op")
        slot = step.get("HighlightJokerSlot")
        uid = step.get("HighlightJokerInstanceID")
        joker_step = type(slot) is int and slot >= 0 and isinstance(source, str)
        instance = (joker_step and isinstance(uid, str) and re.fullmatch(r"[a-fA-F0-9]{32}", uid)
                    and uid != "0" * 32)
        multiplying = operation == 2 or operation == 3 and joker_step and source in dynamic_xmult
        # OnePunch reports its score delta as Op=3 even when the instance is a copier.
        if operation == 3 and joker_step and source == "OnePunch" and previous_mult is not None:
            multiplying = isclose(mult, 4 * previous_mult, rel_tol=1e-6)
        if previous_mult is not None and mult > previous_mult and joker_step and multiplying:
            if additive_basis is None:
                additive_basis = previous_mult
            if instance:
                prior = factors.get(uid)
                if prior is None or prior["card"] == source:
                    factors[uid] = {"card": source, "factor": (prior["factor"] if prior else 1.) * mult / previous_mult}
        elif instance:
            value = step.get("Value")
            if operation == 1 and type(value) in (int, float) and isfinite(value) and value > 0:
                fields = additions.setdefault(uid, {}).setdefault(source, {"chips": 0, "mult": 0})
                fields["chips"] += value
            elif operation == 3 and additive_basis is None and previous_mult is not None and mult > previous_mult:
                fields = additions.setdefault(uid, {}).setdefault(source, {"chips": 0, "mult": 0})
                fields["mult"] += mult - previous_mult
        previous_mult = mult
    return additive_basis, factors, additions


def level_view(artifact: dict, tables: Tables, *, declared_flow_id=None) -> dict:
    """Blind-selection view: what the next blind costs and what skipping gives."""
    state = _state(artifact)
    row = state.get("BlindRow") or {}
    preview = state.get("BlindPreview") or {}
    result = state.get("LastResult") or {}
    additive_basis, joker_factors, joker_additions = _settlement_joker_basis(result.get("Steps"))
    act = preview.get("Act") if preview.get("bPrepared") is True else row.get("Act")
    blind = state.get("CurrentBlindType")
    flow_id = state.get("SelectedFlowID") or declared_flow_id
    flow = tables.rows("DT_GameFlowConfigs.json").get(flow_id, {}) if flow_id else {}
    blind_rows = flow.get("Blinds", [])
    kind = {0: "Small", 1: "Big", 2: "Boss"}.get(blind)
    terms = next((item for item in blind_rows if item.get("Act") == act
                  and _enum_name(item.get("BlindType")) == kind), None)
    if terms is not None:
        terms_source = flow_id
    elif (type(blind) is int and row.get("Act") == act and row.get("BlindType") == blind
          and state.get("BlindTargetScore") == row.get("TargetScore") and row.get("TargetScore") is not None):
        terms, terms_source = row, "BlindRow"
    else:
        terms, terms_source = {}, None
    boss_id = preview.get("BossID") or state.get("BossID") or ""
    boss_row = tables.rows("DT_BossConfig.json").get(boss_id, {})
    last_act = max((item["Act"] for item in blind_rows), default=0)

    def table_target(chapter, name):
        growth = chapter - last_act
        if not last_act or (growth > 0 and not (growth < 31 and flow.get("EndlessTargetGrowRate") == 2)):
            return None
        base = next((item.get("TargetScore") for item in blind_rows if item["Act"] == min(chapter, last_act)
                     and _enum_name(item.get("BlindType")) == name), None)
        if type(base) is int and base > 0:
            return base << max(0, growth)
        return None

    targets = {}
    if preview.get("bPrepared") is True and type(act) is int:
        for name in ("Small", "Big", "Boss"):
            base = table_target(act, name)
            if base is None or (name == "Boss" and not boss_row):
                continue
            factor = preview.get("BossTargetScoreFactor") if (
                name == "Boss" and _enum_name(boss_row.get("Type")) == "Wall") else 1
            if isinstance(factor, (int, float)) and 1 <= factor <= 100 and base * factor <= 2**31 - 1:
                targets[name] = int(base * factor)
    next_target = targets.get({0: "Big", 1: "Boss"}.get(blind))
    if blind == 2 and type(act) is int:
        next_target = table_target(act + 1, "Small")
        if next_target is not None and next_target > 2**31 - 1:
            next_target = None
    owned = state.get("OwnedCoupons")
    regular_plays = regular_hand = next_plays = None
    if isinstance(owned, list) and type(flow.get("HandsPerRound")) is int and type(flow.get("StartHandSize")) is int:
        coupon_rows = tables.rows("DT_Coupons.json")
        regular_plays = flow["HandsPerRound"] + sum(coupon_rows.get(k, {}).get("ExtraHands", 0) for k in owned)
        regular_hand = flow["StartHandSize"] + sum(coupon_rows.get(k, {}).get("ExtraHandSize", 0) for k in owned)
        pending_plays = (state.get("SkipTags") or {}).get("BlindHands")
        if type(pending_plays) is int:
            next_plays = max(1, regular_plays + pending_plays - int(blind == 1 and boss_id == "TightDeadline"))
    return {
        "phase": phase_label(state.get("CurrentPhase")),
        "revision": state.get("revision"),
        "legal": state.get("legal") or {},
        "act": act,
        "floor": state.get("CurrentFloor"),
        "blind": blind_label(state.get("CurrentBlindType")),
        "blind_type": state.get("CurrentBlindType"),
        "skip_history": {key: (state.get("SkipTags") or {}).get(raw) for key, raw in
                         (("hands_played","HandsPlayed"), ("unused_discards","UnusedDiscards"),
                          ("skipped_blinds","SkippedBlinds"))},
        "skipped_blinds": (state.get("SkipTags") or {}).get("SkippedBlinds"),
        "display_tag_instances": _display_tag_instances((state.get("SkipTags") or {}).get("DisplayTags")),
        "target": state.get("BlindTargetScore", row.get("TargetScore")),
        "reward_chips": terms.get("RewardChips"),
        "skip_chips": terms.get("SkipChips"),
        "blind_terms_source": terms_source,
        "can_skip": (state.get("legal") or {}).get("CanSkipCurrentBlind"),
        "boss": tables.boss(boss_id),
        "act_targets": targets,
        "next_playable_target": next_target,
        "regular_settlements": regular_plays,
        "next_uncapped_settlements": next_plays,
        "base_hand_with_coupons": regular_hand,
        "boss_target_factor": preview.get("BossTargetScoreFactor"),
        "small_skip_tag": tables.skip_tag(preview.get("SmallSkipTagID") or ""),
        "big_skip_tag": tables.skip_tag(preview.get("BigSkipTagID") or ""),
        "skip_tags": [tag for tag in (tables.skip_tag(preview.get("SmallSkipTagID") or ""),
                                      tables.skip_tag(preview.get("BigSkipTagID") or "")) if tag],
        "last_result": {
            "passed": result.get("bPassed"),
            "score": result.get("score"),
            "before": result.get("BlindScoreBefore"),
            "after": result.get("BlindScoreAfter"),
            "capacity": result.get("SettlementCapacity"),
            "traffic": result.get("SettlementTraffic"),
            "congested_traffic": result.get("CongestedTraffic"),
            "congested": result.get("bCongested"),
        } if result else None,
        "last_scoring_board": {
            "chips": result.get("Chips"),
            "mult": result.get("Mult"),
            "additive_basis": additive_basis,
            "joker_factors": joker_factors,
            "joker_additions": joker_additions,
            "has_unattributed_multiplier": (any(s.get("Op") == 2
                                                and s.get("HighlightJokerSlot") == -1
                                                and s.get("HighlightBuildingIdx") == -1
                                                for s in result["Steps"] if isinstance(s, dict))
                                            if isinstance(result.get("Steps"), list) and result["Steps"] else None),
            "buildings": len(result["SettlementBuildings"]) if isinstance(result.get("SettlementBuildings"), list) else None,
            "joker_sources": sorted({s["SourceID"] for s in result.get("Steps") or []
                                     if isinstance(s, dict) and type(s.get("HighlightJokerSlot")) is int
                                     and s["HighlightJokerSlot"] >= 0 and isinstance(s.get("SourceID"), str)}),
        } if result else None,
    }


def _display_tag_instances(rows):
    if not isinstance(rows, list):
        return None
    tags = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        uid, tag = row.get("InstanceID"), row.get("TagID")
        if not isinstance(uid, str) or not uid or uid in tags or not isinstance(tag, str) or not tag:
            return None
        tags[uid] = tag
    return tags


def _instances(rows, details, nested, tables):
    """Preserve the source order and join the optional detail rows by identity."""
    by_id = {}
    for detail in details or []:
        if not isinstance(detail, dict):
            continue
        item = detail.get(nested, {}) if nested else detail
        if isinstance(item, dict) and isinstance(item.get("InstanceID"), str):
            uid = item["InstanceID"].lower()
            # A repeated ID cannot identify a unique detail row.
            by_id[uid] = None if uid in by_id else (item, detail)
    result = []
    seen = set()
    complete = isinstance(rows, list)
    for index, row in enumerate(rows or []):
        if not isinstance(row, dict):
            complete = False
            continue
        uid = row.get("id") or row.get("InstanceID")
        config = row.get("card") or row.get("CardID")
        if not isinstance(uid, str) or not uid or not isinstance(config, str) or not config:
            complete = False
            continue
        key = uid.lower()
        if key in seen or row.get("array_index", index) != index:
            complete = False
        seen.add(key)
        match = by_id.get(key)
        if match and match[0].get("CardID") != config:
            match = None
            complete = False
        item, detail = match or ({}, {})
        merged = {**detail, **row}
        attrs = {**item, **row}
        effects = attrs.get("AttachEffects")
        if not isinstance(effects, list):
            effects = None
        merged.update(tables.definition(config))
        merged.update(card=config, id=uid, index=index, effects=effects,
                      effect_names=tables.effect_labels(effects), rotated=attrs.get("bPlacementRotated"),
                      selected=attrs.get("bIsSelected"), upgrade=attrs.get("UpgradeLevel"),
                      price=attrs.get("ShopFinalPrice"))
        result.append(merged)
    return result, complete


def _cell(row, x_key, y_key):
    if isinstance(row, dict):
        x, y = row.get(x_key), row.get(y_key)
        if type(x) is int and type(y) is int and 0 <= x < 64 and 0 <= y < 64:
            return x, y
    return None


def plot_buildable(plot, state):
    """Classify one terrain override from the current or historical plot export."""
    terrain = plot.get("PlotType")
    if type(terrain) is not int or terrain not in (0, 2) or plot.get("bIsLocked") is not False:
        return False
    extra = ("bBossBlocked", "bPermanentlyBlocked")
    if any(key in plot for key in extra):
        return all(plot.get(key) is False for key in extra)
    # The older collector omitted both flags. Municipal Repairs temporarily
    # blocks four cells, and the Scheme phantom permanently blocks two.
    blind = state.get("CurrentBlindType")
    if blind == 2:
        boss = (state.get("Boss") or {}).get("BossID") or (state.get("BlindPreview") or {}).get("BossID")
        if not boss or boss in ("None", "MunicipalRepairs"):
            return False
    elif blind not in (0, 1):
        return False
    if plot.get("bPlayerPurchased") is not True:
        return False
    plots = state["Plots"]
    count = (state.get("array_counts") or {}).get("Plots", len(plots))
    if count != len(plots):
        return False
    # With two possible permanent overrides the old snapshot cannot identify
    # either tile. Other owned cells without an override remain playable.
    return sum(p.get("bPermanentlyBlocked") is not False for p in plots) < 2


def _geometry(state, buildings, buildings_known):
    raw = state.get("AvailableCells")
    plots = state.get("Plots")
    known = isinstance(raw, list) and isinstance(plots, list) and buildings_known
    cells = []
    for item in raw or []:
        cell = _cell(item, "X", "Y")
        if cell is None:
            known = False
        elif cell not in cells:
            cells.append(cell)
    occupied = set()
    for row in buildings:
        anchor = _cell(row, "GridX", "GridY")
        w, h, rotated = row.get("width"), row.get("height"), row.get("rotated")
        if (anchor is None or type(w) is not int or type(h) is not int or
                not 1 <= w <= 64 or not 1 <= h <= 64 or (w != h and type(rotated) is not bool)):
            row["footprint"] = None
            known = False
            continue
        if rotated:
            w, h = h, w
        x, y = anchor
        if x+w > 64 or y+h > 64:
            row["footprint"] = None
            known = False
            continue
        row["footprint"] = [(x+dx, y+dy) for dx in range(w) for dy in range(h)]
        occupied.update(row["footprint"])
    blocked = set()
    for plot in plots or []:
        cell = _cell(plot, "GridX", "GridY")
        if cell is None:
            known = False
            continue
        # A known coordinate with unverified terrain excludes only that tile.
        if not plot_buildable(plot, state):
            blocked.add(cell)
    return cells, [cell for cell in cells if cell not in occupied and cell not in blocked] if known else [], known


def traffic_view(state, buildings, buildings_known):
    """Expose the same native traffic/capacity evidence CityPaver tracks."""
    last = state.get("LastResult") or {}
    valid_result = isinstance(last.get("ResultID"), str) and last["ResultID"].strip("0") != ""
    fields = {"own": "OwnFlow", "carried": "CarriedFlow", "received_from_traffic": "ReceivedTrafficFlow",
              "accumulated": "AccumulatedFlow"}
    settlement_fields = {**fields, "received_overflow": "ReceivedOverflowFlow",
                         "unabsorbed_overflow": "UnabsorbedOverflowFlow", "direct": "DirectTrafficFlow",
                         "settlement_count": "SettlementCountThisRound"}
    return {
        "unassigned": state.get("UnassignedTraffic"),
        "buildings": [{"id": row["id"], "card": row["card"], "base_capacity": row.get("base_capacity"),
                       **{key: row.get(raw) for key, raw in fields.items()}}
                      for row in buildings] if buildings_known else None,
        "last_settlement": {
            "id": last["ResultID"], "traffic": last.get("SettlementTraffic"),
            "capacity": last.get("SettlementCapacity"), "congested": last.get("bCongested"),
            "overflow": last.get("CongestedTraffic"),
            "buildings": [{"id": row["Building"].get("InstanceID"), "card": row["Building"].get("CardID"),
                           "x": row.get("GridX"), "y": row.get("GridY"),
                           "effects": row["Building"].get("AttachEffects"),
                           "rotated": row["Building"].get("bPlacementRotated"),
                           **{key: row.get(raw) for key, raw in settlement_fields.items()}}
                          for row in last["SettlementBuildings"]
                          if isinstance(row, dict) and isinstance(row.get("Building"), dict)]
            if isinstance(last.get("SettlementBuildings"), list) else None,
        } if valid_result else None,
    }


def board_view(artifact: dict, tables: Tables) -> dict:
    """In-run view: hand, board, legal cells and the strategy slots."""
    state = _state(artifact)
    hand, hand_known = _instances(artifact.get("hand"), state.get("HandCardsDetail"), None, tables)
    buildings, buildings_known = _instances(state.get("GridBuildings"), state.get("GridBuildingsDetail"), "Building", tables)
    joker_details = state.get("JokersDetail")
    jokers, jokers_known = _instances(state.get("Jokers"), joker_details, "Card", tables)
    joker_count = (state.get("array_counts") or {}).get("Jokers")
    if type(joker_count) is int and joker_count != len(jokers):
        jokers_known = False
    joker_details_known = (jokers_known and isinstance(joker_details, list) and len(jokers) == len(joker_details)
                           and all(row["effects"] is not None for row in jokers))
    deck, deck_known = _instances(state.get("PermanentDeckDetail"), None, None, tables)
    deck_count = (state.get("array_counts") or {}).get("PermanentDeck")
    if type(deck_count) is int and deck_count != len(deck):
        deck_known = False
    cells, free_cells, geometry_known = _geometry(state, buildings, buildings_known)
    actions = state.get("BlindActions") or {}
    preview = (state.get("ScorePreview") or {}) if state.get("CurrentPhase") == 2 else {}
    return {
        "phase": phase_label(state.get("CurrentPhase")),
        "money": state.get("Money"),
        "blind_score": state.get("CurrentBlindScore"),
        "target": state.get("BlindTargetScore"),
        "settlement_preview": preview.get("EstimatedScore"),
        "settlement_chips": preview.get("TotalChips"),
        "settlement_multiplier": preview.get("TotalMult"),
        "traffic": traffic_view(state, buildings, buildings_known),
        "chips": state.get("CurrentBlindChips"),
        "mult": state.get("CurrentBlindMult"),
        "plays": state.get("PlaysLeft"),
        "discards": state.get("DiscardsLeft"),
        "discard_actions": actions.get("DiscardActions"),
        "settlements": actions.get("Settlements"),
        "placed_buildings": actions.get("PlacedBuildings"),
        "hand": hand,
        "hand_limit": state.get("HandSizeLimit"),
        "buildings": buildings,
        # AvailableCells is the buildable region, not the free cells: the
        # occupied ones are still listed by the game.
        "free_cells": free_cells,
        "cells": cells,
        "plain_opening_grid": geometry_known and set(cells) == {(x, y) for x in range(2, 5) for y in range(2, 5)}
        and not any(_cell(plot, "GridX", "GridY") in cells for plot in state.get("Plots") or []),
        "jokers": jokers,
        "joker_count": joker_count,
        "joker_limit": state.get("SyncedEffectiveMaxJokers"),
        "geometry_known": geometry_known,
        "permanent_deck": [{key: card.get(key) for key in (
            "id", "card", "kind", "building_type", "base_capacity", "width", "height",
            "upgrade", "effects", "effect_names")} for card in deck] if deck_known else None,
        "observed": {"hand": hand_known, "buildings": buildings_known, "jokers": jokers_known,
                     "joker_details": joker_details_known,
                     "cells": isinstance(state.get("AvailableCells"), list),
                     "plots": isinstance(state.get("Plots"), list), "permanent_deck": deck_known},
    }


def shop_view(artifact: dict, tables: Tables) -> dict:
    """Shop view: what is on the shelf, what it costs, and how rerolling moves."""
    state = _state(artifact)
    ids = {}
    for entry in state.get("ShopCardIds") or []:
        if isinstance(entry, dict) and type(entry.get("index")) is int:
            index = entry["index"]
            ids[index] = None if index in ids else entry
    offers = []
    detail_rows = state.get("ShopCardsDetail") or []
    for position, row in enumerate(state.get("ShopCards") or []):
        if not isinstance(row, dict):
            row = {}
        card_id = row.get("CardID") or ""
        identity = ids.get(position) or {}
        matching = [d for d in detail_rows if isinstance(d, dict) and row.get("InstanceID")
                    and d.get("InstanceID") == row["InstanceID"] and d.get("CardID") == card_id]
        effects = matching[0].get("AttachEffects") if len(matching) == 1 else row.get("AttachEffects")
        offers.append({**tables.definition(card_id), "card": card_id, "index": position,
                       "price": row.get("ShopFinalPrice"), "id": row.get("InstanceID"),
                       "name_id": identity.get("name_id"), "number": identity.get("number"),
                       "effects": effects, "effect_names": tables.effect_labels(effects),
                       "upgrade": row.get("UpgradeLevel")})
    coupons = []
    for position, row in enumerate(state.get("ShopCouponOffers") or []):
        if not isinstance(row, dict):
            row = {}
        named = tables.coupon(row.get("ContentID") or "") or {}
        coupons.append({"index": position, "content": row.get("ContentID"), "name": named.get("name", ""),
                        "price": row.get("FinalPrice"), "offer": row.get("OfferId")})
    return {
        "phase": phase_label(state.get("CurrentPhase")),
        "money": state.get("Money"),
        "ready": state.get("bShopStateReady"),
        "generation": state.get("ShopGenerationID"),
        "reroll_spent": state.get("ShopRerollSpent"),
        "reroll_cost": state.get("SyncedShopRerollCost"),
        "offers": offers,
        "coupons": coupons,
        "pack": {
            "cards": [{**tables.definition(card.get("CardID") or ""), "index": position, "card": card.get("CardID"),
                       "id": (card.get("InstanceID") if isinstance(card.get("InstanceID"), str) else None),
                       "selected": card.get("bIsSelected"),
                       "effects": card.get("AttachEffects"), "effect_names": tables.effect_labels(card.get("AttachEffects")),
                       "effect_details": tables.effect_details(card.get("AttachEffects"))}
                      for position, card in enumerate(state.get("PendingPackCards") or [])
                      if isinstance(card, dict)],
            "id": state.get("PendingPackID"),
            "config": state.get("PendingPackConfigID"),
            "picks": state.get("PendingPackPickCount"),
            "choices": len(state["PendingPackChoices"]) if isinstance(state.get("PendingPackChoices"), list) else None,
            "phantom": state.get("bPendingPhantomPack"),
        },
        "packs": [{"content": row.get("ContentID") if isinstance(row, dict) else None,
                   "price": row.get("FinalPrice") if isinstance(row, dict) else None,
                   "offer": row.get("OfferId") if isinstance(row, dict) else None,
                   "rules": tables.pack(row.get("ContentID") or "") if isinstance(row, dict) else {}}
                  for row in (state.get("ShopPackOffers") or [])],
        "coupon_rows": [{"content": row.get("ContentID") if isinstance(row, dict) else None,
                         "price": row.get("FinalPrice") if isinstance(row, dict) else None}
                        for row in (state.get("ShopCouponOffers") or [])],
        "counts": state.get("array_counts") or {},
        "owned": [{"id": str(coupon), "name": (tables.coupon(str(coupon)) or {}).get("name", "")}
                  for coupon in state.get("OwnedCoupons") or []],
        "plot_candidates": state.get("ShopPlotCandidates") or [],
        "plot_costs": state.get("SyncedPlotPurchaseCosts") or [],
        "observed": {key: isinstance(state.get(field), list) for key, field in (
            ("offers", "ShopCards"), ("coupons", "ShopCouponOffers"), ("packs", "ShopPackOffers"),
            ("pack_cards", "PendingPackCards"), ("plot_candidates", "ShopPlotCandidates"),
            ("plot_costs", "SyncedPlotPurchaseCosts"))},
    }


@lru_cache(maxsize=128)
def _observation_file(path: Path, mtime_ns: int, size: int) -> bool:
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return False
    if not isinstance(doc, dict):
        return False
    state = doc.get("state")
    return (doc.get("source") == "research.balatro-hand" and doc.get("op") == "hand_read"
            and doc.get("ticket") == path.stem and doc.get("host") == path.parent.parent.name
            and isinstance(state, dict) and bool(state) and isinstance(doc.get("hand"), list)
            and (doc.get("status"), doc.get("read_state")) in (("ok", "success"), ("empty_hand", "empty")))


def newest_artifact(session: Path) -> Path | None:
    folder = session / "hand"
    candidates = []
    try:
        with scandir(folder) as entries:
            for entry in entries:
                if re.fullmatch(r"[0-9a-fA-F]{32}\.json", entry.name, re.IGNORECASE) is None:
                    continue
                try:
                    stat = entry.stat()
                except FileNotFoundError:
                    continue
                candidates.append((stat.st_mtime_ns, entry.name.casefold(), entry.name, stat.st_size))
    except (FileNotFoundError, NotADirectoryError):
        return None
    for mtime, _, name, size in sorted(candidates, reverse=True):
        path = folder / name
        if _observation_file(path, mtime, size):
            return path
    return None


def render(artifact: dict, tables: Tables) -> str:
    """Plain-text rendering shared by the tab and the command line."""
    level, board, shop = level_view(artifact, tables), board_view(artifact, tables), shop_view(artifact, tables)
    lines: list[str] = []
    revision = level.get("revision")
    stamp = f"修订 {revision}" if revision is not None else "修订 -"
    lines.append(f"阶段 {level['phase']}   {stamp}   第 {level['act']} 章 · 层 {level['floor']}   金币 {board['money']}")
    legal = level.get("legal") or {}
    if legal:
        lines.append("可执行：" + "  ".join(f"{name}={'可' if value else '否'}" for name, value in legal.items()))
    lines.append(f"本关 {level['blind']}   目标 {level['target']}   奖励 {level['reward_chips']}   "
                 f"跳过给 {level['skip_chips']}   可跳过 {level['can_skip']}")
    if level["boss"]:
        lines.append(f"Boss {level['boss']['name'] or level['boss']['id']} "
                     f"(×{level['boss_target_factor']})：{level['boss']['description']}")
    for index, tag in enumerate(level["skip_tags"], 1):
        lines.append(f"跳过标签{index} {tag['name'] or tag['id']}：{tag['description']}")
    lines.append("")
    special = [card for card in board["hand"] if card.get("kind") not in ("建筑", "未知", "")]
    hand_count = len(board["hand"]) if board["observed"]["hand"] else "未知"
    lines.append(f"手牌 {hand_count}"
                 + (f"（含 {len(special)} 张非建筑）" if special else "") + "： "
                 + "、".join(f"{card.get('name') or card['card']}"
                             + (f"[{card['kind']}]" if card.get("kind") not in ("建筑", "") else "")
                             + (f"（{'、'.join(card['effect_names'])}）" if card.get("effect_names") else "")
                             + ("(选中)" if card["selected"] else "")
                             for card in board["hand"]))
    building_count = len(board["buildings"]) if board["observed"]["buildings"] else "未知"
    lines.append(f"棋盘 {building_count}：" + "、".join(
        f"({slot.get('GridX')},{slot.get('GridY')}){slot.get('card')}"
        + (f"[{'、'.join(slot['effect_names'])}]" if slot.get("effect_names") else "")
        for slot in board["buildings"]))
    lines.append("空格未知" if not board["geometry_known"] else f"空格 {len(board['free_cells'])}： "
                 + " ".join(f"({x},{y})" for x, y in board["free_cells"]))
    joker_count = len(board["jokers"]) if board["observed"]["jokers"] else "未知"
    lines.append(f"策略 {joker_count}/{board['joker_limit']}：" + "、".join(
        str(slot.get("name") or slot.get("card")) for slot in board["jokers"]))
    if shop["offers"] or shop["coupons"] or shop["packs"]:
        lines.append("")
        lines.append(f"货架（刷新 {shop['reroll_spent']} 次，下次 {shop['reroll_cost']} 金）：")
        for offer in shop["offers"]:
            lines.append(f"   {offer['card']} {offer['name']} {offer['price']} 金  {offer['id']}")
        for pack in shop["packs"]:
            rules = pack.get("rules") or {}
            summary = []
            if rules.get("candidate_count") and rules.get("card_count"):
                summary.append(f"{rules['candidate_count']}选{rules['card_count']}")
            if rules.get("categories"):
                summary.append("/".join(str(value).split("::")[-1] for value in rules["categories"]))
            if rules.get("min_rarity"):
                summary.append("最低" + str(rules["min_rarity"]))
            lines.append(f"   包 {pack['content']} {pack['price']}金"
                         + (f" · {' · '.join(summary)}" if summary else ""))
        for coupon in shop["coupons"]:
            lines.append(f"   券 {coupon['content']} {coupon['name']} {coupon['price']} 金  {coupon['offer']}")
    pack = shop.get("pack") or {}
    if pack.get("config") or pack.get("picks"):
        lines.append(f"开包：{pack.get('config') or '?'} · 剩余选择 {pack.get('picks')}"
                     + ("（幻象包）" if pack.get("phantom") else ""))
        for card in pack.get("cards") or []:
            lines.append(f"   [{card['index']}] {card['card']}"
                         + (f"（{card['name']}）" if card.get("name") else "")
                         + f" · {pack_effect_text(card)}"
                         + ("  ← 已选中" if card.get("selected") else ""))
    if shop["counts"]:
        lines.append("   " + " ".join(f"{name}={count}" for name, count in shop["counts"].items()))
    if shop["owned"]:
        lines.append("   已持券：" + "、".join(row["name"] or row["id"] for row in shop["owned"]))
    if shop["plot_costs"]:
        lines.append(f"   地块价格 {shop['plot_costs']}   候选地块 {len(shop['plot_candidates'])} 个")
    steps = (artifact.get("state") or {}).get("LastResult", {}).get("Steps")
    if isinstance(steps, list) and steps:
        lines.append(f"   上关结算 {len(steps)} 步")
    return "\n".join(lines)
