"""Optional screenshot / CityPaver routes must never poison the legal actions."""
import sys
from pathlib import Path
import shutil
from threading import Event
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "trainer"))

import n10_run
import policy_bridge
import policy_bridge_packs
import policy_bridge_state
import runtime_paths
import strategy_contract


def live_view(phase=2):
    return {"identity": {"phase": phase, "revision": 1, "host": "100-200",
                         "ticket": "a" * 32, "read_status": "ok", "run_id": "run"},
            "board": {"geometry_known": True}, "capabilities": [], "pack": {}, "shop": {},
            "live_optional_routes": True}


class OptionalRouteTests(unittest.TestCase):
    def add(self, document, *, helper, citypaver):
        with patch.object(policy_bridge, "visual_helper_ready", return_value=helper), \
             patch.object(policy_bridge, "citypaver_installed", return_value=citypaver):
            policy_bridge.add_optional_capabilities(document)

    def test_target_effect_is_always_available(self):
        # The collector submits the targeted empower request itself, so the
        # action must stay in the legal set without helper or CityPaver.
        document = live_view()
        self.add(document, helper=False, citypaver=False)
        self.assertIn("target_effect", document["capabilities"])

    def test_citypaver_does_not_change_the_target_route(self):
        document = live_view()
        self.add(document, helper=False, citypaver=True)
        self.assertIn("target_effect", document["capabilities"])

    def test_land_requires_the_screenshot_helper(self):
        document = live_view(phase=4)
        self.add(document, helper=False, citypaver=True)
        self.assertNotIn("buy_high_value_plot", document["capabilities"])
        self.add(document, helper=True, citypaver=False)
        self.assertIn("buy_high_value_plot", document["capabilities"])

    def test_replays_keep_their_recorded_action_space(self):
        document = live_view()
        document.pop("live_optional_routes")
        with patch.object(policy_bridge, "visual_helper_ready", return_value=False), \
             patch.object(policy_bridge, "citypaver_installed", return_value=False):
            policy_bridge.add_optional_capabilities(document)
        self.assertIn("target_effect", document["capabilities"])

    def test_targeted_use_translates_without_helper(self):
        document = live_view()
        document["identity"].update(revision=5, ticket="a" * 32, read_status="ok")
        document["visual_helper"] = False
        document["capabilities"] = ["target_effect"]
        document["board"].update(
            hand=[{"id": "1" * 32, "card": "Renovate", "name": "翻新", "empower_type": "Renovate"}],
            buildings=[{"id": "2" * 32, "name": "Metro"}])
        action = ("use", "1" * 32, "2" * 32)
        request = policy_bridge_state.translate(document, action, {action})
        self.assertEqual(request["op"], "target_effect")
        self.assertEqual(request["arguments"], ["1" * 32, "2" * 32])

    def test_use_empower_is_a_bound_manual_command(self):
        document = {"identity": {"revision": 5, "host": "100-200",
                                 "ticket": "b" * 32, "read_status": "ok"},
                    "capabilities": []}
        request = strategy_contract.action_request(document, "use_empower", "1" * 32, "2" * 32)
        self.assertEqual((request["op"], request["arguments"]),
                         ("use_empower", ["1" * 32, "2" * 32]))
        self.assertEqual(request["expected_host"], "100-200")


class CityPaverManifestTests(unittest.TestCase):
    def test_manifest_presence_is_the_signal(self):
        from uuid import uuid4
        base = Path(__file__).resolve().parent / ("tmp-" + uuid4().hex[:8])
        try:
            plugin = base / "Anomaly/plugins/b1ank.city-paver"
            plugin.mkdir(parents=True)
            (plugin / "manifest.json").write_text('{"id":"b1ank.city-paver"}', encoding="utf-8")
            with patch.object(runtime_paths, "ANOMALY_ROOT", base):
                runtime_paths.citypaver_installed.cache_clear()
                self.assertTrue(runtime_paths.citypaver_installed())
        finally:
            runtime_paths.citypaver_installed.cache_clear()
            shutil.rmtree(base, ignore_errors=True)

    def test_absent_manifest_means_no_route(self):
        from uuid import uuid4
        base = Path(__file__).resolve().parent / ("tmp-" + uuid4().hex[:8])
        base.mkdir()
        try:
            with patch.object(runtime_paths, "ANOMALY_ROOT", base):
                runtime_paths.citypaver_installed.cache_clear()
                self.assertFalse(runtime_paths.citypaver_installed())
        finally:
            runtime_paths.citypaver_installed.cache_clear()
            shutil.rmtree(base, ignore_errors=True)


