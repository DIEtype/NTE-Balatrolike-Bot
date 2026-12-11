"""Run a simulation-trained policy against recorded or current trainer observations."""
import argparse
import glob
import importlib.util
import json
import os
import runpy
import subprocess
import sys
from collections import Counter
from copy import deepcopy
from itertools import count
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

import n10_run as host
from joker_readings import JOKER_READINGS_VERSION, publish_joker_readings
from constrained_policy import PROFILE, permitted_actions
from policy_bridge_packs import bind_pack, dispatch, outcome
from policy_bridge_state import Unavailable, player_state, restore_legacy_plot_context, translate
from policy_thoughts import DecisionReader
from runtime_paths import ROOT, SESSIONS, citypaver_installed, visual_helper_ready
from scene_view import Tables
from strategy_contract import action_request

HERE = Path(__file__).resolve().parent
SHARED = ROOT / "simulation/simulator"

# citypaver_installed() reads the manifest, but a disabled or stale plugin still
# answers "provider_missing" once. Remember that for the rest of this process so
# a traffic action can never be proposed twice when no route exists.
_traffic_provider_missing = False


def traffic_route_ready():
    return citypaver_installed() and not _traffic_provider_missing


def optional_routes(view):
    """Which optional execution routes this host can really carry out.

    The screenshot helper is never required for ordinary play. Its capability
    is advertised only when the directory resolves, so the policy's legal
    action set cannot contain an action that would end the whole round.
    Replayed frames keep the action space they were recorded with.
    """
    if view.get("live_optional_routes") is not True:
        return True, True
    return visual_helper_ready(), traffic_route_ready()


def add_optional_capabilities(view):
    """Add targeted effects, which the collector now submits directly.

    A targeted empower card is a first-class game request, so no screenshot
    route is required. The screenshot helper only remains necessary for land
    calibration.
    """
    visual, _ = optional_routes(view)
    phase = view["identity"]["phase"]
    capabilities = view["capabilities"]
    if (phase == 2 and view.get("can_target_effect", True)
            and view["board"].get("geometry_known") is True and "target_effect" not in capabilities):
        capabilities.append("target_effect")
    if phase == 4 and view.get("can_buy_high_value_plot", True) and visual \
            and "buy_high_value_plot" not in capabilities:
        capabilities.append("buy_high_value_plot")


def pack_gap(view):
    """Name what the current pack frame is missing instead of only waiting."""
    pack = view["pack"]
    candidates = pack.get("candidates")
    return (f"包ID {pack.get('id') or '未取得'} · 开包按钮 "
            f"{'已定位' if 'open_pack_ui' in view['capabilities'] else '未定位'} · "
            f"可见候选 {len(candidates) if isinstance(candidates, list) else '未取得'}")


def emit(row, file=None):
    line = json.dumps(row, ensure_ascii=False, allow_nan=False)
    print(line, flush=True)
    if file:
        file.write(line+"\n")
        file.flush()


