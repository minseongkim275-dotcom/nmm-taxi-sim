"""Input availability, label validity and the frozen tables of one run. No SUMO."""

import random
from types import SimpleNamespace
import unittest

from .forecast_lab import contract, dataset, detectors, ledger, quality, targets
from .test_forecast_ledger import BAYS, CLOCK

IDS = dict(scenario_id="S", run_id="R", show_id="SHOW")
ROADS = [dict(zone_id="B", entrance_id="B-IN-1", free_flow_seconds=20)]


def book(rows):
    p = detectors.PassageBook({"B-IN-1": dict(zone_id="B", allowed_edges=["up"])})
    for name, a, z in sorted(rows, key=lambda r: r[1]):
        p.hit("B-IN-1", "in", name, a)
    for name, a, z in sorted(rows, key=lambda r: r[1]):
        if z:
            p.hit("B-IN-1", "out", name, z)
    return p


class RoadInputTest(unittest.TestCase):
    def test_live_rows_equal_the_replay_from_the_final_table(self):
        rng = random.Random(1)
        rows = [(f"v{i}", a, a + rng.uniform(5, 200)) for i, a in enumerate(rng.uniform(1, 3000) for _ in range(300))]
        p = book(rows)
        for t in range(300, 3001, 60):
            live = quality.road_rows(p, ROADS, CLOCK, t, [], IDS)[0]
            table = targets.road_inputs(p.table(CLOCK), "B-IN-1", CLOCK.at(t))
            for k, v in table.items():
                self.assertEqual(live[k], v)

    def test_sensor_gap_is_unknown_and_silence_is_zero(self):
        p = book([("a", 700, 730)])
        gap = [dict(entrance_id="B-IN-1", from_s=900, until_s=1000)]
        at = lambda t: quality.road_rows(p, ROADS, CLOCK, t, gap, IDS)[0]
        self.assertEqual([at(840)["entering_vehicle_count"], at(840)["observed_travel_seconds"]], [0, 30])
        self.assertIsNone(at(960)["entering_vehicle_count"])
        self.assertIsNone(at(1020)["entering_vehicle_count"])  # 재동기화 전
        self.assertEqual(at(1080)["entering_vehicle_count"], 0)
        self.assertIsNone(at(1080)["observed_travel_seconds"])
        self.assertEqual(at(1080)["reason"], "SENSOR_GAP")
        self.assertEqual(at(1320)["reason"], "NO_COMPLETIONS")
        self.assertAlmostEqual(at(960)["coverage_ratio"], 0.8)


def small_run(end=6000, **config):
    """A real ledger with calls every 40 seconds, half of them served."""
    from .forecast_lab import config as cfg

    b = ledger.Ledger("R", "E", "SHOW", CLOCK, BAYS)
    for i, t in enumerate(range(600, 4000, 40)):
        name = f"C{i}"
        b.add(t, "requested", name, headcount=1 + i % 3, preferred_zone_id="ABC"[i % 3], wait_limit_s=t + 900)
        if i % 2:
            b.add(t + 5, "assigned", name, zone_id="A", trip_id=name)
            b.add(t + 30, "boarded", name, trip_id=name)
    rng = random.Random(2)
    rows = [(f"v{i}", a, a + rng.uniform(15, 60)) for i, a in enumerate(rng.uniform(1, end - 80) for _ in range(600))]
    c = cfg.scenario(**config)
    return SimpleNamespace(
        events=b.events, passages=book(rows).table(CLOCK), config=c, end_s=end, entrances=ROADS, ids=IDS, folk=None
    )


