"""Run only this experiment's offline unit tests, from either directory."""

import json
import os
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent


class SettingsTest(unittest.TestCase):
    def test_experiment_intervals(self):
        settings = json.loads((HERE / "settings.json").read_bytes())
        self.assertEqual(
            sum(settings[k] for k in ("warmup_s", "demand_s", "drain_s")), settings["end_s"]
        )
        self.assertEqual([settings[k] for k in ("step_s", "dispatch_s", "interval_s")], [1, 5, 60])
        self.assertTrue(set(settings["pilot_seeds"]).isdisjoint(settings["holdout_seeds"]))

    def test_gate_walk_times_and_supply_are_consistent(self):
        settings = json.loads((HERE / "settings.json").read_bytes())
        total = sum(b[2] for b in settings["distance_bands"].values())
        self.assertEqual(total, settings["supplies"]["normal"])
        for gates in settings["gate_counts"].values():
            self.assertEqual(sum(sum(wave) for wave in gates.values()), total)
            for gate in gates:
                self.assertEqual(settings["walk_s"][gate].keys(), settings["curbs"].keys())
                self.assertTrue(
                    all(0 < s <= settings["max_walk_s"] for s in settings["walk_s"][gate].values())
                )


if __name__ == "__main__":
    python = HERE / ".venv/bin/python"
    if python.exists():
        os.chdir(HERE.parent)
        os.execv(
            python, [str(python), "-B", "-m", "unittest", "discover", "-s", "moata30", "-t", "."]
        )
    print(
        "설치 전에는 설정 단위 테스트만 실행합니다. 전체 30km 단위 테스트 준비는 bash start.command --setup-only"
    )
    unittest.main()
