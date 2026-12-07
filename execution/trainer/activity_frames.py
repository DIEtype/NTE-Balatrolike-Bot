"""Project exported typed activity snapshots into decision-time observations."""
import argparse
from copy import deepcopy
import json
from pathlib import Path

from game_knowledge import identity


def observed_cards(rows):
    if not isinstance(rows, list):
        return None
    cards, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("CardID"), str) or not row["CardID"]:
            return None
        uid = row.get("InstanceID")
        if not isinstance(uid, (str, dict)) or not uid:
            return None
        key = json.dumps(uid, sort_keys=True, separators=(",", ":"))
        if key in seen:
            return None
        seen.add(key)
        cards.append(dict(instance_id=uid, card_id=row["CardID"], catalog=identity(row["CardID"]),
                          selected=row.get("bIsSelected"), attach_effects=row.get("AttachEffects"),
                          quoted_price=row.get("ShopFinalPrice")))
    return cards


class ActivityFrames:
    def __init__(self):
        self.session = None
        self.latest = -1
        self.terrain = None

    def observe(self, snapshot):
        session, rev = snapshot.get("SessionID"), snapshot.get("Revision")
        if session is None or session == "" or type(rev) is not int or rev < 0:
            raise ValueError("missing native session or revision")
        if session != self.session:
            self.session, self.latest, self.terrain = deepcopy(session), -1, None
        if rev < self.latest:
            raise ValueError("stale activity snapshot")
        self.latest = rev
        scope = (snapshot.get("Ante"), snapshot.get("Floor"), snapshot.get("BoardRevision"))
        can_cache = all(isinstance(v, (str, int)) and not isinstance(v, bool) for v in scope)
        if not can_cache or self.terrain and scope != self.terrain[0]:
            self.terrain = None
        plots = snapshot.get("Plots") if snapshot.get("bHasBoardData") is True else None
        terrain_source = None
        if isinstance(plots, list):
            terrain_source = "snapshot"
            self.terrain = (scope, deepcopy(plots)) if can_cache else None
        elif snapshot.get("bHasBoardData") is True:
            self.terrain = None
        elif self.terrain:
            plots, terrain_source = deepcopy(self.terrain[1]), "same_board_revision"
        board = snapshot.get("GridBuildings") if snapshot.get("bHasBoardData") is True else None
        shop = snapshot.get("bHasShopData") is True and snapshot.get("bHasShopState") is True
        return dict(session=session, revision=rev, phase=snapshot.get("Phase"), blind=scope[:2],
                    hand=observed_cards(snapshot.get("HandCards")) if snapshot.get("bHasDeckData") is True else None,
                    buildings=board if isinstance(board, list) else None, plots=plots if isinstance(plots, list) else None,
                    terrain_source=terrain_source, board_revision=scope[2], available_cells=(
                        snapshot.get("AvailableGridCells") if snapshot.get("bHasBoardData") is True else None),
                    money=snapshot.get("Money"), score=snapshot.get("CurrentBlindScore"),
                    target=snapshot.get("BlindTargetScore"), can_skip=snapshot.get("bCanSkipBlind"),
                    skip_tag=snapshot.get("SkipTagID"), discards_left=snapshot.get("DiscardsLeft"),
                    plays_left=snapshot.get("PlaysLeft"), shop_generation=snapshot.get("ShopGenerationID") if shop else None,
                    shop_cards=observed_cards(snapshot.get("ShopCards")) if shop else None,
                    coupons=snapshot.get("ShopCouponOffers") if shop else None,
                    packs=snapshot.get("ShopPackOffers") if shop else None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshots", type=Path, help="one GetStateSnapshot return object per JSONL line")
    parser.add_argument("observations", type=Path)
    options = parser.parse_args()
    projection = ActivityFrames()
    with options.snapshots.open(encoding="utf-8-sig") as source, options.observations.open("x", encoding="utf-8") as out:
        for line in source:
            if line.strip():
                out.write(json.dumps(projection.observe(json.loads(line)), ensure_ascii=False) + "\n")