class TargetEffectDispatchTests(unittest.TestCase):
    def action(self):
        return {"op": "target_effect", "arguments": ["1" * 32, "2" * 32],
                "effect_type": "Traffic", "expected_revision": 1,
                "expected_host": "100-200", "observation_ticket": "a" * 32}

    def view(self):
        return {"identity": {"host": "100-200", "revision": 1, "ticket": "a" * 32},
                "pack": {}, "board": {}, "capabilities": []}

    def dispatch(self, receipts, fallback=None):
        patches = [patch.object(policy_bridge_packs, "check_current", return_value={}),
                   patch.object(n10_run, "collector_receipt", side_effect=receipts)]
        if fallback is not None:
            patches.append(patch.object(policy_bridge_packs, "target_effect_fallback", fallback))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return policy_bridge_packs.dispatch(Path("100-200"), self.view(), self.action(),
                                            None, Event(), "t" * 32)

    def test_direct_empower_request_is_preferred(self):
        result = self.dispatch([{"status": "empower_allowed"},
                                {"status": "confirmed", "before_revision": 1}])
        self.assertEqual(result["route"], "empower_request")
        self.assertEqual(result["status"], "confirmed")

    def test_rejected_target_is_not_sent(self):
        result = self.dispatch([{"status": "empower_rejected"}])
        self.assertEqual(result["status"], "not_sent")
        self.assertEqual(result["route"], "empower_preflight")

    def test_old_collector_falls_back(self):
        sentinel = {"status": "confirmed", "route": "fallback"}
        result = self.dispatch([{"status": "unsupported_op"}], fallback=lambda *a: sentinel)
        self.assertIs(result, sentinel)

    def test_failed_empower_submit_is_not_reported_as_success(self):
        result = self.dispatch([{"status": "empower_allowed"},
                                {"status": "unsupported_op"}])
        self.assertEqual(result["status"], "not_sent")
        self.assertEqual(result["route"], "empower_request")


class TargetEffectOutcomeTests(unittest.TestCase):
    def board(self, flow, hand, *, plays=2, discards=1, observed=True):
        return {"observed": {"hand": observed, "buildings": observed},
                "hand": [{"id": uid, "card": card} for uid, card in hand],
                "buildings": [{"id": "2" * 32, "OwnFlow": flow}],
                "plays": plays, "discards": discards}

    def action(self):
        return {"op": "target_effect", "arguments": ["1" * 32, "2" * 32],
                "effect_type": "Traffic"}

    def test_flow_increase_and_card_leaving_hand_is_observed(self):
        result = policy_bridge_packs.outcome(
            {"board": self.board(3, [("1" * 32, "Traffic")])},
            {"board": self.board(7, [])}, self.action())
        self.assertEqual(result["status"], "observed")
        self.assertEqual((result["before_flow"], result["after_flow"]), (3, 7))

    def test_unchanged_flow_is_not_observed(self):
        result = policy_bridge_packs.outcome(
            {"board": self.board(3, [("1" * 32, "Traffic")])},
            {"board": self.board(3, [])}, self.action())
        self.assertEqual(result["status"], "unverified")

    def test_consumed_play_is_not_observed(self):
        result = policy_bridge_packs.outcome(
            {"board": self.board(3, [("1" * 32, "Traffic")], plays=2)},
            {"board": self.board(7, [], plays=1)}, self.action())
        self.assertEqual(result["status"], "unverified")

    def test_unobserved_hand_is_not_observed(self):
        result = policy_bridge_packs.outcome(
            {"board": self.board(3, [("1" * 32, "Traffic")])},
            {"board": self.board(7, [], observed=False)}, self.action())
        self.assertEqual(result["status"], "unverified")


def control(name, *, owner="ShopChooseCard", window="BPUI_BalatroLikeShopMain_C_1",
            key=None, category=1, reasons=()):
    return {"name": name, "owner": owner, "window": window, "key": key or name,
            "category": category, "reasons": list(reasons), "land": False}


class PackControlTests(unittest.TestCase):
    def catalog(self, owner, window):
        return {"controls": [
            control("Button_OpenPack", owner=owner, window=window),
            control("Button_Confirm", owner=owner, window=window),
            control("BPUI_BalatroLikePackChoiceItem_C_0", owner=owner, window=window),
            control("BPUI_BalatroLikePackChoiceItem_C_1", owner=owner, window=window)]}

    def test_strict_catalog_still_binds(self):
        controls = n10_run.pack_controls(self.catalog("ShopChooseCard", "BPUI_BalatroLikeShopMain_C_1"))
        self.assertTrue(controls["opener"])
        self.assertTrue(controls["confirm"])
        self.assertEqual(len(controls["items"]), 2)

    def test_renamed_owner_and_window_still_bind(self):
        controls = n10_run.pack_controls(self.catalog("BalatroShopChoose", "BPUI_ShopMain_C_2"))
        self.assertTrue(controls["opener"])
        self.assertTrue(controls["confirm"])
        self.assertEqual(len(controls["items"]), 2)

    def test_ambiguous_opener_is_not_guessed(self):
        catalog = self.catalog("BalatroShopChoose", "BPUI_ShopMain_C_2")
        catalog["controls"].append(control("Button_OpenPack", owner="BalatroShopChoose",
                                           window="BPUI_ShopMain_C_2", key="second"))
        self.assertFalse(n10_run.pack_controls(catalog)["opener"])

    def test_pack_gap_names_what_is_missing(self):
        message = policy_bridge.pack_gap({"pack": {"id": "p" * 32, "candidates": None},
                                          "capabilities": []})
        self.assertIn("未定位", message)
        self.assertIn("未取得", message)


if __name__ == "__main__":
    unittest.main()
