"""Build a portable settlement corpus from timestamped collector exports."""
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile
import argparse
import gzip
import json


def select(obj, keys):
    return {k: obj[k] for k in keys.split() if k in obj}


def card(row):
    return select(row, "CardID InstanceID AttachEffects HandEntryType bRecalledThisRound bPlacementRotated UpgradeLevel BlindUpgradeLevel PermanentCapacityBonus PermanentConversionRateBonus PermanentChipsBonus PermanentMultBonus BlindCleanseCapacityBonus BlindCleansedBossDebuffs ReferenceBuyPrice")


def project_rack(s):
    detail = s.get("JokersDetail")
    if not isinstance(detail, list):
        return None
    cards = [dict(card(row["Card"]), **select(row, "SlotIndex PendingMultBonus PermanentMultBonus PendingChipsBonus PermanentChipsBonus PendingXMultBonus PermanentXMultBonus BlindXMultBonus bBlindInvestmentActive")) for row in detail]
    summary = s.get("Jokers")
    if isinstance(summary, list) and len(summary) > len(cards):
        known = {c["InstanceID"]: c for c in cards}
        for row in summary:
            if row["id"] not in known:
                cards.append(dict(CardID=row["card"], InstanceID=row["id"], SlotIndex=row["SlotIndex"], missing_detail=True))
        cards.sort(key=lambda c: c["SlotIndex"])
    boss = s.get("Boss") or {}
    if s.get("CurrentBlindType")==2 and boss.get("BossID")=="LicenseInspection":
        for c in cards:
            if c["InstanceID"]==boss.get("SealedJokerID"):
                c["boss_sealed"] = True
    return cards


class RackHistory:
    """Estimate missing rack fields from earlier reads of the same instance in one run."""

    def __init__(self):
        self.scope = None
        self.revision = -1
        self.seen = {}

    def read(self, artifact, run):
        s = artifact["state"]
        scope = (run, artifact["host"], artifact.get("candidate_index"), artifact.get("candidate_serial"))
        if scope != self.scope or s["revision"] < self.revision:
            self.seen.clear()
        self.scope, self.revision = scope, s["revision"]
        blind = ((s.get("BlindPreview") or {}).get("Act"), s.get("CurrentFloor"), s.get("CurrentBlindType"))
        rack = project_rack(s)
        for c in rack or []:
            uid = c["InstanceID"]
            if not c.get("missing_detail"):
                self.seen[uid] = (self.revision, blind, c)
                continue
            prior = self.seen.get(uid)
            if not prior or prior[2]["CardID"].casefold() != c["CardID"].casefold():
                continue
            revision, old_blind, known = prior
            fields = "AttachEffects ReferenceBuyPrice PermanentChipsBonus PermanentMultBonus PermanentXMultBonus"
            if old_blind == blind:
                fields += " PendingChipsBonus PendingMultBonus PendingXMultBonus BlindXMultBonus bBlindInvestmentActive"
            c.update(select(known, fields), last_detail_revision=revision)
        return rack


def project(s):
    grid = s.get("GridBuildingsDetail")
    hand = s.get("HandCardsDetail")
    boss = (s.get("Boss") or {}) if s.get("CurrentBlindType")==2 else {}
    theme = boss.get("DebtTheme")
    types = ("Dining","Entertainment","Consumption","Nature","Transport","Special")
    boss_fields = {}
    if boss.get("BossID")=="SectorDebt" and type(theme) is int and 0<=theme<len(types):
        boss_fields["debt_theme"] = types[theme]
    if boss.get("BossID")=="LicenseInspection":
        boss_fields.update(select(boss,"SealedJokerID"))
    return {
        **boss_fields,
        **select(s, "CurrentBlindType CurrentFloor CurrentBlindScore BlindTargetScore CurrentPhase PlaysLeft DiscardsLeft Money Plots AvailableCells"),
        **select(s.get("BlindActions") or {}, "DiscardActions PlacedBuildings DemolishedNonTrafficCells EffectCardsUsedSinceSettlement"),
        **({"permanent":[card(c) for c in s["PermanentDeckDetail"]]} if isinstance(s.get("PermanentDeckDetail"),list) else {}),
        "boss": (s.get("BlindPreview") or {}).get("BossID") if s.get("CurrentBlindType") == 2 else None,
        "settlements": (s.get("BlindActions") or {}).get("Settlements"),
        "buildings": [dict(card(row["Building"]), **select(row, "GridX GridY OwnFlow PlacementOrder SettlementCountThisRound BlockedSettlementsRemaining bGlassDestroyed bRecallLockedByEffect SettlementConversionRateBonus RoundMultBonus SettlementRoundsOnBoard PendingChips PendingMult")) for row in grid] if isinstance(grid,list) else None,
        "rack": project_rack(s),
        "hand": [card(row) for row in hand] if isinstance(hand,list) else None,
        "draw": [card(row) for row in reversed(s["DrawPileDetail"])] if isinstance(s.get("DrawPileDetail"),list) else None,
        "coupons": s.get("OwnedCoupons"),
        "deck_ids": [row["InstanceID"] for row in s.get("PermanentDeckDetail") or [] if row.get("InstanceID")],
    }


