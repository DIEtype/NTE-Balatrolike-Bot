"""Record a hand-played match: one read per second, archived with a manifest."""
from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path
from uuid import uuid4


class Recorder:
    def __init__(self, channel: Path, interval: float = 1.0):
        self.channel = Path(channel)
        self.interval = interval
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.folder = self.channel / "capture" / time.strftime("hand-%Y%m%d-%H%M%S")
        self.count = 0

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    @property
    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def _newest(self):
        files = [p for p in (self.channel / "hand").glob("*.json")
                 if p.name not in ("layout.json", "schema.json", "ui-controls.json")
                 and not p.name.endswith(".action.json")]
        return max(files, key=lambda p: p.stat().st_mtime) if files else None

    def _read_once(self):
        previous = self._newest()
        if previous is None:
            return None
        artifact = json.loads(previous.read_text(encoding="utf-8"))
        ticket = uuid4().hex
        deadline = int(time.time() * 1000) + max(6000, int(self.interval * 4000))
        (self.channel / "request.txt").write_text(
            f"{ticket} candidate_hand {deadline} {artifact.get('candidate_index')} "
            f"{artifact.get('candidate_serial')}", encoding="utf-8")
        receipt = self.channel / f"{ticket}.json"
        wait = max(2.0, self.interval * 0.9) if self.interval > 0 else 2.0
        end = time.monotonic() + wait
        while time.monotonic() < end:
            if receipt.is_file():
                break
            time.sleep(0.05)
        if not receipt.is_file():
            return None
        return self._newest()

    def _run(self):
        while not self.stop_event.is_set():
            started = time.monotonic()
            try:
                newest = self._read_once()
                if newest is not None:
                    data = json.loads(newest.read_text(encoding="utf-8"))
                    state = data.get("state") or {}
                    revision = state.get("revision")
                    if isinstance(revision, int):
                        target = self.folder / f"{self.count:05d}-r{revision}.json"
                        if not target.exists():
                            shutil.copyfile(newest, target)
                            self.count += 1
                            with (self.folder / "manifest.jsonl").open("a", encoding="utf-8") as log:
                                log.write(json.dumps({
                                    "file": target.name,
                                    "ticket": data.get("ticket"),
                                    "revision": revision,
                                    "phase": state.get("CurrentPhase"),
                                    "act": state.get("CurrentAct"),
                                    "floor": state.get("CurrentFloor"),
                                    "blind_type": state.get("CurrentBlindType"),
                                    "money": state.get("Money"),
                                    "total_score": state.get("TotalScore"),
                                    "at_ms": data.get("at_ms"),
                                }, ensure_ascii=False) + "\n")
            except Exception as error:  # keep recording even when one frame fails
                with (self.folder / "errors.log").open("a", encoding="utf-8") as log:
                    log.write(f"{time.strftime('%H:%M:%S')} {error}\n")
            if self.interval > 0:
                remaining = self.interval - (time.monotonic() - started)
                if remaining > 0:
                    self.stop_event.wait(remaining)
            else:
                # Free running: only yield briefly so a failed read cannot spin.
                self.stop_event.wait(0.02)


class Watcher:
    """Archive every artifact that appears, without issuing any read request.

    The trainer (or a manual read) already produces the frames; this only copies
    new ones out, so it never competes for the request channel.
    """

    def __init__(self, channel, interval: float = 0.5):
        self.channel = Path(channel)
        self.interval = interval
        self.stop_event = threading.Event()
        self.thread = None
        self.folder = self.channel / "capture" / time.strftime("watch-%Y%m%d-%H%M%S")
        self.count = 0
        self.seen = set()

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    @property
    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def _run(self):
        hand = self.channel / "hand"
        while not self.stop_event.is_set():
            try:
                for path in sorted(hand.glob("*.json")):
                    if path.name in ("layout.json", "schema.json", "ui-controls.json"):
                        continue
                    if path.name.endswith(".action.json"):
                        continue
                    key = (path.name, path.stat().st_mtime)
                    if key in self.seen:
                        continue
                    self.seen.add(key)
                    data = json.loads(path.read_text(encoding="utf-8"))
                    state = data.get("state") or {}
                    revision = state.get("revision")
                    if not isinstance(revision, int):
                        continue
                    target = self.folder / f"{self.count:05d}-r{revision}.json"
                    if target.exists():
                        continue
                    shutil.copyfile(path, target)
                    self.count += 1
                    with (self.folder / "manifest.jsonl").open("a", encoding="utf-8") as log:
                        log.write(json.dumps({
                            "file": target.name,
                            "source": path.name,
                            "ticket": data.get("ticket"),
                            "revision": revision,
                            "phase": state.get("CurrentPhase"),
                            "act": state.get("CurrentAct"),
                            "floor": state.get("CurrentFloor"),
                            "blind_type": state.get("CurrentBlindType"),
                            "money": state.get("Money"),
                            "total_score": state.get("TotalScore"),
                            "at_ms": data.get("at_ms"),
                        }, ensure_ascii=False) + "\n")
            except Exception as error:
                with (self.folder / "errors.log").open("a", encoding="utf-8") as log:
                    log.write(f"{time.strftime('%H:%M:%S')} {error}\n")
            self.stop_event.wait(self.interval)
