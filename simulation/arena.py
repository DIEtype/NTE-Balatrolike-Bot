"""Black-box runner, compiled into the challenge folder before handoff."""
import argparse
from collections import Counter
from gzip import open as gzopen
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter

KIT = Path(__file__).resolve().parent
TRAINING = KIT.parent
sys.path[:0] = [str(TRAINING / "execution/trainer"), str(KIT / "simulator"), str(KIT / "simulator/model")]
from constrained_policy import permitted_actions
from joker_readings import publish_joker_readings
from policy_bridge import Runner, decide, host, Tables
from policy_bridge_state import restore_legacy_plot_context
from card_campaign import CardCampaign


def read(name):
    return json.loads((KIT / name).read_bytes())


def writer(path):
    return Path(path).open("w", encoding="utf-8") if path else None


def emit(row, file):
    line = json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if file:
        file.write(line + "\n")
    else:
        print(line, flush=True)


def get_runner(label):
    runner = Runner(Path(label), KIT / "simulator")
    if not runner.constrained_draw:
        raise ValueError("策略缺少约定的 TRAINER_PROFILE")
    return runner, True


def observation(env):
    state = env.observe()
    for key in ("queued_packs", "boss_history", "phantom_candidate_ids"):
        state.pop(key, None)
    state["target"] = env.target()
    if state["phase"] == "play":
        board = state["board"]
        draw = board.pop("draw")
        board["draw_sequence"] = [{"card": c["CardID"], "id": c["InstanceID"]} for c in draw]
        board["draw_count"] = len(draw)
    elif state["phase"] == "reward" and state["board"]:
        state["board"].pop("draw", None)
    else:
        state["board"] = None
    publish_joker_readings(state)
    return state


def record_billion_stage(stages, level, score, action):
    if score >= 1_100_000_000:
        entry = stages.setdefault(level, {"first_action": action, "peak": score})
        entry["peak"] = max(entry["peak"], score)


def report_opening(file, seed, n, level, before, after, chosen, points):
    op = chosen[0]
    if level > 12 or op not in ("skip", "start", "buy_card", "buy_pack", "buy_coupon", "reroll",
                                "sell_joker", "pack_take", "select_theme", "skip_shop", "finish", "settle"):
        return
    shop, pack = before.get("shop") or {}, before.get("pack") or {}
    group = {"buy_card":shop.get("offers"), "buy_pack":shop.get("packs"), "buy_coupon":shop.get("coupons"),
             "sell_joker":before.get("rack"), "pack_take":pack.get("candidates")}.get(op)
    item = next((c["card"] for c in group or () if c.get("id") == chosen[1]), None)
    growth = ("PermanentChipsBonus", "PermanentMultBonus", "PermanentXMultBonus")
    rack = [{k:c[k] for k in ("card","id",*growth) if k in c} for c in after["rack"]]
    board = after.get("board") or {}
    emit(dict(seed=seed, action=n, stage=level, phase=before["phase"], choice=chosen, item=item,
              cash_before=before["cash"], cash_after=after["cash"], rack_after=rack,
              deck_size=len(after["deck"]), settlement=points, blind_score=board.get("CurrentBlindScore"),
              blind_target=board.get("BlindTargetScore")), file)


def run_game(args, seed, trace, opening=None):
    runner, limited = get_runner(args.policy)
    env = CardCampaign(seed=seed)
    timing = read("timings.json")
    counts, first = Counter(), {}
    billion_stages = {}
    elapsed = estimated = maximum = single = completed = 0
    cost24 = None
    digest = sha256()
    end = "action_limit"
    for n in range(1, args.max_actions + 1):
        s = observation(env)
        phase = s["phase"]
        level = (s["act"] - 1) * 3 + s["blind"] + 1
        if level > args.max_stage:
            end = "stage_limit"
            break
        legal = [tuple(a) for a in env.legal_actions(include_multi=False)]
        if limited:
            legal = list(permitted_actions(s, legal))
        start = perf_counter()
        automatic = limited and s["phase"] == "pack" and legal == [("pack_skip",)]
        chosen = ("pack_skip",) if automatic else tuple(runner.choose(s, list(legal)))
        elapsed += perf_counter() - start
        if chosen not in legal:
            many = chosen[:1] == ("discard",) and len(chosen) > 2
            if not (many and len(set(chosen[1:])) == len(chosen)-1 and all(("discard", x) in legal for x in chosen[1:])):
                raise ValueError(f"seed={seed} stage={level} action={n} 非法动作 {chosen}")
        before = env.s
        after, points, done, _ = env.step(chosen)
        if opening:
            report_opening(opening, seed, n, level, before, after, chosen, points)
        op = chosen[0]
        counts[op] += 1
        estimated += timing["median_ms"].get(op, timing["fallback_ms"])
        board = after.get("board") or {}
        score = board.get("CurrentBlindScore", 0)
        maximum = max(maximum, score)
        if op == "settle":
            single = max(single, points)
            record_billion_stage(billion_stages, level, score, n)
            for threshold in (100_000_000, 1_100_000_000):
                if score >= threshold and threshold not in first:
                    first[threshold] = dict(stage=level, action=n, score=score, settlement=points)
        if phase == "play" and after["phase"] == "reward":
            completed = max(completed, level)
            if level == 24:
                cost24 = dict(actions=n, estimated_ms=estimated, decision_ms=round(elapsed*1000))
        record = [seed,n,level,chosen,points,score,after["phase"]]
        digest.update(json.dumps(record, separators=(",", ":")).encode()+b"\n")
        if trace:
            emit(record, trace)
        if done:
            end = after["phase"]
            break
    return dict(policy=args.policy, seed=seed, completed_stage=completed, passed24=cost24 is not None,
                cost24=cost24, peak_blind=maximum, peak_settlement=single, career_score=env.s.get("total_score"),
                milestones=first, hit_1_1b=bool(billion_stages), stages_1_1b=len(billion_stages),
                billion_stages=billion_stages, actions=sum(counts.values()), by_action=counts, estimated_ms=estimated,
                decision_ms=round(elapsed*1000), digest=digest.hexdigest(), end=end)


