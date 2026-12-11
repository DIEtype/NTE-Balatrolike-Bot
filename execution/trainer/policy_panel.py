"""Select a trained policy and run its bridge against this panel's host."""
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread


BUILTIN = "内置 · v29"
V103 = Path("simulation/candidate/v103.py")
V108 = V103.with_name("v108.py")


def training_root():
    here = Path(__file__).resolve().parent
    return here.parent.parent


def policy_choices(root):
    choices = {BUILTIN: None}
    bundled = root / V108
    if bundled.is_file():
        choices["黑羽成长 · v108"] = bundled
    return choices


def command(root, policy, channel, mode, logfile, resume):
    bridge = root / "execution/trainer/policy_bridge.py"
    if not bridge.is_file() or not policy.is_file():
        raise ValueError("找不到策略脚本或通用转译器，请核对训练目录")
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    args = [str(python), "-B", "-X", "utf8", str(bridge), "live", str(policy),
            "--channel", str(channel), "--output", str(logfile), "--panel-control"]
    if mode not in ("advise", "step", "run"):
        raise ValueError(f"未知的策略运行模式 {mode}")
    if mode != "advise":
        args.extend(["--submit", "--steps", "0" if mode == "run" else "1"])
    if resume:
        args.extend(["--resume-from", str(logfile)])
    return args


def describe(row):
    status = row.get("status")
    if status == "reading":
        if row.get("stage") == "host":
            return "正在连接当前游戏"
        return "正在读取当前牌局 · 首次读取可能需要几秒"
    if status == "ready":
        move = row.get("policy_action") or (row.get("action") or {}).get("op")
        return f"第{row.get('act')}章 · 第{row.get('floor')}关 · {move}"
    if status in ("blocked", "error", "dispatch_failed"):
        return "本轮停止 · " + str(row.get("reason", status))
    if status == "outcome":
        ok = row["result"]["status"] == "observed"
        if row.get("checking_intervention"):
            return "动作后态未证实，正在重新核对盘面"
        return ("动作已核实" if ok else "后态未证实，执行已停") + f" · 当前总分 {row.get('total_score')}"
    if status == "resynchronized":
        return f"盘面已重新同步至修订{row['identity']['revision']}，重新规划并继续"
    if status == "resumed":
        return f"已恢复{row['replayed_decisions']}步策略记录"
    if status == "stopped":
        return "策略已停止"


def run_policy(root, policy, channel, mode, logfile, resume, stop, notify, *, pet_events=None):
    logfile.parent.mkdir(parents=True, exist_ok=True)
    if pet_events is None:
        pet_events = policy.resolve() in ((root / V103).resolve(), (root / V108).resolve())
    args = command(root, policy, channel, mode, logfile, resume)
    complete = Event()
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf8", errors="replace", bufsize=1,
                          env={**os.environ, "PYTHONIOENCODING":"utf-8"},
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        def watch_stop():
            while not complete.wait(.1):
                if stop.is_set():
                    try:
                        proc.stdin.write("stop\n")
                        proc.stdin.flush()
                    except (ValueError, OSError):
                        pass
                    return
        watcher = Thread(target=watch_stop, daemon=True)
        watcher.start()
        last = None
        try:
            for line in proc.stdout:
                try:
                    row = json.loads(line)
                except ValueError:
                    notify(line.rstrip())
                    continue
                if not isinstance(row, dict):
                    continue
                last = row.get("status")
                if row.get("status") == "dispatch_started":
                    notify(("policy_dispatched",))
                if pet_events and row.get("status") in ("reading", "considering", "ready", "dispatch_started", "outcome",
                                                         "error", "blocked", "dispatch_failed", "stopped"):
                    notify(("pet_event", {k:v for k,v in row.items() if k != "decision_context"}))
                message = describe(row)
                if message:
                    notify(message)
            code = proc.wait()
            # A blocked decision is a normal stop ("本轮停止 · ..."), not a crash.
            # Only an unexplained exit code earns the extra line.
            if code and last not in ("blocked", "stopped"):
                notify(f"策略进程已结束（退出码{code}），记录见 {logfile.name}")
        finally:
            complete.set()
            watcher.join()