class Runner:
    def __init__(self, path, simulator=None):
        self.path = path.resolve(strict=True)
        dirs = [simulator] if simulator else [self.path.parent.parent/"simulator", self.path.parent, SHARED]
        sim = next((p.resolve() for p in dirs if p and any((p/name).is_file() for name in ("card_campaign.py","card_campaign.pyc"))),None)
        if sim is None:
            raise ValueError("找不到配套模拟器，请用 --simulator 指定目录")
        sys.path[:0] = [str(self.path.parent),str(sim),str(sim/"model")]
        sys.path.append(str(SHARED))
        self.scope = None
        self.choose = None
        self.revision = None
        self.last_phase = None
        self._load()

    def reset(self):
        self.scope = self.revision = self.last_phase = None
        self._load()

    def _load(self):
        spec = importlib.util.spec_from_file_location(self.path.stem,self.path)
        if not spec or not spec.loader:
            raise ValueError("策略必须是可加载的Python模块")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        self.constrained_draw = getattr(module, "TRAINER_PROFILE", None) == PROFILE
        policy = getattr(module,"Policy",None)
        instance = policy() if callable(policy) else None
        self.choose = getattr(instance, "choose", None)
        if callable(self.choose):
            # An optional companion initializes per-instance memory for mid-game entry.
            setup = self.path.with_name("policy_bridge_init.py")
            if setup.is_file():
                runpy.run_path(str(setup))["initialize"](instance)
        if not callable(self.choose):
            self.choose = getattr(module,"decide",None) or getattr(module,"choose_action",None)
        if not callable(self.choose):
            raise ValueError("缺少 Policy().choose(state, legal)、decide(state, actions) 或 choose_action(state, actions)")
        self.reader = DecisionReader(self.choose, self.path)

    def decision(self, artifact, view):
        from card_campaign import CardCampaign
        ident = view["identity"]
        if (ident["read_status"] not in ("ok","empty_hand") or type(ident["revision"]) is not int
                or not ident["host"] or not ident["ticket"]):
            raise Unavailable("快照身份或读取状态不完整")
        scope = (ident["host"],ident["run_id"],tuple(ident["component_ref"]))
        phase = ident["phase"]
        if self.scope is not None and (scope != self.scope or ident["revision"] < self.revision
                                       or self.last_phase in (7,8) and phase in (1,5) and view["level"]["act"]==1
                                       and view["level"]["blind_type"]==0):
            self._load()
        self.scope,self.revision,self.last_phase = scope,ident["revision"],phase
        if ident.get("assistant_id") not in (None,"","None","Character_02") or ident.get("difficulty") not in (None,10) or ident.get("flow_id") not in (None,"","None","EndlessN10"):
            raise Unavailable("当前实机角色或难度与黑羽难度10不符")
        if view["board"].get("settlement_controls_blocked"):
            # The settlement animation can hide the control for a moment, and a
            # visible result page is normal progress. Treating either as an
            # unusable frame aborts the whole run (exit code 1), so downgrade it
            # to "cannot settle on this frame" and let the policy choose again.
            view["board"]["can_continue_settlement"] = False
        add_optional_capabilities(view)
        if (self.constrained_draw and phase == 4 and view["pack"].get("pending") is True
                and artifact["state"].get("bPendingPhantomPack") is True):
            pack = view["pack"]
            if artifact["state"].get("pack_confirm_by_id_version") != 2 or not host._valid_pack_ids([pack]):
                raise Unavailable("当前宿主未提供按实例放弃灵感包的接口或有效包ID")
            action = dict(action_request(view,"pack_skip"), forfeit_phantom=pack["id"])
            return {"status":"ready","source":"interface","action":action}
        if (view["pack"]["pending"] and view["pack"].get("open") is not True
                and not view["pack"].get("theme_choices") and not view.get("replaying_closed_pack_choice")):
            if "open_pack_ui" in view["capabilities"]:
                return {"status":"ready","source":"interface","action":action_request(view,"open_pack_ui")}
            raise Unavailable("等待本包可见候选或开包按钮 · " + pack_gap(view))
        if phase==4 and view["shop"]["ready"] is not True:
            raise Unavailable("商店货架尚未就绪")
        state = player_state(artifact,view)
        env = CardCampaign(state=state)
        proposed = [tuple(a) for a in env.legal_actions(include_multi=False)]
        if self.constrained_draw:
            if phase == 2:
                from strategy_contract import _draw_sequence
                state["board"]["draw_sequence"] = _draw_sequence(artifact["state"])
            proposed = list(permitted_actions(state, proposed))
        legal = []
        flags = {"skip":"CanSkipCurrentBlind","finish":"CanFinishCurrentBlind","discard":"CanDiscardHandCards"}
        for a in proposed:
            if view["pack"].get("selection_route") == "phantom_page":
                # Preserve the policy's choice even when the UI cannot yet bind a widget to its ID.
                if a[0] in ("pack_take", "pack_skip"):
                    legal.append(a)
                continue
            if a[0] in flags and view["legal"].get(flags[a[0]]) is not True:
                continue
            if a[0] in ("place","move_building") and view["board"]["geometry_known"] is not True:
                continue
            if a[0]=="settle" and view["legal"].get("CanFinishCurrentBlind") and view["board"].get("can_continue_settlement") is not True:
                continue
            try:
                translate(view,a,{a})
            except ValueError:
                continue
            legal.append(a)
        # Some stateful policies initialize their shop memory on the reward screen.
        # Deliver that phase in replays even when its continue button was not captured.
        reward_without_button = not legal and state["phase"]=="reward" and proposed==[("open_shop",)]
        if not legal and not reward_without_button:
            raise Unavailable("本帧没有可执行的等价动作")
        # A search policy may mutate its inputs while evaluating a move.
        public = deepcopy(state)
        if public.get("board"):
            public["board"].pop("draw",None)
        readings_version = view.get("joker_readings_version", JOKER_READINGS_VERSION)
        if readings_version >= 1:
            publish_joker_readings(public, artifact=artifact, align_growth=readings_version >= 2)
        if reward_without_button:
            self.choose(public,proposed)
            raise Unavailable("通关奖励页缺少可核对的继续按钮")
        if self.reader.codes and self.reader.choose == self.choose:
            chosen, thought = self.reader.decide(public, list(legal))
        else:
            chosen, thought = self.choose(public, list(legal)), None
        if not isinstance(chosen,(list,tuple)) or not chosen:
            raise Unavailable("策略未给出动作")
        chosen = tuple(chosen)
        if self.constrained_draw and chosen not in legal and chosen[:1] != ("discard",):
            return {"status":"blocked","policy_action":chosen,"reason":"策略提交了当前约束或实机动作集之外的动作"}
        if (view["pack"].get("selection_route") == "phantom_page" and chosen in legal
                and (chosen[0] != "pack_skip" or "pack_skip" not in view["capabilities"])):
            candidates = {c["id"]: c["name"] for c in view["pack"]["candidates"]}
            buildings = {c["id"]: c for c in view["pack"]["phantom_buildings"] + view["board"]["jokers"]}
            label = candidates[chosen[1]] if chosen[0] == "pack_take" else "跳过"
            targets = []
            for uid in chosen[2:]:
                target = buildings[uid]
                properties = "、".join(target.get("effect_names") or []) or uid[:8]
                targets.append(f"{target.get('name') or target['card']}({properties})")
            detail = " → ".join([label, *targets])
            return {"status":"blocked", "policy_action":chosen, "reason":f"灵感包已打开，策略选择「{detail}」，等待界面操作。"}
        try:
            action = translate(view,chosen,set(legal))
        except ValueError as e:
            return {"status":"blocked","policy_action":chosen,"reason":str(e)}
        return {"status":"ready","source":"policy","policy_action":chosen,"action":action,
                **({"thought": thought} if thought else {})}


