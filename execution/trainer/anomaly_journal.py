"""Export Anomaly's on-disk structured events. No process or network access."""
import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time


PLUGIN = "b1ank.city-paver"
BRIDGE = "research.balatro-training"
from runtime_paths import ANOMALY_ROOT

DEFAULT_LOGS = ANOMALY_ROOT / "Anomaly/logs"
PAIR = re.compile(r"(?:^| )([A-Za-z][A-Za-z0-9]*)=")


def fields(text):
    matches = list(PAIR.finditer(text))
    return {m[1]: text[m.end():matches[n+1].start() if n+1 < len(matches) else len(text)]
            for n, m in enumerate(matches)}


def parse(line):
    try:
        event = json.loads(line)
    except (ValueError, UnicodeError):
        return None
    if not isinstance(event, dict):
        return None
    pid, msg = event.get("plugin_id"), event.get("message")
    if not isinstance(msg, str):
        return None
    if pid == PLUGIN and msg.startswith("CityPaver"):
        head, _, tail = msg.partition(":")
        name = head.removeprefix("CityPaver").strip() or "lifecycle"
        data = fields(tail.strip())
        source = "citypaver_diagnostic"
    elif pid == BRIDGE:
        name, data, source = "bridge", {}, "anomaly_training_bridge"
    elif event.get("event_id") == "plugin.manager" and (
        "b1ank.city-paver" in msg or "research.balatro-training" in msg or "enablement config applied" in msg
    ):
        name, data, source = "enablement", {}, "anomaly_host"
    else:
        return None
    session, sequence = event.get("session_id"), event.get("sequence")
    if not isinstance(session, str) or not session or type(sequence) is not int:
        return None
    return dict(session=session, sequence=sequence, timestamp=event.get("timestamp"),
                plugin_generation=event.get("plugin_generation"), source=source, event=name,
                fields=data, message=msg)


def capture(logs, db):
    # Runtime may copy the same JSON record between its mixed .log and .jsonl.
    # Session+sequence identifies the host record. Conflicting content stays visible.
    paths = sorted(p for p in logs.glob("anomaly-runtime*") if p.is_file()
                   and (".jsonl" in p.name or ".log" in p.name))
    if not paths:
        raise FileNotFoundError(f"No Anomaly runtime logs in {logs}")
    added = 0
    with db:
        for path in paths:
            with path.open("rb") as stream:
                stat = path.stat()
                ident = str(stat.st_ino)
                prior = db.execute("select ident, pos, prefix from cursor where path=?", (str(path),)).fetchone()
                # The fixed prefix of an already consumed record also detects in-place rewrites.
                pos = 0
                if prior and prior[0] == ident and prior[1] <= stat.st_size:
                    if hashlib.sha256(stream.read(min(256, prior[1]))).hexdigest() == prior[2]:
                        pos = prior[1]
                stream.seek(pos)
                while raw := stream.readline():
                    if not raw.endswith(b"\n"):
                        break
                    pos = stream.tell()
                    item = parse(raw)
                    if item is None:
                        continue
                    payload = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
                    changed = db.execute("insert or ignore into event values(?,?,?)",
                                         (item["session"], item["sequence"], payload)).rowcount
                    added += changed
                stream.seek(0)
                prefix = hashlib.sha256(stream.read(min(256, pos))).hexdigest()
                db.execute("insert or replace into cursor values(?,?,?,?)", (str(path), ident, pos, prefix))
    return added


def export(db, output):
    counts = Counter()
    temp = output / "events.jsonl.tmp"
    checkpoints = output / "checkpoints.jsonl.tmp"
    ui = output / "ui-catalogs.jsonl.tmp"
    pending = {}
    with temp.open("w", encoding="utf-8", newline="\n") as written, checkpoints.open("w", encoding="utf-8", newline="\n") as partial:
        with ui.open("w", encoding="utf-8", newline="\n") as catalogs:
            for (payload,) in db.execute("select payload from event order by session, seq, payload"):
                item = json.loads(payload)
                counts[item["event"]] += 1
                written.write(payload + "\n")
                draft = checkpoint(item)
                if draft:
                    partial.write(json.dumps(draft, ensure_ascii=False, separators=(",", ":"))+"\n")
                catalog = ui_catalog(item, pending)
                if catalog:
                    catalogs.write(json.dumps(catalog, ensure_ascii=False)+"\n")
    temp.replace(output / "events.jsonl")
    checkpoints.replace(output / "checkpoints.jsonl")
    ui.replace(output / "ui-catalogs.jsonl")
    return counts


