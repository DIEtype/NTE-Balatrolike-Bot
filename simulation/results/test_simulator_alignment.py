"""Regression checks for scoring, copies and the die in the local arena runtime."""
from copy import deepcopy
from pathlib import Path
from random import Random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from arena import get_runner

get_runner(ROOT / "candidate/v108.py")
from campaign import new_card
from card_campaign import CardCampaign
from card_events import settlement
from card_model import abilities
from dice_exchange import scores
from simulator import HALF_INT32_MIN, INT32_MAX, blind_score_after, rounded


def play(cards):
    env = CardCampaign(1)
    env.s["rack"] = [new_card(name, str(i)) for i, name in enumerate(cards)]
    env.s["cash"] = 80
    env.step(("start",))
    board = env.s["board"]
    board["buildings"] = [dict(CardID="OneCafe", InstanceID="cafe", GridX=2, GridY=2,
                               OwnFlow=20, AttachEffects=[])]
    board["hand"] = []
    return env


class AlignmentTests(unittest.TestCase):
    def test_arena_loads_local_rules(self):
        for name in ("simulator", "campaign", "card_campaign", "card_model", "card_events"):
            self.assertEqual(Path(sys.modules[name].__file__).resolve().parent, ROOT / "simulator")

    def test_copy_stops_at_next_copy_and_keeps_own_edition(self):
        board = play(["GrandOpening", "Blueprint", "Brainstorm"]).s["board"]
        original, outer, inner = board["rack"]
        original["AttachEffects"] = [13]
        outer["AttachEffects"] = [11]
        self.assertEqual(list(abilities(board["rack"])), [(original, original), (inner, original)])
        steps = []
        settlement(board, Random(0), score_steps=steps)
        active = [(s["HighlightJokerInstanceID"], s["Op"], s["Value"])
                  for s in steps if "HighlightJokerInstanceID" in s]
        self.assertEqual([s[0] for s in active if s[1:] == (2, 1.5)], [original["InstanceID"]])
        self.assertIn((outer["InstanceID"], 1, 50), active)
        original["boss_sealed"] = True
        self.assertEqual(list(abilities(board["rack"])), [])

    def test_late_copy_of_paid_investment(self):
        board = play(["BigSpender", "Blueprint"]).s["board"]
        # Isolate the investment from building income, which enters the same wallet.
        board["buildings"] = []
        steps = []
        settlement(board, Random(0), score_steps=steps)
        self.assertEqual(board["Money"], 70)
        self.assertEqual(sum(s.get("Value") == 2.5 for s in steps), 1)
        board["rack"].reverse()
        board["settlements"] = 1
        steps = []
        settlement(board, Random(0), score_steps=steps)
        self.assertEqual(board["Money"], 70)
        self.assertEqual(sum(s.get("Value") == 2.5 for s in steps), 2)

    def test_die_samples_and_forecast_bounds(self):
        board = play(["ViralHit"]).s["board"]
        rolls = []
        for seed in range(64):
            steps = []
            settlement(deepcopy(board), Random(seed), score_steps=steps)
            rolls.append(next(s["Value"] for s in steps if s.get("SourceID") == "ViralHit"))
        self.assertTrue(all(0 <= roll <= 3 for roll in rolls))
        self.assertGreater(len(set(rolls)), 4)
        low, mid, high = scores(board, True)
        self.assertLess(low, mid)
        self.assertLess(mid, high)
        self.assertLessEqual(abs(2 * mid - low - high), 2)

    def test_historical_conversions_and_bookings(self):
        self.assertEqual(rounded(1_135_897_725), 1_135_897_725)
        self.assertEqual(rounded(1_075_095_634.25, legacy_half_range=True), HALF_INT32_MIN)
        self.assertEqual(blind_score_after(1_219_017_427, 1_135_897_725), INT32_MAX)
        self.assertEqual(blind_score_after(1_149_423_437, HALF_INT32_MIN), 75_681_613)
        self.assertEqual(blind_score_after(75_681_613, HALF_INT32_MIN), 0)

    def test_cap_in_normal_campaign_and_finish_with_a_play_left(self):
        env = play([])
        board = env.s["board"]
        env.s.update(act=24, blind=2, boss="SectorDebt")
        self.assertEqual(env.target(), INT32_MAX)
        board.update(BlindTargetScore=INT32_MAX, CurrentBlindScore=INT32_MAX-1, PlaysLeft=2)
        after, points, _, _ = env.step(("settle",))
        self.assertGreater(points, 1)
        self.assertEqual(after["board"]["CurrentBlindScore"], INT32_MAX)
        self.assertEqual(after["board"]["PlaysLeft"], 1)
        self.assertIn(("finish",), env.legal_actions())
        self.assertEqual(env.step(("finish",))[0]["phase"], "reward")

    def test_out_of_range_is_marked(self):
        board = play([]).s["board"]
        board["buildings"][0]["PermanentChipsBonus"] = INT32_MAX + 1
        result = settlement(board, Random(0))
        self.assertTrue(result["unverified_score_overflow"])
        self.assertEqual(result["score"], HALF_INT32_MIN)


if __name__ == "__main__":
    unittest.main()
