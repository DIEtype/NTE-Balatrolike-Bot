"""Black Feather N1 chapter policy comparison and real-game experiment ledger."""
from collections import Counter
from datetime import datetime, timezone
from itertools import product
import json
import os
from pathlib import Path
import re
from secrets import choice
import sqlite3
import sys
from time import time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
MODEL = HERE / "model"
sys.path.insert(0, str(MODEL))
import black_feather as bf

ROUTES = ("enter", "tag")
SWAPS = ("base", "first")
ARMS = tuple(product(ROUTES, SWAPS))
MODES = {"跳关": tuple((r, "base") for r in ROUTES),
         "黑羽首换": tuple(("enter", s) for s in SWAPS), "联合": ARMS}
PRIORITY = ("LittleGreen", "StreetShop", "Takoyaki", "Arcade", "OneCafe")
GOOD_TAGS = ("tag_economy", "tag_investment")
TAG_NAMES = {key: bf.row_name(key, bf.rows("SkipTags")[key]) for key in bf.TAGS}
BLINDS = ("小关", "大关", "底关")
LABEL = {"enter": "每关都打", "tag": "仅杠杆玩家／年终奖才跳", "base": "沿用原首换时机",
         "first": "优先首换强化", "skip": "跳关", "play": "进入关卡",
         "swap": "立即单换", "usual": "按原策略继续"}

def now():
    return datetime.now(timezone.utc).isoformat()

def write_json(path, obj):
    tmp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)

def route(arm, blind, tag):
    return "skip" if arm == "tag" and blind < 2 and tag in GOOD_TAGS else "play"

def queue_request(folder, ticket, op, selector=None):
    inbox = folder / "request.txt"
    if inbox.exists():
        try:
            previous = inbox.read_text(encoding="ascii").split()
            if int(previous[2]) < int(time()*1000):
                inbox.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
    tmp = folder / (ticket+".tmp")
    extra="" if selector is None else " "+" ".join(str(int(v)) for v in selector)
    tmp.write_text(f"{ticket} {op} {int(time()*1000)+6000}{extra}", encoding="ascii")
    try:
        os.rename(tmp, inbox)
    except FileExistsError:
        raise ValueError("已有请求在等待 Anomaly 读取，稍后再试。") from None
    finally:
        tmp.unlink(missing_ok=True)

def select_action(view, actions, arm):
    from game_knowledge import identify
    actions=tuple(a for a in actions if a.kind!="land")
    if not actions:raise ValueError("当前局面没有允许的动作")
    if view.phase == "route":
        candidate = bf.Action("skip" if route(arm[0], view.blind,
                              view.tags[view.blind] if view.blind < 2 else "") == "skip" else "enter")
        return candidate if candidate in actions else actions[0]
    if (arm[1] == "first" and view.phase == "playing" and view.character == "黑羽"
            and view.swaps_used == 0 and bf.Action("clear") not in actions):
        singles = {a.ids[0]: a for a in actions if a.kind == "swap" and len(a.ids) == 1}
        cards = [c for c in view.hand if c.uid in singles and identify(c.row,"building") and not c.edition]
        if cards:
            best = min(cards, key=lambda c: (PRIORITY.index(c.row) if c.row in PRIORITY else len(PRIORITY), c.uid))
            return singles[best.uid]
    try:
        chosen=bf.income_policy(view, actions)
        if chosen in actions:return chosen
    except (NotImplementedError,KeyError):
        pass
    # Incomplete rule coverage is local to an estimate. Only choose among actions
    # that the environment already declared legal.
    if view.phase=="shop":
        for row in bf.ECONOMY_PICKS:
            for offer in view.offers:
                a=bf.Action("buy",slot=offer.slot)
                if offer.row==row and a in actions:return a
    if view.phase=="playing":
        if bf.Action("clear") in actions:return bf.Action("clear")
        hand={c.uid:identify(c.row) for c in view.hand}
        placements=[a for a in actions if a.kind=="place" and a.ids and hand.get(a.ids[0])
                    and hand[a.ids[0]].kind=="building"]
        if placements:return max(placements,key=lambda a:hand[a.ids[0]].raw["BaseCapacity"])
    for kind in ("clear","settle","leave","finish_pack","enter","choose_theme"):
        found=next((a for a in actions if a.kind==kind),None)
        if found:return found
    return actions[0]

