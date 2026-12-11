"""The hand tab must read the collector artifact, not the removed inbox."""
import json
from pathlib import Path
import shutil
import sys
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "trainer"))

import hand_inspect


class HandSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(__file__).resolve().parent / ("tmp-" + uuid4().hex[:8])
        self.base.mkdir()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.channel = self.base / "100-200"
        (self.channel / "hand").mkdir(parents=True)

    def artifact(self, ticket="a" * 32, **state):
        document = {
            "source": "research.balatro-hand", "ticket": ticket, "host": self.channel.name,
            "hand": [{"id": "1" * 32, "card": "StreetShop", "bIsSelected": True},
                     {"id": "2" * 32, "card": "Metro", "bIsSelected": False}],
            "state": {"revision": 9, "CurrentPhase": 2, "CurrentFloor": 4,
                      "PlaysLeft": 2, "DiscardsLeft": 1, "TotalScore": 500},
        }
        document["state"].update(state)
        (self.channel / "hand" / (ticket + ".json")).write_text(
            json.dumps(document, ensure_ascii=False), encoding="utf-8")
        return document

    def test_snapshot_is_built_from_the_collector_artifact(self):
        self.artifact()
        with patch.object(hand_inspect, "read_candidate_ids", return_value={"ticket": "a" * 32}):
            frame = hand_inspect.snapshot(self.channel, Event())
        self.assertEqual(frame["hand"], [{"id": "1" * 32, "card": "StreetShop"},
                                         {"id": "2" * 32, "card": "Metro"}])
        self.assertEqual(frame["selected"], ["1" * 32])
        self.assertEqual((frame["revision"], frame["phase"], frame["ante"], frame["floor"]),
                         (9, 2, 0, 4))
        self.assertEqual((frame["plays"], frame["discards"], frame["score"]), (2, 1, 500))
        self.assertEqual(hand_inspect.same_hand(frame, frame), True)

    def test_snapshot_rejects_a_mismatched_ticket(self):
        self.artifact()
        with patch.object(hand_inspect, "read_candidate_ids", return_value={"ticket": "b" * 32}):
            with self.assertRaises(ValueError):
                hand_inspect.snapshot(self.channel, Event())

    def test_component_cache_avoids_the_cli(self):
        (self.channel / "hand" / "component.txt").write_text("4 8", encoding="ascii")
        with patch.object(hand_inspect, "_component_from_cli") as cli:
            self.assertEqual(hand_inspect.candidate_reference(self.channel, Event()), (4, 8))
            cli.assert_not_called()

    def test_missing_tool_and_collector_is_actionable(self):
        with patch.object(hand_inspect, "ANOMALY_ROOT", self.base), \
             patch.object(hand_inspect, "_warm_component", return_value=False):
            with self.assertRaises(ValueError) as raised:
                hand_inspect.candidate_reference(self.channel, Event())
        message = str(raised.exception)
        self.assertIn("手牌采集", message)
        self.assertIn("tools", message.lower())

    def test_stale_component_forgets_the_cache(self):
        (self.channel / "hand" / "component.txt").write_text("4 8", encoding="ascii")
        with patch.object(hand_inspect, "_warm_component", return_value=False) as warm:
            with self.assertRaises(ValueError):
                hand_inspect.candidate_reference(self.channel, Event(), stale=(4, 8))
        self.assertTrue(warm.call_args.kwargs["forget"])

    def test_cli_is_skipped_when_anomaly_tools_are_absent(self):
        with patch.object(hand_inspect, "ANOMALY_ROOT", self.base):
            self.assertIsNone(hand_inspect._component_from_cli(self.channel, Event()))

    def test_empty_cache_without_tools_dispatches_read_only_discovery(self):
        folder = self.channel / "hand"

        class FakeCollector(Event):
            def wait(stop, timeout=None):
                request, = folder.glob("action.request.*")
                ticket = request.name.rsplit(".", 1)[-1]
                self.assertEqual(request.read_text(encoding="ascii"), f"{ticket} find_component -1\n")
                self.assertFalse(list(folder.glob("*.tmp")))
                (folder / "component.txt").write_text("4 8", encoding="ascii")
                (folder / f"{ticket}.action.json").write_text("{}", encoding="ascii")
                return False

        with patch.object(hand_inspect, "ANOMALY_ROOT", self.base):
            self.assertEqual(hand_inspect.candidate_reference(self.channel, FakeCollector()), (4, 8))
        self.assertEqual({p.name for p in folder.iterdir()}, {"component.txt"})

    def test_bad_cli_reply_still_tries_collector(self):
        with patch.object(hand_inspect, "_component_from_cli", side_effect=ValueError("bad directory")), \
             patch.object(hand_inspect, "_component_from_warm", return_value=(4, 8)):
            self.assertEqual(hand_inspect.candidate_reference(self.channel, Event()), (4, 8))

    def test_cancel_discovery_removes_the_unclaimed_request(self):
        class StopDuringWait(Event):
            def wait(self, timeout=None):
                self.set()
                return True

        with self.assertRaises(InterruptedError):
            hand_inspect._warm_component(self.channel, StopDuringWait())
        self.assertFalse(list((self.channel / "hand").iterdir()))


if __name__ == "__main__":
    unittest.main()
