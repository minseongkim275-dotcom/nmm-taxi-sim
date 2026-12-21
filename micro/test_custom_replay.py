import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from micro import replay


def write_outputs(folder, decisions=()):
    (folder / "poses.xml").write_text("""<fcd-export><timestep time="450.0">
        <vehicle id="cab" lane="fromE_1" type="taxi" x="12" y="2" pos="4.4" speed="0"/>
        <person id="p0" x="12" y="5" speed="1" edge="toW"/>
        </timestep></fcd-export>""")
    (folder / "decisions.json").write_text(json.dumps(decisions))


class CustomReplayTest(unittest.TestCase):
    @patch("micro.replay.simulate")
    def test_rejects_invalid_requests_before_simulation(self, simulate):
        for policy in ("liveC", "a", "B ", "", None, []):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                replay.build_replay(policy, 500)
        for people in (0, -1, 1001, "7", True, 1.0, None):
            with self.subTest(people=people), self.assertRaises(ValueError):
                replay.build_replay("B", people)
        simulate.assert_not_called()

    def test_runs_selected_scenario_and_returns_clip_in_memory(self):
        events = [{"time": t} for t in (30, 449, 450, 750, 751)]
        for policy, (rule, scale) in replay.SCENARIOS.items():
            with self.subTest(policy=policy), patch("micro.replay.simulate") as simulate:
                simulate.side_effect = lambda folder, **kwargs: write_outputs(folder, events)
                data = replay.build_replay(policy, 1000)
                folder = simulate.call_args.args[0]
                simulate.assert_called_once_with(
                    folder, seed=7, policy=rule, scale=scale, people=1000, clip=(450, 750)
                )
                self.assertFalse(folder.exists())
                self.assertEqual(data["policy"], policy)
                self.assertEqual(data["people"], 1000)
                self.assertEqual(data["seed"], 7)
                self.assertEqual((data["start"], data["end"], data["step"]), (450, 750, 0.5))
                self.assertEqual(data["persons"][0]["track"], [[450, 12, 5, 0]])
                lane = data["vehicles"][0]["track"][0][1]
                self.assertEqual(data["lanes"][lane]["id"], "fromE_1")
                if rule == "live":
                    self.assertEqual(data["decisions"], events[1:4])
                else:
                    self.assertNotIn("decisions", data)

    @patch("micro.replay.simulate")
    def test_live_clip_before_first_request_has_no_decision(self, simulate):
        simulate.side_effect = lambda folder, **kwargs: write_outputs(folder)
        data = replay.build_replay("live", 1)
        self.assertEqual(data["people"], 1)
        self.assertEqual(data["decisions"], [])

    @patch("micro.replay.simulate")
    def test_default_demand_matches_canonical_export(self, simulate):
        simulate.side_effect = lambda folder, **kwargs: write_outputs(folder, [{"time": 400}])
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            filename = folder / "scenario.json"
            write_outputs(folder, [{"time": 400}])
            replay.export(folder, "live", filename)
            canonical = json.loads(filename.read_text())
            self.assertEqual(canonical["people"], 500)
            self.assertEqual(canonical, replay.build_replay("live", 500))
            write_outputs(folder)
            with self.assertRaisesRegex(ValueError, "Missing TraCI decision log"):
                replay.export(folder, "live", filename)