def episode(seed, arm, stopped):
    env = bf.Chapter(seed)
    moves = []
    while env.phase not in ("won", "failed"):
        if stopped():
            raise InterruptedError("已停止")
        v = env.observe()
        a = select_action(v, env.legal_actions(), arm)
        env.step(a)
        event = env.history[-1]
        if a.kind in ("skip", "enter") or (a.kind == "swap" and not v.swaps_used):
            moves.append(dict(blind=v.blind, action=a.kind, ids=a.ids,
                              tag=v.tags[v.blind] if v.blind < 2 else None, granted=event.get("granted"),
                              wallet_before=v.wallet, wallet_after=env.wallet))
    return dict(seed=seed, arm=list(arm), won=env.phase == "won", wallet=env.wallet,
                blinds=env.results, decisions=moves)

def arm_stats(episodes, arm):
    samples = [e for e in episodes if tuple(e["arm"]) == arm]
    return dict(arm=arm, chapters=len(samples), wins=sum(e["won"] for e in samples),
                mean_wallet=round(sum(e["wallet"] for e in samples)/len(samples), 3),
                skips=sum(d["action"] == "skip" for e in samples for d in e["decisions"]),
                enhancements=sum(bool(d["granted"]) for e in samples for d in e["decisions"]))

def fit(folder, mode, start, n, h, progress=lambda *_: None, stopped=lambda: False):
    if mode not in MODES or not 1 <= n <= 5000 or not 1 <= h <= 2000 or start < 0:
        raise ValueError("训练章数须为 1–5000，留出章数须为 1–2000，种子须非负。")
    arms = MODES[mode]
    train, hold = [], []
    total, done = None, 0
    def sample(seeds, options, out, split):
        nonlocal done
        for seed in seeds:
            for arm in options:
                sample = episode(seed, arm, stopped)
                out.append(dict(split=split, **sample))
                done += 1
                progress(done, total, split)
    baseline = arms[0]
    total = n * len(arms)
    sample(range(start, start+n), arms, train, "train")
    table = [arm_stats(train, a) for a in arms]
    winner = max(table, key=lambda s: (s["wins"], s["mean_wallet"]))["arm"]
    # The winner stays frozen; evaluating every arm also exposes effects of each factor.
    total += h * len(arms)
    sample(range(start+n, start+n+h), arms, hold, "holdout")
    folder.mkdir(parents=True, exist_ok=True)
    report = dict(source="chapter_simulator", character="黑羽", difficulty="N1", chapter=1,
                  base_policy="income", rules_version=2, mode=mode, start_seed=start,
                  training_count=n, holdout_count=h, selected=winner, baseline=baseline,
                  train=table, holdout=[arm_stats(hold, a) for a in arms],
                  episodes=train+hold, created_at=now())
    path = folder / ("sim-" + uuid4().hex + ".json")
    write_json(path, report)
    return path, report