def decide(runner, artifact, view):
    ident = view["identity"]
    board = view["board"]
    base = {"policy":runner.path.name,"host":ident["host"],"observation":ident["ticket"],
            "revision":ident["revision"],"run_id":ident.get("run_id"),"phase":ident["phase"],"act":view["level"]["act"],
            "blind":view["level"]["blind_type"],"floor":view["level"]["floor"],
            "blind_score":board["blind_score"],"total_score":artifact["state"].get("TotalScore"),
            "difficulty":ident.get("difficulty"), "target":board.get("target"), "plays":board.get("plays"),
            "cash":board.get("money"), "refresh_price":view["shop"].get("reroll_cost"),
            "rack_cards":[c["card"] for c in (board.get("jokers") or []) if c.get("card")]
                         if (board.get("observed") or {}).get("jokers") else None,
            "offered_cards":[c["card"] for c in view["shop"].get("offers") or [] if c.get("card")]
                           if ident["phase"] == 4 and view["shop"].get("ready") is True and not view["pack"].get("pending") else []}
    try:
        row = runner.decision(artifact,view)
        chosen = row.get("policy_action") or []
        if len(chosen)>1:
            collections = (view["board"].get("hand"),view["board"].get("buildings"),view["board"].get("jokers"),
                           view["shop"].get("offers"),view["shop"].get("packs"),view["shop"].get("coupons"),
                           view["pack"].get("candidates"))
            target = next((c for group in collections for c in group or []
                           if c.get("id",c.get("offer"))==chosen[1]),None)
            if target:
                row["item"] = {k:target[k] for k in ("card","content","name","price") if target.get(k) is not None}
        return {**base,**row}
    except Unavailable as e:
        return {**base,"status":"blocked","reason":str(e)}
    except Exception as e:
        return {**base,"status":"error","reason":f"{type(e).__name__}: {e}"}


def frames(path):
    with path.open(encoding="utf-8-sig") as stream:
        docs = (json.loads(s) for s in stream if s.strip()) if path.suffix.lower()==".jsonl" else [json.load(stream)]
        for obj in docs:
            a = obj.get("artifact",obj)
            if isinstance(a,dict) and isinstance(a.get("state"),dict) and a.get("source")=="research.balatro-hand":
                yield a