def same_blind(b, a):
    return all(b.get(k) == a.get(k) and b.get(k) is not None for k in ("CurrentFloor","CurrentBlindType","BlindTargetScore"))


def attach_commercial_history(rows,logs):
    """Count earlier, attributed commercial credits, up to (excluding) each decision."""
    starts={(r["host"],r["before_ticket"]):r for r in rows if "before" in r}
    for log in logs:
        pending={}
        dispatched=set()
        progress={}
        for line in log.open("rb"):
            try:
                event=json.loads(line)
            except (ValueError,UnicodeError):
                progress.clear()
                continue
            kind,t=event.get("event"),event.get("ticket")
            obs=event.get("observation")
            if obs and not (obs.get("identity",{}).get("component_ref") and isinstance(obs.get("board"),dict)):
                progress.clear()
                continue
            if kind=="dispatch_started":
                dispatched.add(t)
            if kind=="decision" and obs:
                act=(event.get("policy") or {}).get("action") or {}
                i=obs["identity"]
                if act.get("observation_ticket")!=i["ticket"] or act.get("expected_revision")!=i["revision"]:
                    continue
                pending[t]=(obs,act["op"])
                scope=(i["host"],tuple(i["component_ref"]))
                row=starts.get((i["host"],i["ticket"]))
                if row and scope in progress and progress[scope][0]==i["revision"]:
                    row["before"]["commercial_income"]=progress[scope][1]
            if kind!="outcome" or not obs or t not in pending or t not in dispatched:
                continue
            before,op=pending.pop(t)
            a,b=before["identity"],obs["identity"]
            scope=(a["host"],tuple(a["component_ref"]))
            if scope!=(b["host"],tuple(b["component_ref"])) or b["phase"]!=2 or b["revision"]<=a["revision"]:
                progress.pop(scope,None)
                continue
            if op=="start":
                progress[scope]=(b["revision"],0)
                continue
            if progress.get(scope,(None,))[0]!=a["revision"]:
                continue
            old=before["board"]
            if type(old.get("money")) is not int or type(obs["board"].get("money")) is not int:
                progress.pop(scope,None)
                continue
            delta=obs["board"]["money"]-old["money"]
            credit=0
            if op=="discard" and (before["level"].get("boss") or {}).get("id")!="DisposalFee":
                credit=sum(c["card"]=="StreetShop" for c in old["buildings"])
                if credit!=delta:
                    progress.pop(scope,None)
                    continue
            elif op=="settle":
                row=starts.get((a["host"],a["ticket"]))
                if not row or row["after_ticket"]!=b["ticket"]:
                    progress.pop(scope,None)
                    continue
                wallet=old["money"]
                for step in row["actual"]["steps"]:
                    updated=step.get("RunningMoney")
                    if updated==wallet:
                        continue
                    idx=step.get("HighlightBuildingIdx",-1)
                    if (type(updated) is not int or updated<wallet or not 0<=idx<len(old["buildings"])
                            or step["SourceID"].casefold()!=old["buildings"][idx]["card"].casefold()):
                        wallet=None
                        break
                    if old["buildings"][idx].get("building_type")=="Consumption":
                        credit+=updated-wallet
                    wallet=updated
                if wallet!=obs["board"]["money"]:
                    progress.pop(scope,None)
                    continue
            elif delta!=0 or op not in ("place","play","flow","move_building","discard"):
                progress.pop(scope,None)
                continue
            progress[scope]=(b["revision"],progress[scope][1]+credit)


def history_inventory(root, sessions):
    """Index older formats separately; run IDs and accounting scopes differ."""
    out = {}
    for folder in (root/"BalatroLike-Agent", root/"work/nte-board-live-check",
                   root/"CityPaver-RE/training/capture", sessions/"hosts"):
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.jsonl")):
            out_path = str(path.relative_to(root)) if path.is_relative_to(root) else str(path.relative_to(sessions))
            kinds = Counter()
            for line in path.open("rb"):
                if not line.strip():
                    continue
                try:
                    row=json.loads(line)
                except ValueError:
                    kinds["unparsed"]+=1
                    continue
                kind=row.get("event") or row.get("type") or row.get("task") or "data"
                kinds[kind if isinstance(kind,str) else "data"]+=1
            out[out_path]=dict(kinds)
    return out