class Live:
    def __init__(self, folder, host="manual"):
        self.folder = Path(folder)
        if host != "manual" and not re.fullmatch(r"[0-9]{1,10}-[0-9]{1,20}",host):
            raise ValueError("无效的 Anomaly 宿主标识。")
        self.host = host
        self.channel = None if host == "manual" else self.folder/"hosts"/host
        self.folder.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.folder / "live.sqlite")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS runs(
          id TEXT PRIMARY KEY, mode TEXT, route TEXT, swap TEXT, started TEXT,
          status TEXT DEFAULT 'open', wallet INTEGER, ended TEXT, host TEXT NOT NULL DEFAULT 'manual');
        CREATE UNIQUE INDEX IF NOT EXISTS one_open ON runs(status) WHERE status='open';
        CREATE TABLE IF NOT EXISTS decisions(
          id TEXT PRIMARY KEY, run TEXT, blind INTEGER, kind TEXT, context TEXT, advice TEXT,
          created TEXT, actual TEXT, detail TEXT, confirmed TEXT, ticket TEXT,
          UNIQUE(run, blind, kind));
        CREATE TABLE IF NOT EXISTS models(
          mode TEXT PRIMARY KEY, route TEXT, swap TEXT, frozen TEXT, training TEXT);
        """)
        if "host" not in {r[1] for r in self.db.execute("PRAGMA table_info(runs)")}:
            self.db.execute("ALTER TABLE runs ADD COLUMN host TEXT NOT NULL DEFAULT 'manual'")

    def require_host(self):
        r = self.current()
        if r and r["host"] != self.host:
            raise ValueError("已有章节属于另一个宿主。请从原实例恢复，或将旧章记为中止后重新开始。")

    def current(self):
        return self.db.execute("SELECT * FROM runs WHERE status='open'").fetchone()

    def decisions(self, run):
        return self.db.execute("SELECT * FROM decisions WHERE run=? ORDER BY rowid", (run,)).fetchall()

    def start(self, mode):
        if self.current() or mode not in MODES:
            raise ValueError("请先结束当前章，并选择训练主题。")
        with self.db:
            model = self.model(mode)
            options = list(dict.fromkeys((MODES[mode][0],(model["route"],model["swap"])))) if model else MODES[mode]
            counts = Counter((r[0],r[1]) for r in self.db.execute(
                "SELECT route,swap FROM runs WHERE mode=? AND started>=?", (mode,model["frozen"] if model else "")))
            least = min(counts[a] for a in options)
            arm = choice([a for a in options if counts[a] == least])
            self.db.execute("INSERT INTO runs(id,mode,route,swap,started,host) VALUES(?,?,?,?,?,?)",
                            (uuid4().hex,mode,*arm,now(),self.host))
        return self.current()

    def model(self, mode):
        return self.db.execute("SELECT * FROM models WHERE mode=?",(mode,)).fetchone()

    def freeze(self, mode):
        if mode not in MODES or self.current() or self.model(mode):
            raise ValueError("请在章节之间首次冻结该主题的候选策略。")
        trials = [dict(r) for r in self.db.execute(
            "SELECT * FROM runs WHERE mode=? AND status IN ('won','failed') ORDER BY rowid",(mode,))]
        def metric(arm):
            batch = [r for r in trials if (r["route"],r["swap"]) == arm]
            if not batch:
                raise ValueError("每个候选至少需要一章有胜负的真局，才可冻结并开始独立验证。")
            return sum(r["status"]=="won" for r in batch)/len(batch)
        winner = max(MODES[mode],key=metric)
        with self.db:
            self.db.execute("INSERT INTO models VALUES(?,?,?,?,?)",
                            (mode,*winner,now(),json.dumps([r["id"] for r in trials])))
        self.export()
        return winner

    def plan(self, blind, kind, context):
        self.require_host()
        r = self.current()
        if not r or blind not in range(3) or kind not in ("route","first"):
            raise ValueError("请先开始黑羽 N1 首章。")
        past = self.decisions(r["id"])
        if any(d["actual"] is None for d in past):
            raise ValueError("请先记录上一项的实际结果。")
        if any(d["blind"] > blind or (d["blind"] == blind and (d["kind"] == kind or
               (kind == "route" or d["actual"] == "skip"))) for d in past):
            raise ValueError("此关的决策已经记录、已跳过，或关卡顺序不符。")
        if kind == "route" and blind < 2 and context not in TAG_NAMES:
            raise ValueError("请选择游戏里实际显示的跳关标签。")
        if kind == "first" and not context.strip():
            raise ValueError("请填入可首换的无词条建筑名称／实例，或选择无候选。")
        advice = (route(r["route"], blind, context) if kind == "route" else
                  "swap" if r["swap"] == "first" and context not in ("无候选","已能离关") else "usual")
        with self.db:
            self.db.execute("INSERT INTO decisions(id,run,blind,kind,context,advice,created) VALUES(?,?,?,?,?,?,?)",
                            (uuid4().hex,r["id"],blind,kind,context,advice,now()))
        return self.decisions(r["id"])[-1]

    def pending(self):
        r = self.current()
        if r:
            return self.db.execute("SELECT * FROM decisions WHERE run=? AND actual IS NULL",(r["id"],)).fetchone()

    def confirm(self, actual, detail):
        self.require_host()
        d = self.pending()
        if not d or actual not in (("play","skip","unknown") if d["kind"] == "route" else ("swap","usual","unknown")):
            raise ValueError("实际动作与待核对的决策类型不符。")
        if (actual == "skip" and d["blind"] == 2) or (actual == "swap" and d["context"] == "无候选"):
            raise ValueError("这项选择与已登记的局面不符。")
        with self.db:
            self.db.execute("UPDATE decisions SET actual=?,detail=?,confirmed=? WHERE id=?",
                            (actual,detail.strip(),now(),d["id"]))

    def dispatch(self):
        self.require_host()
        if self.channel is None or not self.channel.is_dir():
            raise ValueError("请从目标游戏实例的 Anomaly 面板打开训练器，以连接该实例。")
        d = self.pending()
        if not d or d["ticket"] or d["advice"] not in ("swap","skip"):
            raise ValueError("只有尚未请求的跳关或单换建议可发送。")
        ticket = uuid4().hex
        with self.db:
            self.db.execute("UPDATE decisions SET ticket=? WHERE id=?", (ticket,d["id"]))
        try:
            queue_request(self.channel,ticket,d["advice"])
        except (OSError,ValueError):
            with self.db:
                self.db.execute("UPDATE decisions SET ticket=NULL WHERE id=?", (d["id"],))
            raise
        return ticket

    def finish(self, status, wallet=None):
        if status != "abandoned":
            self.require_host()
        r = self.current()
        if not r or status not in ("won","failed","abandoned"):
            raise ValueError("当前没有待结束的章节。")
        if status != "abandoned" and (self.pending() or not self.decisions(r["id"])):
            raise ValueError("请先登记并核对本章决策，或选择中止。")
        with self.db:
            self.db.execute("UPDATE runs SET status=?,wallet=?,ended=? WHERE id=?", (status,wallet,now(),r["id"]))
        return self.export()

    def export(self):
        records = []
        for row in self.db.execute("SELECT * FROM runs ORDER BY rowid"):
            model = self.model(row["mode"])
            split = "validation" if model and row["started"]>=model["frozen"] else "train"
            decisions = [dict(d) for d in self.decisions(row["id"])]
            for d in decisions:
                if d["ticket"]:
                    channel = self.folder/"hosts"/row["host"] if row["host"] != "manual" else self.folder
                    path = channel / (d["ticket"]+".json")
                    if path.exists():
                        d["anomaly_ui_receipt"] = json.loads(path.read_bytes())
                    catalog = channel / (d["ticket"]+".catalog.json")
                    if catalog.exists():
                        d["anomaly_ui_catalog"] = catalog.relative_to(self.folder).as_posix()
            records.append(dict(**dict(row), split=split, decisions=decisions))
        groups = {}
        for r in records:
            k = "/".join([r["mode"],r["split"],r["route"],r["swap"]])
            g = groups.setdefault(k,dict(assigned=0,won=0,failed=0,abandoned=0,open=0,decisions=0,matched=0,
                                         wallet_count=0,wallet_sum=0))
            g["assigned"] += 1
            g[r["status"]] += 1
            if r["status"] in ("won","failed") and r["wallet"] is not None:
                g["wallet_sum"] += r["wallet"]; g["wallet_count"] += 1
            for d in r["decisions"]:
                if d["actual"] in ("play","skip","usual","swap"):
                    g["decisions"] += 1
                    g["matched"] += d["actual"] == d["advice"]
        for g in groups.values():
            complete = g["won"]+g["failed"]
            g["win_rate"] = g["won"]/complete if complete else None
            g["mean_wallet"] = g["wallet_sum"]/g["wallet_count"] if g["wallet_count"] else None
        path = self.folder / "live-report.json"
        models = [dict(**{k:m[k] for k in ("mode","route","swap","frozen")},training_ids=json.loads(m["training"]))
                  for m in self.db.execute("SELECT * FROM models")]
        write_json(path,dict(source="human_observed_game", scope="黑羽 N1 第一章", models=models,
                             groups=groups, chapters=records))
        return path