def replay(args, file):
    runner = Runner(args.policy,args.simulator)
    tables = Tables(args.tables)
    counts = Counter()
    for i,a in enumerate(frames(args.frames),1):
        v = host.policy_view(a,tables,False,declared=True)
        # A raw historical frame has no matching UI scan for a reward button or an open pack.
        if v["pack"]["pending"]:
            v["capabilities"] = [op for op in v["capabilities"] if op not in ("pack_skip","pack_take")]
        row = decide(runner,a,v)
        counts[row["status"]] += 1
        emit(row,file)
        if args.limit and i>=args.limit:
            break
    if not counts:
        raise ValueError("文件中没有包含原始state的实机快照")
    emit(dict(status="summary",policy=runner.path.name,frames=sum(counts.values()),counts=dict(counts)),file)
    return int(bool(counts["error"] or not counts["ready"]))


def batch(args,file):
    paths = []
    for pattern in args.policies:
        matched = sorted(Path(s).resolve() for s in glob.glob(pattern,recursive=True) if Path(s).is_file())
        if not matched:
            raise ValueError(f"没有匹配的策略 {pattern}")
        paths.extend(matched)
    failed = 0
    for path in dict.fromkeys(paths):
        cmd = [sys.executable,"-B","-X","utf8",str(Path(__file__).resolve()),"replay",str(path),"--frames",str(args.frames)]
        for key in ("limit","tables","simulator"):
            if getattr(args,key,None):
                cmd.extend(("--"+key,str(getattr(args,key))))
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, encoding="utf8",
                              env={**os.environ,"PYTHONIOENCODING":"utf-8"}) as proc:
            for line in proc.stdout:
                print(line,end="",flush=True)
                if file:
                    file.write(line)
                    file.flush()
            failed += bool(proc.wait())
    emit(dict(status="batch_summary",policies=len(set(paths)),failed=failed),file)
    return int(bool(failed))


