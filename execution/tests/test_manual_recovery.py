"""Exercise continuous recovery with synthetic snapshots and no game process."""

import json
from pathlib import Path
import shutil
import sys
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "trainer"))

import n10_run as host
import policy_bridge as bridge


class ImmediateEvent(Event):
    def wait(self, timeout=None):
        return self.is_set()


def view(revision, *, run="original", phase=2):
    return {
        "identity": {"host": "100-200", "run_id": run, "component_ref": [4, 8],
                     "phase": phase, "revision": revision, "read_status": "ok"},
        "level": {"act": 1, "floor": 3, "blind_type": 2},
        "board": {"blind_score": 0}, "capabilities": [], "pack": {"pending": False},
    }


def decision(runner, artifact, observation):
    identity = observation["identity"]
    if identity["phase"] == 7:
        return {"status": "blocked"}
    return {"status": "ready", "action": {"op": "discard", "expected_revision": identity["revision"]}}


class RecoveryTests(unittest.TestCase):
    def test_panel_reports_read_progress_and_can_cancel_without_dispatching(self):
        args = SimpleNamespace(channel=Path("100-200"), policy=Path("policy.py"), simulator=None,
                               tables=None, steps=0, submit=True, panel_control=True)
        panel_stop, verify_stop = Event(), Event()

        def cancel_read(channel, cancel):
            self.assertIs(cancel, panel_stop)
            self.assertEqual([call.args[0].get("stage") for call in log.call_args_list],
                             ["host", "board"])
            panel_stop.set()
            raise InterruptedError("已停止核对")

        with (patch.object(bridge, "active_channel", return_value=args.channel),
              patch.object(bridge, "Runner"), patch.object(bridge, "Tables"),
              patch.object(bridge, "Thread"), patch.object(bridge, "Event", side_effect=[panel_stop, verify_stop]),
              patch.object(bridge, "emit") as log, patch.object(bridge, "dispatch") as dispatch,
              patch.object(host, "fresh_artifact", side_effect=cancel_read)):
            self.assertEqual(bridge.live(args, None), 0)
        self.assertEqual([call.args[0]["status"] for call in log.call_args_list],
                         ["reading", "reading", "stopped"])
        dispatch.assert_not_called()

    def run_bridge(self, snapshots, replies, outcomes=(), *, steps=0):
        args = SimpleNamespace(channel=Path("100-200"), policy=Path("policy.py"), simulator=None,
                               tables=None, steps=steps, submit=True)
        runner = Mock()
        artifact = {"state": {"TotalScore": 0}}
        with (patch.object(bridge, "active_channel", return_value=args.channel),
              patch.object(bridge, "Runner", return_value=runner), patch.object(bridge, "Tables"),
              patch.object(bridge, "Event", ImmediateEvent), patch.object(bridge, "emit") as log,
              patch.object(host, "fresh_artifact", return_value=artifact),
              patch.object(host, "live_view", side_effect=snapshots),
              patch.object(bridge, "decide", side_effect=decision),
              patch.object(bridge, "dispatch", side_effect=replies) as dispatch,
              patch.object(bridge, "outcome", side_effect=outcomes)):
            code = bridge.live(args, None)
        revisions = [call.args[2]["expected_revision"] for call in dispatch.call_args_list]
        tickets = [call.args[5] for call in dispatch.call_args_list]
        self.assertEqual(len(tickets), len(set(tickets)))
        return code, revisions, [call.args[0] for call in log.call_args_list], runner.reset.call_count

    def test_rejected_revision_uses_a_new_decision_and_ticket(self):
        code, revisions, rows, resets = self.run_bridge(
            [view(1), view(2), view(2), view(3, phase=7)],
            [{"status": "revision_mismatch"}, {"status": "confirmed"}],
            [{"status": "observed"}])
        self.assertEqual((code, revisions, resets), (0, [1, 2], 1))
        checkpoint = next(row for row in rows if row["status"] == "resynchronized")
        self.assertEqual(checkpoint["identity"]["revision"], 2)

    def test_acknowledged_action_with_changed_board_is_not_replayed(self):
        code, revisions, rows, resets = self.run_bridge(
            [view(1), *[view(2)] * 6, view(3), view(3), view(4, phase=7)],
            [{"status": "confirmed"}, {"status": "confirmed"}],
            [*[{"status": "unverified"}] * 6, {"status": "observed"}])
        self.assertEqual((code, revisions, resets), (0, [1, 3], 1))
        self.assertEqual([r["result"]["status"] for r in rows if r["status"] == "outcome"],
                         ["unverified", "observed"])

    def test_unknown_receipt_and_single_step_do_not_continue(self):
        for receipt, steps in (({"status": "click_outcome_unknown"}, 0),
                               ({"status": "revision_mismatch"}, 1)):
            with self.subTest(receipt=receipt, steps=steps):
                code, revisions, _, resets = self.run_bridge([view(1)], [receipt], steps=steps)
                self.assertEqual((code, revisions, resets), (1, [1], 0))

    def test_resynchronization_stops_on_another_run(self):
        code, revisions, rows, resets = self.run_bridge(
            [view(1), view(2, run="different")], [host.ObservationChanged("局面已更新")])
        self.assertEqual((code, revisions, resets), (1, [1], 0))
        self.assertFalse(any(row["status"] == "resynchronized" for row in rows))

    def test_resume_starts_from_last_confirmed_synchronization(self):
        events = [dict(status="dispatch_started", ticket="old", action={"op": "discard"}),
                  dict(status="resynchronized", identity=view(2)["identity"])]
        # A plain directory under the test tree behaves the same on every
        # sandbox; TemporaryDirectory's restrictive ACL does not.
        temporary = Path(__file__).resolve().parent / ("tmp-" + uuid4().hex[:8])
        temporary.mkdir()
        try:
            log = temporary / "history.jsonl"
            log.write_text("\n".join(map(json.dumps, events)), encoding="utf8")
            self.assertEqual(bridge.restore_live_policy(log, Mock(), Path("100-200"), Mock(), view(3)), 0)
            with self.assertRaises(bridge.Unavailable):
                bridge.restore_live_policy(log, Mock(), Path("100-200"), Mock(), view(3, run="different"))
        finally:
            shutil.rmtree(temporary, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
