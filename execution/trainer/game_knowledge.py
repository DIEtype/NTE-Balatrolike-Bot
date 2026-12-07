"""608116 identities, measured common effects, and scoped terrain observations."""
from functools import lru_cache
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys

HERE = Path(__file__).resolve().parent
MODEL = HERE/"model"
DATA = MODEL/"data/ntedata-608116"

def _load(name, path):
    spec = importlib.util.spec_from_file_location(name,path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name]=module
    spec.loader.exec_module(module)
    return module

@lru_cache(maxsize=1)
def catalog():
    lib=_load("trainer_card_database",MODEL/"card_catalog.py")
    return lib.Catalog({kind:json.loads((DATA/f"DT_{table}.json").read_bytes())[0]["Rows"]
                        for kind,table in lib.TABLES.items()})

@lru_cache(maxsize=1)
def rules():
    return _load("trainer_common_rules",MODEL/"candidate_settlement.py")

@lru_cache(maxsize=1024)
def identify(code,kind=None):
    if not isinstance(code,str) or not code.strip():return None
    matches=catalog().resolve(kind=kind,row_id=code) or catalog().resolve(kind=kind,name=code)
    if len(matches)==1:return matches[0]
    return None

def identity(code,kind=None):
    c=identify(code,kind)
    return {"raw_id":code,"row_id":c.row_id if c else None,"kind":c.kind if c else kind,
            "name":c.name if c else None,"lookup":"matched" if c else "unresolved"}

AUX={"pack":"CardPacks","coupon":"Coupons","tag":"SkipTags","boss":"BossConfig","effect":"EffectSets","assistant":"NPCConfigs"}
@lru_cache(maxsize=None)
def lookup_table(kind):
    data=json.loads((DATA/f"DT_{AUX[kind]}.json").read_bytes())[0]["Rows"]
    index={}
    for row_id,row in data.items():
        label=row.get("Common",row).get("DisplayName",{})
        name=label.get("SourceString") or label.get("LocalizedString") or row_id
        for key in {row_id,name,label.get("LocalizedString")} - {None,""}:
            index.setdefault(key.casefold(),set()).add((row_id,name))
    return index

def reference(code,kind):
    if kind not in AUX:return identity(code,kind)
    matches=lookup_table(kind).get(code.casefold(),()) if isinstance(code,str) else ()
    row,name=next(iter(matches)) if len(matches)==1 else (None,None)
    return dict(raw_id=code,kind=kind,row_id=row,name=name,lookup="matched" if row else "unresolved")

def common_effects(card,scene):
    engine=rules(); result=[]
    def unobserved_roll(*_):raise engine.Missing("random_outcome")
    for rule in card.raw["Common"].get("Effects",[]):
        trigger=rule["Trigger"].split("::")[-1]
        if trigger!="OnSettlement":continue
        op=rule["Op"].split("::")[-1]
        try:
            val=engine.value_of({**rule,"Op":op},scene,unobserved_roll)
            result.append((op,val if val is not None else 0,"rule" if val is not None else "inactive"))
        except (engine.Missing,KeyError,ValueError):
            result.append((op,None,"unobserved"))
    return result

def generic_shop_value(card,scene):
    # Only compare deterministic settlement terms in the same measured chip/mult context.
    if not card or card.kind!="joker":return None
    chips,mult=scene.get("base_chips"),scene.get("base_mult")
    if not all(type(v) in (float,int) and v>0 for v in (chips,mult)):return None
    c,m=chips,mult
    for op,value,status in common_effects(card,scene):
        if status!="rule":continue
        if op=="AddChips":c+=value
        elif op=="AddMult":m+=value
        elif op=="XMult":m*=value
    return c*m-chips*mult

class Terrain:
    """Only publisher-identified run and layout may retain identified cells between observations."""
    def __init__(self,path):
        self.db=sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS layouts(host,run,layout,revision INTEGER,cells TEXT,PRIMARY KEY(host,run,layout))")

    def update(self,host,run,layout,revision,tiles,complete=False):
        if not all(isinstance(s,str) and s for s in (host,run,layout)) or type(revision)!=int or revision<0:
            return {}
        key=(host,run,layout)
        current=self.db.execute("SELECT revision,cells FROM layouts WHERE host=? AND run=? AND layout=?",key).fetchone()
        known=json.loads(current[1]) if current else {}
        if current and revision<current[0]:return known
        delta={}
        for cell,kind in tiles.items():
            if isinstance(cell,str) and isinstance(kind,str) and kind:
                delta[cell]=kind
        mapped=(dict(delta) if complete else known|delta)
        if current and revision==current[0] and mapped!=known:
            # Two incompatible views of the same revision cannot establish a terrain fact.
            for cell in known.keys()|mapped.keys():
                if mapped.get(cell)!=known.get(cell):mapped[cell]="unknown"
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO layouts VALUES(?,?,?,?,?)",
                            (*key,revision,json.dumps(mapped,ensure_ascii=False)))
        return mapped
