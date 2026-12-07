"""Typed identities from the four original 608116 tables, independent of a game run."""
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
import json
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[2] / "work/nte-board-research/data/ntedata-608116"
TABLES = {"building": "BuildingCards", "joker": "JokerCards",
          "empower": "EmpowerCards", "phantom": "PhantomCards"}


def _row_key(row_id):
    return row_id.lower() if row_id.isascii() else row_id


@dataclass(frozen=True)
class Card:
    kind: str
    row_id: str
    name: str
    _row: dict = field(repr=False, compare=False)

    @property
    def raw(self):
        """A consumer may annotate its own copy without changing another observation."""
        return deepcopy(self._row)


class Catalog:
    def __init__(self, tables):
        self._by_id = defaultdict(list)
        self._by_name = defaultdict(list)
        self._cards = []
        for kind, rows in tables.items():
            for row_id, row in rows.items():
                display = row["Common"]["DisplayName"]
                name = display["SourceString"]
                card = Card(kind, row_id, name, deepcopy(row))
                self._cards.append(card)
                self._by_id[_row_key(row_id)].append(card)
                for spelling in {name, display.get("LocalizedString")} - {None, ""}:
                    self._by_name[spelling].append(card)

    def __iter__(self):
        return iter(self._cards)

    def __len__(self):
        return len(self._cards)

    def resolve(self, kind=None, row_id=None, name=None):
        """Intersect all supplied evidence. A type or an approximate name alone cannot bind a row."""
        if any(x is not None and (not isinstance(x, str) or not x.strip())
               for x in (kind, row_id, name)):
            return ()
        if row_id is None and name is None:
            return ()
        by_id = self._by_id.get(_row_key(row_id.strip()), ()) if row_id is not None else None
        by_name = self._by_name.get(name.strip(), ()) if name is not None else None
        candidates = by_id if by_id is not None else by_name
        return tuple(card for card in candidates
                     if (kind is None or card.kind == kind.strip())
                     and (by_name is None or card in by_name))


@lru_cache(maxsize=1)
def get_catalog():
    tables = {}
    for kind, table in TABLES.items():
        source = SOURCE / f"DT_{table}.json"
        tables[kind] = json.loads(source.read_bytes())[0]["Rows"]
    return Catalog(tables)