def accept(args):
    runner, _ = get_runner(str(args.path.resolve()))
    tables = Tables()
    counts = Counter()
    out = writer(args.output)
    with gzopen(args.frames, "rt", encoding="utf-8") as frames:
        for line in frames:
            frame = json.loads(line)
            a, ctx = frame["artifact"], frame["context"]
            v = host.policy_view(a, tables, False, declared=True)
            if "geometry_known" not in ctx.get("board", {}):
                restore_legacy_plot_context(a, v)
            for key in ("can_target_effect", "can_buy_high_value_plot"):
                v[key] = ctx.get(key, False)
            v["board"].update(ctx.get("board", {}))
            v["pack"].update(ctx.get("pack", {}))
            v["capabilities"] = list(ctx.get("capabilities", v["capabilities"]))
            row = decide(runner, a, v)
            q, ident = row.get("action") or {}, v["identity"]
            ok = (row.get("status") == "ready" and q.get("expected_host") == ident["host"]
                  and q.get("expected_revision") == ident["revision"] and q.get("observation_ticket") == ident["ticket"]
                  and isinstance(q.get("arguments"), list) and q.get("op") not in ("buy_plain_plot","buy_high_value_plot"))
            if a["state"].get("bPendingPhantomPack") and ident["phase"] == 4:
                ok = ok and q.get("op") == "pack_skip" and q.get("forfeit_phantom") == a["state"]["PendingPackID"]
            counts["ready" if ok else "failed"] += 1
            if out or not ok:
                emit(row, out)
    if out:
        out.close()
    emit(dict(mode="accept", policy=runner.path.name, frames=sum(counts.values()), counts=counts), None)
    return int(not counts["ready"] or bool(counts["failed"]))


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="mode", required=True)
    run = commands.add_parser("run")
    run.add_argument("--policy", default=str(KIT / "candidate/v108.py"))
    group = run.add_mutually_exclusive_group(required=True)
    group.add_argument("--seed", type=int)
    group.add_argument("--seeds", choices=("train","validation","extra"))
    run.add_argument("--max-stage", type=int, default=60)
    run.add_argument("--max-actions", type=int, default=5000)
    run.add_argument("--trace")
    run.add_argument("--opening", help="write observed purchases, cash and permanent growth through stage 12")
    run.add_argument("--output")
    check = commands.add_parser("accept")
    check.add_argument("path", type=Path, nargs="?", default=KIT / "candidate/v108.py")
    check.add_argument("--frames", type=Path, required=True, help="读取本机保存的 gzip JSONL 观测帧")
    check.add_argument("--output")
    args = parser.parse_args()
    if args.mode == "accept":
        return accept(args)
    if args.max_stage < 1 or args.max_actions < 1:
        parser.error("关数及动作上限必须为正")
    trace, result, opening = writer(args.trace), writer(args.output), writer(args.opening)
    failed = False
    for seed in ([args.seed] if args.seed is not None else read("seeds.json")[args.seeds]):
        try:
            row = run_game(args, seed, trace, opening)
        except Exception as exc:
            row = dict(seed=seed, policy=args.policy, error=f"{type(exc).__name__}: {exc}")
            failed = True
        emit(row, result)
        if result:
            result.flush()
    for file in (trace, result, opening):
        if file:
            file.close()
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