def ui_catalog(item, pending):
    if item["source"] != "anomaly_training_bridge":
        return None
    match = re.fullmatch(r"ui (\d+) (.+)", item["message"])
    if not match:
        return None
    seq, body = match.groups()
    key = (item["session"], item["plugin_generation"], seq)
    if begin := re.fullmatch(r"begin (\d+) (complete|truncated)", body):
        pending[key] = dict(session=key[0], plugin_generation=key[1], catalog_sequence=int(seq),
                            expected=int(begin[1]), truncated=begin[2]=="truncated",
                            first_sequence=item["sequence"], controls=[])
    elif key in pending:
        group = pending[key]
        if body == "end":
            del pending[key]
            group.update(last_sequence=item["sequence"], observed_at=item["timestamp"],
                         complete=len(group["controls"])==group["expected"] and not group["truncated"])
            return group
        try:
            record = json.loads(body)
        except ValueError:
            record = None
        if isinstance(record, dict) and {"window","owner","name","text","category"} <= record.keys():
            group["controls"].append(record)
    return None


def checkpoint(event):
    labels = {"request", "snapshot ready", "start", "settlement", "settlement step", "shop", "hand action", "owned"}
    if event["event"] not in labels or event["source"] != "citypaver_diagnostic":
        return None
    f = event["fields"]
    ref = f'anomaly-log://{event["session"]}/{event["sequence"]}'
    unknown = dict(quality="unknown", evidence=[], reason="not_bound_in_this_event")
    state = dict(version="1.0", kind="state", observed_at=event["timestamp"], run_id=None, blind_id=None,
                 game_build=None, revision=None, phase="Unknown", capabilities=[], evidence=[ref])
    state.update({name: dict(unknown) for name in ("hand","board","rack","shop","score","preview")})
    if f.get("revision", "").isdecimal():
        state["revision"] = int(f["revision"])
    facts = {k: f[k] for k in ("stage","phase","hand","discards","plays","money","cards","strategies",
                               "chips","mult","total","score","steps","source","op","value","capacity",
                               "traffic","congestedTraffic","card","id","selected","held") if k in f}
    if score := re.fullmatch(r"(\d+)/(\d+)", f.get("total", f.get("score",""))):
        facts.update(booked=int(score[1]), target=int(score[2]))
        if f.get("plays","").isdecimal() and facts["target"] > 0:
            state["score"]=dict(quality="verified", evidence=[ref],
                                value=dict(booked=facts["booked"],target=facts["target"],plays_left=int(f["plays"])))
    cards = dict.fromkeys(("hand","board","rack","shop"))
    if event["event"]=="hand action" and f.get("card") and re.fullmatch(r"\d+:\d+:\d+:\d+",f.get("id","")):
        cards["hand"] = [dict(row_id=f["card"], instance_id=f["id"], identity_status="candidate",
                              binding_status="unverified", evidence=[ref], raw=f)]
    return dict(state=None, analysis_state=state, card_observations=cards,
                source_session=event["session"], source_event=event["event"], evidence=[ref],
                observed_facts=facts, issues=["incomplete_native_diagnostic"],
                policy_origin="third_party_diagnostic", training_reward=None)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--logs", type=Path, default=DEFAULT_LOGS)
    cli.add_argument("--out", required=True, type=Path)
    cli.add_argument("--follow", action="store_true")
    args = cli.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(args.out / "journal.sqlite", timeout=15)) as db:
        db.executescript("""
            create table if not exists event(session text, seq integer, payload text, primary key(session,seq,payload));
            create table if not exists cursor(path text primary key, ident text, pos integer, prefix text);
        """)
        if db.execute("pragma user_version").fetchone()[0] == 0:
            db.executescript("delete from cursor; pragma user_version=1;")
        while True:
            added = capture(args.logs, db)
            if added or not args.follow or not (args.out / "events.jsonl").exists():
                counts = export(db, args.out)
                conflicts, = db.execute("select count(*) from (select 1 from event group by session,seq having count(*)>1)").fetchone()
                print(json.dumps(dict(records=sum(counts.values()), added=added, conflicting_keys=conflicts,
                                      requests=counts["request"], receipts=counts["receipt"],
                                      settlements=counts["settlement"], steps=counts["settlement step"])), flush=True)
            if not args.follow:
                break
            time.sleep(1)


if __name__ == "__main__":
    main()