class DatasetTest(unittest.TestCase):
    def test_every_scored_minute_has_one_row_and_a_reason_or_a_value(self):
        run = small_run()
        t = dataset.build(run)
        self.assertEqual(len(t["zone_targets.csv"]), 180)
        self.assertEqual(len(t["entrance_targets.csv"]), 60)
        self.assertEqual(len(t["zone_minutes.csv"]), 300)
        for row in t["label_quality.csv"]:
            self.assertEqual(row["valid"] == 1, row["reason"] is None)
        want = 180 * 4 + 60 * 2
        self.assertEqual(len(t["label_quality.csv"]), want)
        summary = dataset.coverage(t)
        self.assertEqual(sum(r["expected"] for r in summary), want)
        self.assertTrue(all(r["expected"] == r["valid"] + sum(r["missing"].values()) for r in summary))

    def test_labels_equal_the_ledger_truth(self):
        run = small_run()
        t = dataset.build(run)
        row = next(r for r in t["labels/zone.csv"] if r["zone_id"] == "B" and r["bucket_at"] == CLOCK.at(1200))
        want = sum(e["headcount"] for e in run.events if e["event_type"] == "requested"
                   and e["preferred_zone_id"] == "B" and 1200 < e["sim_s"] <= 1500)  # fmt: skip
        self.assertEqual(row["y_new_people_5m"], want)

    def test_a_short_run_censors_only_the_targets_it_did_not_see(self):
        t = dataset.build(small_run(end=3000))
        rows = {(r["bucket_at"], r["target"], r["horizon_min"]): r for r in t["label_quality.csv"] if r["zone_id"] == "B" and r["entrance_id"] is None}
        self.assertEqual(rows[CLOCK.at(2400), "new_people", 10]["valid"], 1)
        self.assertEqual(rows[CLOCK.at(2460), "new_people", 10]["reason"], "RIGHT_CENSORED")
        self.assertEqual(rows[CLOCK.at(2700), "new_people", 5]["valid"], 1)

    def test_lost_minutes_are_blank_inputs_but_keep_their_truth(self):
        t = dataset.build(small_run(report_gaps=[dict(zone_id="B", from_s=1200, until_s=1260)]))
        inputs = {(r["zone_id"], r["bucket_at"]): r for r in t["zone_inputs.csv"]}
        self.assertIsNone(inputs["B", CLOCK.at(1260)]["new_people"])
        self.assertIsNone(inputs["B", CLOCK.at(1500)]["new_people_5m"])
        self.assertIsNotNone(inputs["B", CLOCK.at(1560)]["new_people_5m"])
        self.assertIsNone(inputs["B", CLOCK.at(1560)]["new_people_15m"])
        self.assertIsNotNone(inputs["A", CLOCK.at(1500)]["new_people_5m"])
        valid = [r for r in t["label_quality.csv"] if r["zone_id"] == "B" and r["target"] == "new_people"]
        self.assertTrue(all(r["valid"] for r in valid))
        self.assertIn("INCOMPLETE_LEDGER", {r["reason"] for r in t["input_quality.csv"] if not r["observed"]})

    def test_inputs_never_contain_answers_or_hidden_columns(self):
        t = dataset.build(small_run())
        for name in ("zone_inputs.csv", "entrance_inputs.csv", "input_quality.csv", "context.csv"):
            for column in dataset.COLUMNS[name]:
                self.assertFalse(column.startswith("y_"), column)
                self.assertNotIn(column, ("exited_at", "outcome", "seed", "wall_s", "actual_end_s"))

    def test_changing_the_future_leaves_earlier_inputs_identical(self):
        a, b = small_run(), small_run()
        cut = 2400
        b.events = [e for e in b.events if e["sim_s"] <= cut]
        for p in b.passages:
            if p["closed_at"] and p["closed_at"] > CLOCK.at(cut):
                p.update(closed_at=CLOCK.at(5990), exited_at=None, outcome="DIVERTED")
        x, y = dataset.build(a), dataset.build(b)
        for name in ("zone_inputs.csv", "entrance_inputs.csv", "input_quality.csv"):
            early = [[r for r in t[name] if r["bucket_at"] <= CLOCK.at(cut)] for t in (x, y)]
            self.assertTrue(early[0])
            self.assertEqual(*early)

    def test_late_sources_appear_when_they_arrived(self):
        rows = dataset.context_at(
            [dict(feature_name="p", value=1, unit="명", observed_s=1500, available_s=1630),
             dict(feature_name="p", value=2, unit="명", observed_s=1800, available_s=1930)], 1620)  # fmt: skip
        self.assertEqual(rows, [])
        rows = dataset.context_at([dict(feature_name="p", value=1, unit="명", observed_s=1500, available_s=1630)], 1680)
        self.assertEqual([rows[0]["value"], rows[0]["age_s"]], [1, 180])
        old = dataset.context_at([dict(feature_name="p", value=1, unit="명", observed_s=1500, available_s=1630)], 2160)
        self.assertEqual([old[0]["value"], old[0]["quality_flag"]], [None, "STALE"])


if __name__ == "__main__":
    unittest.main()
