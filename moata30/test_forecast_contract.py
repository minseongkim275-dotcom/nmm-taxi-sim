"""be-forecast.v0.1 regression on the 01 example files. No SUMO, no simulator imports."""

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from .forecast_lab import baseline, contract, exchange, targets

ROOT = Path(os.environ.get("MOATA_ROOT", Path.home() / "Documents/모아타"))
BE = ROOT / "배차시스템/moata-be-v0.1"
T = "2026-12-24T13:00:00Z"
needs_be = unittest.skipUnless(BE.is_dir(), "01 예시 자료가 없는 컴퓨터")


def load(name):
    return json.loads((BE / name).read_text(encoding="utf-8"))


class ClockTest(unittest.TestCase):
    def test_simulation_seconds_map_to_utc_and_back(self):
        clock = contract.Clock("2026-12-24T12:30:00Z")
        self.assertEqual(clock.at(1800), T)
        self.assertEqual(clock.sim(T), 1800)

    def test_fractional_seconds_become_known_at_the_next_whole_second(self):
        self.assertEqual([contract.known_at(x) for x in (304.0, 304.01, 304.99)], [304, 305, 305])

    def test_half_seconds_round_up_in_the_contract_median(self):
        self.assertEqual(contract.median_seconds([70, 81]), 76)
        self.assertIsNone(contract.median_seconds([]))


@needs_be
class SchemaTest(unittest.TestCase):
    def test_originals_pass(self):
        self.assertIsNone(contract.problem_b_to_e(load("b_to_e.json")))
        self.assertIsNone(contract.problem_e_to_b(load("e_to_b.json")))

    def variants(self):
        def b(f):
            rows = load("b_to_e.json"); f(rows); return "b_to_e", rows

        def e(f):
            rows = load("e_to_b.json"); f(rows); return "e_to_b", rows

        return dict(
            b_null=b(lambda r: r[1].update(new_people=None)),
            b_bool=b(lambda r: r[1].update(new_people=True)),
            b_negative=b(lambda r: r[0].update(free_bays=-1)),
            b_float=b(lambda r: r[0].update(free_bays=1.5)),
            b_extra=b(lambda r: r[0].update(run_id="R")),
            b_missing=b(lambda r: r[0].pop("is_closed")),
            b_seconds=b(lambda r: r[0].update(bucket_at="2026-12-24T13:00:01Z")),
            b_zone=b(lambda r: r[0].update(zone_id="D")),
            b_twice=b(lambda r: r.__setitem__(1, copy.deepcopy(r[0]))),
            b_empty=b(lambda r: r.clear()),
            e_version=e(lambda r: r[1].update(contract_version="be-forecast.v0.2")),
            e_order=e(lambda r: r[1]["forecasts"].reverse()),
            e_one=e(lambda r: r[1]["forecasts"].pop()),
            e_source=e(lambda r: r[1].update(source="MOCK")),
            e_zero_q=e(lambda r: r[1]["forecasts"][0].update(capacity_people_per_min=0)),
            e_null_w=e(lambda r: r[1]["forecasts"][0].update(waiting_people=None)),
            e_free_flow=e(lambda r: r[1]["entrance_observations"][0].update(free_flow_seconds=0)),
            e_level=e(lambda r: r[1]["forecasts"][0].update(congestion_level="FULL")),
            e_wait=e(lambda r: r[1]["forecasts"][0].update(wait_seconds=301)),
            e_travel=e(lambda r: r[1]["forecasts"][0]["entrances"][0].update(travel_seconds=None)),
        )

    def test_structural_errors_are_rejected_like_the_official_schema(self):
        cache = Path.home() / "Library/Caches/moata-dispatch/schema-py39-v1"
        sys.path.insert(0, str(cache))
        try:
            from jsonschema import Draft202012Validator as V
        except ImportError:
            self.skipTest("jsonschema 캐시 없음")
        finally:
            sys.path.remove(str(cache))
        check = dict(b_to_e=contract.problem_b_to_e, e_to_b=contract.problem_e_to_b)
        for name, (kind, rows) in self.variants().items():
            with self.subTest(name):
                official = list(V(load(kind + ".schema.json")).iter_errors(rows))
                self.assertTrue(official, "공식 스키마가 거부해야 하는 변형")
                self.assertIsNotNone(check[kind](rows))

    def test_relations_beyond_the_schema(self):
        def bad(change):
            rows = load("e_to_b.json"); change(rows); return contract.problem_e_to_b(rows)

        self.assertIn("목표 시각", bad(lambda r: r[1]["forecasts"][0].update(target_at="2026-12-24T13:06:00Z")))
        self.assertIn("누적 신규", bad(lambda r: r[1]["forecasts"][1].update(new_request_people=5)))
        self.assertIn("진입로", bad(lambda r: r[1]["entrance_observations"].append(dict(r[1]["entrance_observations"][0]))))
        self.assertIn("혼합", bad(lambda r: r[0].update(show_id="SHOW-02")))
        self.assertIn("등급", bad(lambda r: r[1]["forecasts"][0].update(congestion_level="HIGH")))
        self.assertIn("산식", bad(lambda r: r[1]["forecasts"][0].update(wait_seconds=360)))
        rows = load("b_to_e.json")
        rows[1]["waiting_people"] += 1
        self.assertIn("인원", contract.problem_b_to_e(rows))
        rows = load("b_to_e.json")
        rows[1]["provisional_people"] = rows[1]["unassigned_people"] + 1
        self.assertIn("인원", contract.problem_b_to_e(rows))