def active_channel(explicit=None):
    # Match the creation time as well as the PID so a stale folder cannot be reused.
    command = ("Get-Process -Name HTGame -ErrorAction SilentlyContinue | ForEach-Object { "
               "if ($_.StartTime) { '{0}-{1}' -f $_.Id, $_.StartTime.ToFileTimeUtc() } }")
    proc = subprocess.run(["powershell.exe","-NoProfile","-Command",command],capture_output=True,
                          text=True,timeout=12,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    names = set(proc.stdout.splitlines())
    if explicit:
        if explicit.name not in names or not (explicit/"hand").is_dir():
            raise ValueError("指定目录没有对应的在线游戏宿主")
        return explicit
    active = [SESSIONS/"hosts"/name for name in sorted(names) if (SESSIONS/"hosts"/name/"hand").is_dir()]
    if len(active)!=1:
        raise ValueError(f"找到{len(active)}个可用实机宿主。请打开游戏训练面板，多个实例可用 --channel 指定。")
    return active[0]


def recovered_pack_open(events, command, decision, channel, tables, current):
    """Reconcile a previously sent opener using the visible pack or its immediate chosen child."""
    action, pack = command["action"], current.get("pack", {})
    if (action["op"] != "open_pack_ui" or pack.get("pending") is not True
            or not decision or decision.get("source") != "interface" or decision.get("host") != channel.name):
        return None
    ticket = command["ticket"]
    old = decision.get("decision_context", {}).get("pack", {})
    if (old.get("open") is not False or old.get("pending") is not True
            or not any(r.get("ticket") == ticket and r.get("status") == "outcome"
                       and r.get("result", {}).get("status") == "unverified" for r in events)):
        return None
    receipt = next((r["receipt"] for r in events if r.get("status") == "receipt" and r.get("ticket") == ticket), {})
    if (receipt.get("ticket") != ticket or receipt.get("host") != channel.name or receipt.get("status") != "click_sent"
            or receipt.get("op") != "click_nth" or receipt.get("arguments") != ["Button_OpenPack", "0"]
            or receipt.get("before_revision") != action.get("expected_revision")):
        return None
    raw = json.loads((channel / "hand" / (action["observation_ticket"] + ".json")).read_bytes())
    before = host.policy_view(raw, tables, False)
    if any(before["pack"].get(k) != old[k] for k in ("id", "config", "picks_left")):
        return None
    before["pack"]["open"] = False
    result = outcome(before, current, action)
    evidence = "visible_phantom_page" if pack.get("selection_route") == "phantom_page" else "visible_pack_page"
    same_pack = all(old.get(k) == pack.get(k) for k in ("id", "config", "picks_left"))
    if not same_pack:
        choices = raw["state"].get("PendingPackChoices") or []
        ident, now = before["identity"], current["identity"]
        rule = tables.rows("DT_CardPacks.json").get(old["config"], {})
        child_ready = pack.get("bridge_cards") or (pack.get("open") is False and "open_pack_ui" in current["capabilities"])
        if (rule.get("Source", "").split("::")[-1] != "ThemeBox" or not choices
                or old.get("id") == pack.get("id") or not child_ready or not host._valid_pack_ids([pack])
                or pack.get("config") not in rule.get("ThemePackIDs", [])
                or sum(c.get("PackID") == pack["config"] for c in choices) != 1
                or ident["phase"] != 4 or now["phase"] != 4 or now["revision"] != ident["revision"] + 1
                or any(ident.get(k) != now.get(k) for k in ("host","run_id","component_ref"))
                or any(before["level"].get(k) != current["level"].get(k) for k in ("act","floor"))
                or not before["shop"].get("generation") or before["shop"]["generation"] != current["shop"].get("generation")
                or before["board"].get("money") != current["board"].get("money")):
            return None
        result.update(status="observed", child=pack["config"])
        evidence = "visible_child_of_opened_box"
    if result["status"] == "observed":
        return dict(status="outcome", ticket=ticket, result=dict(result, evidence=evidence),
                    act=current["level"]["act"], floor=current["level"]["floor"], phase=current["identity"]["phase"])
    return None


def recovered_pack_skip(events, command, decision, channel, tables, current):
    """A skip receipt can precede the player's confirmation of the old UI dialog."""
    action, ticket = command["action"], command["ticket"]
    if (action.get("op") != "pack_skip" or action.get("arguments") != [] or not decision
            or decision.get("host") != channel.name or decision.get("action") != action):
        return None
    pack = decision.get("decision_context", {}).get("pack", {})
    if not pack.get("bridge_cards") or not host._valid_pack_ids([pack]):
        return None
    receipt = next((e["receipt"] for e in events if e.get("status") == "receipt" and e.get("ticket") == ticket), {})
    if receipt.get("expected_pack") != pack["id"] or receipt.get("ticket") != ticket:
        return None
    widget = (receipt.get("route") == "pack_skip_widget" and receipt.get("op") == "pack_done"
              and receipt.get("status") == "ui_click_completed"
              and str(receipt.get("target", "")).strip().endswith("/Button_PhantomSkip"))
    by_id = (receipt.get("route") == "pack_skip_by_id" and receipt.get("op") == "pack_confirm_by_id"
             and receipt.get("arguments") == [pack["id"]] and receipt.get("status") in ("submitted", "confirmed"))
    if not (widget or by_id):
        return None
    raw = json.loads((channel/"hand"/(action["observation_ticket"]+".json")).read_bytes())
    before = host.policy_view(raw, tables, False)
    if (before["identity"].get("host") != channel.name or before["identity"].get("revision") != action.get("expected_revision")
            or before["pack"].get("pending") is not True or before["pack"].get("id") != pack["id"]
            or before["pack"].get("config") != pack.get("config")
            or not before["shop"].get("generation") or before["shop"]["generation"] != current["shop"].get("generation")):
        return None
    before["pack"].update(pack)
    result = outcome(before, current, action)
    if result["status"] == "observed":
        return dict(status="outcome",ticket=ticket,
                    result=dict(result,evidence="pack_closed_inventory_unchanged",expected_pack=pack["id"]),
                    act=current["level"]["act"],floor=current["level"]["floor"],phase=current["identity"]["phase"])
    return None


def restore_live_policy(path,runner,channel,tables,current,*,reconciled=None):
    """Replay decisions into policy memory, without dispatching any old command."""
    events=[json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    checkpoint = next((i for i in reversed(range(len(events))) if events[i].get("status") == "resynchronized"), None)
    if checkpoint is not None:
        anchor, identity = events[checkpoint]["identity"], current["identity"]
        scope = host.observation_scope(anchor)
        if (scope is None or scope != host.observation_scope(identity)
                or type(identity.get("revision")) is not int or anchor["revision"] > identity["revision"]):
            raise Unavailable("已离开上次重新同步的对局")
        events = events[checkpoint + 1:]
    decisions={r["observation"]:r for r in events if r.get("observation") and r.get("policy")}
    confirmed={r["ticket"] for r in events if r.get("status")=="outcome" and r["result"]["status"]=="observed"}
    sent=[r for r in events if r.get("status")=="dispatch_started"]
    # An effect may be unsent, or the land page opened without confirming a purchase.
    before_input = {}
    for r in events:
        receipt = r.get("receipt") or {}
        if (r.get("status") == "receipt" and receipt.get("op") == "target_effect"
                and receipt.get("status") == "not_sent" and receipt.get("ticket") == r.get("ticket")):
            before_input[r["ticket"]] = [receipt.get("source_instance"), receipt.get("target_instance")]
        elif (r.get("status") == "receipt" and receipt.get("op") == "buy_high_value_plot"
              and receipt.get("status") == "not_sent" and receipt.get("ticket") == r.get("ticket")):
            before_input[r["ticket"]] = receipt.get("arguments")
        elif (r.get("status") == "dispatch_failed" and r.get("reason") == "镜头或手牌在提交前发生变化"
              and r.get("action",{}).get("op") == "target_effect"):
            before_input[r["ticket"]] = r["action"]["arguments"]
    if not sent and checkpoint is not None:
        return 0
    if not sent:
        raise Unavailable("此前有未核验指令或没有可恢复的实机决策")
    rejected = {r["ticket"] for r in events if r.get("status") == "receipt" and was_not_sent(r["receipt"])}
    sent = [r for r in sent if r["ticket"] not in rejected
            and not (r["action"]["op"] in ("target_effect","buy_high_value_plot") and
                     before_input.get(r["ticket"]) == r["action"]["arguments"])]
    unresolved = [r for r in sent if r["ticket"] not in confirmed]
    if unresolved:
        recovered = None
        if unresolved == sent[-1:]:
            cmd = unresolved[0]
            recover = {"open_pack_ui": recovered_pack_open, "pack_skip": recovered_pack_skip}.get(cmd["action"]["op"])
            if recover:
                recovered = recover(events, cmd, decisions.get(cmd["action"]["observation_ticket"]), channel, tables, current)
        if not recovered:
            raise Unavailable("此前有未核验指令，无法恢复实机决策")
        if reconciled is not None:
            reconciled.append(recovered)
    sequence=[decisions[r["action"]["observation_ticket"]] for r in sent]
    last=next((r for r in reversed(events) if r.get("observation") and r.get("policy_action")),None)
    if last and last.get("status")=="blocked" and last["revision"]<current["identity"]["revision"]:
        sequence.append(last)
    for row in sequence:
        if row["host"]!=channel.name or row["policy"]!=runner.path.name or row["revision"]>current["identity"]["revision"]:
            raise Unavailable("恢复日志的版本、宿主或修订不符")
        a=json.loads((channel/"hand"/(row["observation"]+".json")).read_bytes())
        v=host.policy_view(a,tables,False,declared=True)
        if any(v["identity"].get(k)!=current["identity"].get(k) for k in ("component_ref","run_id","host")):
            raise Unavailable("已离开原实机局")
        context=row.get("decision_context",{})
        if "geometry_known" not in context.get("board", {}):
            restore_legacy_plot_context(a, v)
        v["can_target_effect"]=context.get("can_target_effect",False)
        v["can_buy_high_value_plot"] = context.get("can_buy_high_value_plot", False)
        v["board"].update(context.get("board",{}))
        v["pack"].update(context.get("pack",{}))
        # Older sessions evaluated already-exported candidates before opening the UI.
        v["replaying_closed_pack_choice"] = context.get("pack", {}).get("needs_open_ui") is True
        v["joker_readings_version"] = context.get("joker_readings_version") or 0
        if "capabilities" in context:
            v["capabilities"]=list(context["capabilities"])
        replayed=decide(runner,a,v)
        if replayed.get("policy_action")!=row.get("policy_action") and tuple(replayed.get("policy_action") or ())!=tuple(row.get("policy_action") or ()):
            raise Unavailable(f"恢复修订{row['revision']}时策略选择不一致")
    return len(sequence)


def was_not_sent(receipt):
    return receipt.get("status") == "revision_mismatch" or (
        receipt.get("status") == "not_sent" and receipt.get("reason_code") in ("observation_changed", "revision_mismatch"))


def live(args,file):
    global _traffic_provider_missing
    requested_stop = None
    if getattr(args, "panel_control", False) is True:
        requested_stop = Event()
        def watch_panel():
            # Either the Stop button or closing the parent window ends this request.
            os.read(sys.stdin.fileno(), 16)
            requested_stop.set()
        Thread(target=watch_panel, daemon=True).start()
    if requested_stop is not None:
        emit(dict(status="reading", stage="host"), file)
    channel = active_channel(args.channel)
    runner,tables,stop = Runner(args.policy,args.simulator),Tables(args.tables),Event()
    halt = requested_stop if requested_stop is not None else stop
    continuous = args.submit and args.steps == 0
    def read(cancel):
        a = host.fresh_artifact(channel,cancel)
        v = host.live_view(channel,cancel,a,tables,False,harvest=True,bind_pending=bind_pack)
        # Only live execution narrows the optional routes. Replays keep their
        # recorded capability set so historical frames stay comparable.
        v["live_optional_routes"] = True
        v["visual_helper"] = visual_helper_ready()
        v["citypaver_traffic"] = traffic_route_ready()
        return a,v
    if requested_stop is not None:
        emit(dict(status="reading", stage="board"), file)
    try:
        a,v = read(halt)
    except InterruptedError:
        if not halt.is_set():
            raise
        emit(dict(status="stopped"), file)
        return 0
    recoveries = 0

    def refresh():
        nonlocal a
        a, latest = read(halt)
        return latest

    def replan(reason, ticket=None, *, allow_same_revision=False):
        nonlocal v, recoveries
        if not continuous or recoveries >= 5:
            return False
        try:
            latest = host.wait_for_changed_state(v, refresh, halt, allow_same_revision=allow_same_revision)
        except InterruptedError:
            if halt.is_set():
                return False
            raise
        if latest is None:
            return False
        runner.reset()
        recoveries += 1
        identity = {k: latest["identity"][k] for k in ("host", "run_id", "component_ref", "revision")}
        emit(dict(status="resynchronized", ticket=ticket, reason=reason,
                  previous_revision=v["identity"]["revision"], identity=identity), file)
        v = latest
        return True

    if isinstance(getattr(args,"resume_from",None),Path):
        reconciled = []
        replayed_decisions = restore_live_policy(args.resume_from, runner, channel, tables, v, reconciled=reconciled)
        for recovered in reconciled:
            emit(dict(recovered, total_score=a["state"].get("TotalScore")), file)
        emit(dict(status="resumed", replayed_decisions=replayed_decisions, revision=v["identity"]["revision"]), file)
    for _ in (range(args.steps) if args.steps else count()):
        if requested_stop is not None and requested_stop.is_set():
            emit(dict(status="stopped"),file)
            return 0
        if (args.submit and v["identity"]["phase"] in (3,8) and "open_shop" not in v["capabilities"]
                and (v["level"].get("last_result") or {}).get("passed") is True):
            try:
                v = host.wait_for_reward(v,refresh,halt,lambda current: None)
            except host.ObservationChanged as exc:
                if replan(str(exc), allow_same_revision=True):
                    continue
                raise
            except InterruptedError:
                emit(dict(status="stopped"),file)
                return 0
        if getattr(args, "panel_control", False) is True and runner.reader.codes:
            emit(dict(status="considering", phase=v["identity"]["phase"], observation=v["identity"]["ticket"],
                      revision=v["identity"]["revision"]))
        row = decide(runner,a,v)
        row["decision_context"]=dict(joker_readings_version=JOKER_READINGS_VERSION,can_target_effect=True,can_buy_high_value_plot=True,capabilities=v.get("capabilities",[]),
                                     board={k:v["board"][k] for k in ("geometry_known","can_continue_settlement","settlement_controls_blocked") if k in v["board"]},
                                     pack=v["pack"] if v["pack"]["pending"] else {})
        emit(row,file)
        if row["status"]!="ready":
            return int(v["identity"]["phase"] not in (7,8))
        if not args.submit:
            return 0
        action = row["action"]
        if action["op"] == "buy_high_value_plot" and getattr(args, "land_profile", None):
            from policy_bridge_land import read_profile
            try:
                read_profile(getattr(args, "land_profile", None))
            except (OSError, ValueError) as exc:
                emit(dict(status="blocked", action=action, reason=str(exc)), file)
                return 1
        if requested_stop is not None and requested_stop.is_set():
            emit(dict(status="stopped"),file)
            return 0
        ticket = uuid4().hex
        emit(dict(status="dispatch_started",ticket=ticket,action=action),file)
        try:
            receipt = dispatch(channel,v,action,tables,stop,ticket,land_profile=getattr(args,"land_profile",None))
        except host.ObservationChanged as exc:
            receipt = dict(status="not_sent", reason_code="observation_changed", reason=str(exc))
        except FileNotFoundError as exc:
            # A missing optional tool must not read as a failed action.
            emit(dict(status="blocked",ticket=ticket,action=action,
                      reason="动作未发送 · 缺少运行所需文件："+str(exc)),file)
            return 1
        except (OSError, ValueError, TimeoutError, subprocess.TimeoutExpired) as exc:
            emit(dict(status="dispatch_failed",ticket=ticket,action=action,reason=str(exc)),file)
            return 1
        if (receipt.get("status") == "traffic_provider_missing"
                or receipt.get("reason_code") == "traffic_route_missing"):
            # CityPaver is enabled in the manifest path but did not answer, or
            # both traffic routes are missing. Do not propose it again.
            _traffic_provider_missing = True
        emit(dict(status="receipt",ticket=ticket,receipt=receipt),file)
        if was_not_sent(receipt):
            reason = receipt.get("reason", "宿主拒绝了旧盘面修订")
            if replan(reason, ticket, allow_same_revision=True):
                continue
            if halt.is_set():
                emit(dict(status="stopped"),file)
                return 0
            emit(dict(status="blocked",ticket=ticket,reason="动作未发送 · "+reason),file)
            return 1
        if receipt.get("status")=="not_sent":
            emit(dict(status="blocked",ticket=ticket,reason="动作未发送 · "+receipt["reason"]),file)
            return 1
        if receipt.get("status") not in ("confirmed","sent","submitted","pack_done","ui_click_completed","click_sent"):
            return 1
        for delay in (.25,.6,1.2,2,2,2):
            stop.wait(delay)
            # Once an action has been submitted, finish checking its outcome
            # before stopping. Never leave it eligible for a duplicate request.
            a,post = read(stop)
            result = outcome(v,post,action)
            if result["status"]=="observed":
                break
        checking = (continuous and result["status"] != "observed" and host.can_reconcile_receipt(receipt))
        emit(dict(status="outcome",ticket=ticket,result=result,checking_intervention=checking,
                  act=post["level"]["act"],floor=post["level"]["floor"],
                  phase=post["identity"]["phase"],blind_score=post["board"]["blind_score"],
                  passed=(post["level"].get("last_result") or {}).get("passed"),
                  total_score=a["state"].get("TotalScore")),file)
        if result["status"]!="observed":
            if checking and replan("收到回执，但盘面与预期不同", ticket):
                continue
            if halt.is_set():
                emit(dict(status="stopped"),file)
                return 0
            if checking:
                emit(dict(status="blocked",ticket=ticket,reason="未核实动作后态，原对局盘面尚不可恢复"),file)
            return 1
        recoveries = 0
        v = post
    return 0


def main():
    cli = argparse.ArgumentParser(description="训练策略转实机操作")
    subs = cli.add_subparsers(dest="mode",required=True)
    for mode in ("replay","batch","live"):
        p = subs.add_parser(mode)
        if mode=="batch":
            p.add_argument("policies",nargs="+",help="策略路径或通配符")
        else:
            p.add_argument("policy",type=Path)
        p.add_argument("--simulator",type=Path)
        p.add_argument("--tables",type=Path)
        p.add_argument("--output",type=Path,help="追加JSONL记录")
        if mode=="live":
            p.add_argument("--channel",type=Path)
            p.add_argument("--land-profile",type=Path,help="使用已有的高价值购地商店标定JSON")
            p.add_argument("--steps",type=int,default=1,help="最大步数，0表示连续运行")
            p.add_argument("--panel-control",action="store_true",help=argparse.SUPPRESS)
            p.add_argument("--submit",action="store_true")
            p.add_argument("--resume-from",type=Path,help="从实机决策日志恢复本局策略记忆")
        else:
            p.add_argument("--frames",type=Path,required=True)
            p.add_argument("--limit",type=int,default=0)
    args = cli.parse_args()
    if getattr(args,"limit",0)<0 or getattr(args,"steps",1)<0:
        cli.error("limit和steps须非负")
    if args.output and getattr(args,"frames",None) and args.output.resolve()==args.frames.resolve():
        cli.error("输出文件不能与回放输入相同")
    file = args.output.open("a",encoding="utf8") if args.output else None
    try:
        return {"replay":replay,"batch":batch,"live":live}[args.mode](args,file)
    except (ValueError, OSError, ImportError, RuntimeError, TimeoutError) as e:
        emit(dict(status="error",reason=str(e)),file)
        return 1
    finally:
        if file:
            file.close()


if __name__=="__main__":
    raise SystemExit(main())