def build(sessions, archives, history_root=None):
    counts, invalid, log_stats = Counter(), [], {}
    by_ticket, by_result, links = {}, {}, []
    chronological = defaultdict(list)

    def ingest(art, origin):
        state = art.get("state") or {}
        ticket, host = art.get("ticket"), art.get("host")
        if not (ticket and host and art.get("status") in ("ok","empty_hand") and type(state.get("revision")) is int):
            counts["unusable_observations"] += 1
            return
        key = host, ticket
        if key in by_ticket:
            counts["duplicate_observations"] += 1
            return
        rid = (state.get("LastResult") or {}).get("ResultID")
        scope = host, art.get("candidate_index"), art.get("candidate_serial")
        item = dict(before=project(state), revision=state["revision"], ticket=ticket, host=host,
                    at=art["at_ms"], scope=scope, result=rid, origin=origin)
        by_ticket[key] = item
        chronological[scope].append(item)
        if not rid or not rid.replace("-", "").strip("0"):
            return
        raw = state["LastResult"]
        if not isinstance(raw.get("Steps"), list) or type(raw.get("score")) is not int:
            counts["incomplete_result_records"] += 1
            return
        rk = host, rid
        record = by_result.get(rk)
        if record is None:
            result = select(raw,"Chips Mult score BlindScoreBefore BlindScoreAfter SettlementCapacity SettlementTraffic CongestedTraffic")
            result["steps"] = [select(step,"StepIndex Op SourceID Value RunningChips RunningMult RunningScore RunningMoney bIsCongestion HighlightBuildingIdx HighlightJokerSlot") for step in raw["Steps"]]
            result["building_display"] = [dict(card=g.get("Building",{}).get("CardID"),id=g.get("Building",{}).get("InstanceID"),
                effects=g.get("Building",{}).get("AttachEffects"),
                **select(g.get("SettlementDisplay") or {}, "bHasSnapshot bOverloaded CarriedFlow Capacity ConversionRate"))
                for g in raw.get("SettlementBuildings") or []]
            by_result[rk] = dict(result_id=rid,host=host,first_seen=item["at"],actual=result,post_ticket=ticket,post_origin=origin)
        elif (raw["score"],raw.get("BlindScoreBefore"),raw.get("BlindScoreAfter")) != tuple(record["actual"].get(k) for k in ("score","BlindScoreBefore","BlindScoreAfter")):
            raise ValueError(f"conflicting settlement {rk}")
        elif item["at"] < record["first_seen"]:
            record.update(first_seen=item["at"],post_ticket=ticket,post_origin=origin)

    def parse_art(data, path):
        try:
            art = json.loads(data)
        except (ValueError, UnicodeError) as exc:
            invalid.append([str(path), str(exc)])
            return
        if isinstance(art, dict):
            ingest(art, str(path))

    seen_logs = set()
    def read_log(lines, name):
        if name in seen_logs:
            return
        seen_logs.add(name)
        decisions, dispatch, stats = {}, set(), Counter()
        for n, line in enumerate(lines, 1):
            try:
                e = json.loads(line)
            except ValueError as exc:
                invalid.append([f"{name}:{n}",str(exc)])
                continue
            event = e.get("event")
            stats[event] += 1
            if event == "human_observation":
                ingest(e["artifact"],f"{name}:{n}")
            elif event == "decision" and ((e.get("policy") or {}).get("action") or {}).get("op") == "settle":
                decisions[e["ticket"]] = e["observation"]["identity"]
            elif event == "dispatch_started" and e.get("op") == "settle":
                dispatch.add(e["ticket"])
            elif event == "outcome" and e["ticket"] in decisions and e["ticket"] in dispatch and e.get("observation"):
                b, a = decisions[e["ticket"]], e["observation"]["identity"]
                if b["host"] == a["host"]:
                    links.append((b["host"], b["ticket"], a["ticket"], e["ticket"], name))
        log_stats[name] = stats

    for f in sorted((sessions/"n10").glob("*.jsonl")):
        with f.open("rb") as stream:
            read_log(stream, f.name)
    for f in sorted((sessions/"hosts").glob("*/hand/" + "?"*32 + ".json")):
        counts["host_files"] += 1
        parse_art(f.read_bytes(), f.relative_to(sessions))
    for path in sorted(archives):
        counts["archives"] += 1
        with ZipFile(path) as z:
            for name in z.namelist():
                entry = Path(name)
                if entry.suffix == ".jsonl" and entry.parent.name == "logs":
                    if entry.name not in seen_logs:
                        with z.open(name) as stream:
                            read_log(stream, entry.name)
                elif entry.suffix == ".json" and (entry.parent.name == "human" or
                        entry.parent.name == "hand" and len(entry.stem) == 32):
                    parse_art(z.read(name), path.name+"/"+name)

    def pair(b, a, source, action_ticket=None):
        if not b or not a or not a["result"] or b["result"] == a["result"] or b["scope"] != a["scope"]:
            return
        row = by_result.get((a["host"],a["result"]))
        if not row or "before" in row or b["at"] > a["at"] or b["revision"] >= a["revision"]:
            return
        pre, post, actual = b["before"], a["before"], row["actual"]
        if (pre["CurrentPhase"] != 2 or not same_blind(pre, post)
                or pre["CurrentBlindScore"] != actual.get("BlindScoreBefore")
                or post["CurrentBlindScore"] != actual.get("BlindScoreAfter")
                or type(pre["settlements"]) is not int or post["settlements"] != pre["settlements"] + 1):
            return
        row.update(before=pre, before_ticket=b["ticket"], after_ticket=a["ticket"],
                   before_revision=b["revision"], after_revision=a["revision"], pair_source=source,
                   action_ticket=action_ticket, observed_post={
                       **select(post,"CurrentPhase CurrentBlindScore PlaysLeft Money"),
                       "hand_ids":[c.get("InstanceID") for c in post["hand"]] if post["hand"] is not None else None,
                       "draw_ids":[c.get("InstanceID") for c in post["draw"]] if post["draw"] is not None else None,
                       "board_flows":{c["InstanceID"]:c["OwnFlow"] for c in post["buildings"]} if post["buildings"] is not None else None})

    for host, b, a, ticket, name in links:
        pair(by_ticket.get((host,b)), by_ticket.get((host,a)), name, ticket)
    for entries in chronological.values():
        entries.sort(key=lambda v:(v["at"],v["revision"]))
        for b,a in zip(entries, entries[1:]):
            if a["revision"] == b["revision"]+1:
                pair(b,a,"adjacent_observations")
    rows = sorted(by_result.values(), key=lambda r:(r["first_seen"],r["result_id"]))
    attach_commercial_history(rows,sorted((sessions/"n10").glob("*.jsonl")))
    auxiliary = {}
    for root in (sessions/"native-training", sessions.parent/"capture"):
        for f in sorted(root.glob("*.jsonl")):
            with f.open("rb") as stream:
                auxiliary[f.parent.name+"/"+f.name] = sum(1 for line in stream if line.strip())
    runtime = sessions.parents[2]/"Anomaly"/"logs"/"anomaly-runtime.jsonl"
    if runtime.is_file():
        events = Counter()
        with runtime.open("rb") as stream:
            for line in stream:
                try:
                    events[json.loads(line).get("event_id")] += 1
                except ValueError:
                    events["unparsed"] += 1
        auxiliary["anomaly-runtime.jsonl"] = dict(events)
    return rows, dict(counts=counts, logs=log_stats, archives=[str(p) for p in sorted(archives)],
                      historical_logs=history_inventory(history_root,sessions) if history_root else {},
                      auxiliary=auxiliary, invalid_files=invalid, distinct_tickets=len(by_ticket),
                      scoped_settle_actions=len(links), unique_results=len(rows), paired=sum("before" in r for r in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sessions",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--archives",type=Path,nargs="*",default=[])
    parser.add_argument("--history-root",type=Path,help="workspace containing older bridges and captured sessions")
    args = parser.parse_args()
    rows, inventory = build(args.sessions, [p for root in args.archives for p in root.glob("*.zip") if not p.name.startswith("黑羽结算模拟环境")],
                            args.history_root.resolve() if args.history_root else None)
    args.output.mkdir(parents=True,exist_ok=True)
    with gzip.open(args.output/"cases.jsonl.gz","wt",encoding="utf8") as f:
        for row in rows:
            f.write(json.dumps(row,ensure_ascii=False,separators=(",",":"))+"\n")
    (args.output/"inventory.json").write_text(json.dumps(inventory,ensure_ascii=False,indent=2),encoding="utf8")
    print({k:inventory[k] for k in ("distinct_tickets","scoped_settle_actions","unique_results","paired")})


if __name__ == "__main__":
    main()