@needs_be
class TargetRegressionTest(unittest.TestCase):
    """The four example files must follow from the two raw ones."""

    def setUp(self):
        self.minutes = contract.read_csv(BE / "training/zone_minutes.csv")
        self.passages = contract.read_csv(BE / "training/entrance_passages.csv")
        self.zone = contract.read_csv(BE / "training/zone_targets.csv")
        self.road = contract.read_csv(BE / "training/entrance_targets.csv")

    def test_row_counts_and_headers(self):
        self.assertEqual([len(x) for x in (self.minutes, self.zone, self.passages, self.road)], [75, 3, 19, 3])
        for name, columns in contract.CSV_COLUMNS.items():
            with (BE / "training" / name).open(encoding="utf-8") as source:
                self.assertEqual(source.readline().strip().split(","), columns)

    def test_zone_targets_are_reproduced(self):
        for want in self.zone:
            got = targets.zone_target(self.minutes, want["zone_id"], T)
            self.assertEqual({k: got[k] for k in got}, {k: want[k] for k in got})

    def test_entrance_targets_are_reproduced_and_unobserved_stays_blank(self):
        for want in self.road:
            got = targets.entrance_target(self.passages, want["entrance_id"], T, sensor=want["zone_id"] != "C")
            self.assertEqual(got, {k: want[k] for k in got})


@needs_be
class BaselineTest(unittest.TestCase):
    def predict(self, minutes=None, passages=None):
        entrances = [
            dict(zone_id=z, entrance_id=f"{z}-IN-1", free_flow_seconds=60) for z in "ABC"
        ]
        return baseline.predict(
            load("b_to_e.json"),
            minutes if minutes is not None else contract.read_csv(BE / "training/zone_minutes.csv"),
            passages if passages is not None else contract.read_csv(BE / "training/entrance_passages.csv"),
            T,
            entrances=entrances,
        )

    def test_01_table(self):
        rows = {r["zone_id"]: r for r in self.predict()}
        self.assertIsNone(contract.problem_e_to_b(list(rows.values())))
        want = dict(A=(24, 48, 54, 54, 100, 100), B=(8, 16, 12, 12, 70, 70), C=(12, 24, 27, 27, None, None))
        for zone, values in want.items():
            f5, f10 = rows[zone]["forecasts"]
            got = (
                f5["new_request_people"], f10["new_request_people"],
                f5["waiting_people"], f10["waiting_people"],
                f5["entrances"][0]["travel_seconds"], f10["entrances"][0]["travel_seconds"],
            )
            self.assertEqual(got, values)

    def test_later_rows_do_not_change_the_prediction(self):
        minutes = contract.read_csv(BE / "training/zone_minutes.csv")
        passages = contract.read_csv(BE / "training/entrance_passages.csv")
        before = self.predict(minutes, passages)
        for row in minutes:
            if row["bucket_at"] > T:
                row["new_people"] = 999
        for row in passages:
            if row["exited_at"] and row["exited_at"] > T:
                row["exited_at"] = "2026-12-24T15:00:00Z"
        self.assertEqual(self.predict(minutes, [p for p in passages if p["entered_at"] <= T]), before)

    def test_a_missing_minute_leaves_the_sum_unknown(self):
        minutes = [
            r for r in contract.read_csv(BE / "training/zone_minutes.csv")
            if not (r["zone_id"] == "B" and r["bucket_at"] == "2026-12-24T12:58:00Z")
        ]
        rows = {r["zone_id"]: r for r in self.predict(minutes)}
        self.assertIsNone(rows["B"]["forecasts"][0]["new_request_people"])
        self.assertEqual(rows["A"]["forecasts"][0]["new_request_people"], 24)

    def test_command_line_runs_without_the_simulator(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = Path(tmp) / "kit"
            baseline.copy_kit(kit)
            out = Path(tmp) / "result.json"
            subprocess.run(
                ["/usr/bin/python3", "-B", "-m", "moata_e_kit", "predict",
                 "--input", str(BE / "b_to_e.json"), "--as-of", T,
                 "--history", str(BE / "training/zone_minutes.csv"),
                 "--passages", str(BE / "training/entrance_passages.csv"), "--output", str(out)],
                cwd=kit, check=True, env={"PATH": "/usr/bin"},
            )
            rows = json.loads(out.read_text(encoding="utf-8"))
            self.assertIsNone(contract.problem_e_to_b(rows))
            self.assertEqual(rows[1]["forecasts"][1]["new_request_people"], 16)


@needs_be
class CacheTest(unittest.TestCase):
    def setUp(self):
        self.rows = load("e_to_b.json")
        self.cache = exchange.ForecastCache("R01")

    def shifted(self, minutes, suffix):
        rows = copy.deepcopy(self.rows)
        for row in rows:
            row["forecast_id"] += suffix
            for key in ("as_of", "valid_until"):
                row[key] = contract.shift(row[key], 60 * minutes)
            for f in row["forecasts"]:
                f["target_at"] = contract.shift(f["target_at"], 60 * minutes)
        return rows

    def test_valid_for_119_seconds_and_expired_from_120(self):
        self.assertTrue(self.cache.offer(self.rows, "2026-12-24T13:00:07Z").accepted)
        for second, valid in ((119, True), (120, False), (121, False)):
            now = contract.shift(T, second)
            self.assertEqual(self.cache.get("SHOW-01", "B", now) is not None, valid)

    def test_not_visible_before_it_arrives(self):
        self.cache.offer(self.rows, "2026-12-24T13:00:07Z")
        self.assertIsNone(self.cache.get("SHOW-01", "B", "2026-12-24T13:00:06Z"))

    def test_resending_does_not_extend_validity(self):
        self.cache.offer(self.rows, "2026-12-24T13:00:07Z")
        self.assertEqual(self.cache.offer(self.rows, "2026-12-24T13:01:50Z").reason, "DUPLICATE")
        self.assertIsNone(self.cache.get("SHOW-01", "B", "2026-12-24T13:02:00Z"))

    def test_same_id_with_other_content_is_quarantined(self):
        self.cache.offer(self.rows, "2026-12-24T13:00:07Z")
        rows = copy.deepcopy(self.rows)
        rows[1]["forecasts"][0]["free_bays"] = 0
        self.assertEqual(self.cache.offer(rows, "2026-12-24T13:00:09Z").reason, "ID_CONFLICT")
        self.assertEqual(self.cache.get("SHOW-01", "B", "2026-12-24T13:00:10Z")["forecasts"][0]["free_bays"], 4)

    def test_late_older_result_and_partial_update(self):
        self.cache.offer(self.shifted(1, "-n")[1:2], "2026-12-24T13:01:05Z")
        self.cache.offer(self.rows, "2026-12-24T13:01:06Z")
        now = "2026-12-24T13:01:10Z"
        self.assertEqual(self.cache.get("SHOW-01", "B", now)["as_of"], "2026-12-24T13:01:00Z")
        self.assertEqual(self.cache.get("SHOW-01", "A", now)["as_of"], T)

    def test_future_mixed_and_broken_bundles_change_nothing(self):
        self.cache.offer(self.rows, "2026-12-24T13:00:07Z")
        mixed = copy.deepcopy(self.rows)
        mixed[1] = self.shifted(1, "-n")[1]
        for rows, reason in ((self.shifted(1, "-n"), "FUTURE"), (mixed, "INVALID"), ("x", "INVALID")):
            self.assertEqual(self.cache.offer(rows, "2026-12-24T13:00:20Z").reason, reason)
        self.assertEqual(self.cache.get("SHOW-01", "B", "2026-12-24T13:00:30Z")["as_of"], T)

    def test_publish_is_atomic_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = exchange.publish(Path(tmp), "R01", "SHOW-01", T, "b_to_e.json", load("b_to_e.json"))
            self.assertEqual(path.parent.name, "20261224T130000Z")
            self.assertEqual([p.name for p in path.parent.iterdir()], ["b_to_e.json"])
            with self.assertRaises(FileExistsError):
                exchange.publish(Path(tmp), "R01", "SHOW-01", T, "b_to_e.json", load("b_to_e.json"))


if __name__ == "__main__":
    unittest.main()
