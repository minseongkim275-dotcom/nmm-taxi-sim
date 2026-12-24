"""Missing evidence, passed berths and changed inputs never look like a normal run."""

import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import concert_report as report
from .build_map import fingerprint

NONE = dict(complete=True, rows=[], stalls=[])


def event(t, name, **extra):
    row = dict(t=t, event=name, taxi_id="taxi_1", request_id="r1", trip_no=1, zone="A")
    return dict(row, **extra)


def service(t=70):
    """One complete call at stand A."""
    names = ("assigned", "approaching", "passenger_arrived", "at_curb", "boarded", "departed", "dropped")
    first = event(t, "requested", taxi_id=None, zone=None, gate="A")
    return [first] + [event(t + i, name) for i, name in enumerate(names, 1)]


def missed(t=75):
    return event(t, "assignment_cancelled", reason="missed_curb")


def interval(start, samples=60, missing=0):
    return dict(start_s=start, samples=samples, taxi_missing_samples=missing)


def background(t, vehicles=5):
    return dict(t=float(t), vehicles=vehicles, halted=0, speed_kmh=30.0)


def codes(result):
    return [i["code"] for i in result["issues"]]


class StandTest(unittest.TestCase):
    def test_unknown_stops_are_not_complete(self):
        row = report.stand_table(service(), ["A"])["A"]
        self.assertEqual((row["stops_match"], row["complete"]), (None, False))

    def test_stops_must_equal_the_observed_arrivals(self):
        for stops, expected in ((0, False), (1, True), (2, False)):
            with self.subTest(stops):
                row = report.stand_table(service(), ["A"], {"A": stops})["A"]
                self.assertEqual((row["stops_match"], row["complete"]), (expected, expected))

    def test_missed_curb_is_listed_with_its_place(self):
        rows = report.missed_curbs([*service(), missed(), event(80, "assignment_cancelled", reason="x")])
        self.assertEqual(
            rows,
            [dict(t=75, request_id="r1", taxi_id="taxi_1", trip_no=1, zone="A", reason="missed_curb")],
        )


class MinutesTest(unittest.TestCase):
    def rows(self, intervals, events=(), stalls=(), samples=None, stands=None, eligible=True):
        stands = intervals if stands is None else stands
        zones = {"A": dict(by_interval=[dict(start_s=i["start_s"], samples=i["samples"]) for i in stands])}
        if samples is None:
            samples = dict(NONE, rows=[background(i["start_s"]) for i in intervals])
        return report.minutes(
            60, events, dict(intervals=intervals, stalls=stalls), dict(zones=zones), samples, eligible
        )

    def training(self, *args, **options):
        return [r["training"] for r in self.rows(*args, **options)]

    def test_only_full_minutes_are_used(self):
        rows = [interval(0, 59), interval(60), interval(120, 1)]
        self.assertEqual(self.training(rows), [False, True, False])
        self.assertEqual(self.training(rows, eligible=False), [False] * 3)

    def test_missing_observations_exclude_the_minute(self):
        one = [interval(60)]
        self.assertEqual(self.training([interval(60, missing=1)]), [False])
        self.assertEqual(self.training(one, stands=[interval(60, 59)]), [False])
        self.assertEqual(self.training(one, stands=[]), [False])
        self.assertEqual(self.training(one, samples=NONE), [False])
        self.assertEqual(self.training(one, samples=dict(NONE, rows=[background(60, 0)])), [False])

    def test_absent_sources_are_tolerated(self):
        rows = report.minutes(60, [event(61, "boarded")], None, None, NONE, True)
        self.assertEqual([(r["complete"], r["training"]) for r in rows], [(False, False)])

    def test_anomalies_exclude_only_their_minutes(self):
        rows = [interval(60), interval(120), interval(180)]
        stall = dict(start_s=60, last_s=130)
        self.assertEqual(self.training(rows, events=[missed(125)]), [True, False, True])
        self.assertEqual(self.training(rows, events=[event(61, "teleport")]), [False, True, True])
        self.assertEqual(self.training(rows, stalls=[stall]), [False, False, True])
        samples = dict(NONE, rows=[background(t) for t in (60, 120, 180)], stalls=[stall])
        got = self.rows(rows, samples=samples)
        self.assertEqual([r["stalled_background"] for r in got], [1, 1, 0])
        self.assertEqual([r["stalled_taxis"] for r in got], [0, 0, 0])
        self.assertEqual([r["training"] for r in got], [False, False, True])


class RunTest(unittest.TestCase):
    """write_run on a small folder with every file a finished run leaves."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.group = Path(temp.name)
        self.folder = self.make("strict")

    def make(self, condition):
        folder = self.group / condition
        folder.mkdir()
        (folder / "fleet.json").write_text("{}", encoding="utf-8")
        inputs = dict(sha256="same", files={"fleet.json": fingerprint(folder / "fleet.json")})
        starts = ((0, 59), (60, 60), (120, 1))
        values = {
            "run.json": dict(
                run_id=condition,
                scenario="concert5",
                condition=condition,
                stage="completed",
                simulated=True,
                partial=False,
                seed=1,
                pattern="p",
                basis="",
                origin_clock="21:30",
                end_s=120,
                fcd_window=[0, 120],
                fcd=dict(steps=120),
                inputs=inputs,
                network=dict(net_sha256="net"),
                experiment=dict(teleport_s=-1, stall_s=180, deadlock_s=600),
                settings=dict(
                    curbs={"A": {}},
                    distance_bands=dict(near=[0, 1, 1]),
                    gate_counts=dict(p=dict(A=[1])),
                    interval_s=60,
                    step_s=1,
                    end_s=120,
                ),
            ),
            "metrics.json": dict(
                safety=dict(
                    collisions=0, teleports=0, emergency_stops=0, emergency_braking=0, notes=[]
                ),
                sumo=dict(vehicles=dict(waiting="0")),
                zones=dict(A=dict(by_interval=[dict(start_s=s, samples=n) for s, n in starts])),
            ),
            "observations.json": dict(
                definition={}, stalls=[], intervals=[interval(s, n) for s, n in starts]
            ),
        }
        for name, value in values.items():
            (folder / name).write_text(json.dumps(value), encoding="utf-8")
        self.events(folder, service())
        (folder / "stops.xml").write_text(
            '<stops><stopinfo id="taxi_1" parkingArea="A" started="73.00"/></stops>', encoding="utf-8"
        )
        steps = "".join(
            f'<timestep time="{t}.00"><vehicle id="b" lane="x_0" pos="{t}" speed="9"/></timestep>'
            for t in (0, 60, 120)
        )
        with gzip.open(folder / "traffic-samples.xml.gz", "wt", encoding="utf-8") as file:
            file.write(f"<fcd-export>{steps}</fcd-export>")
        with gzip.open(folder / "fcd.xml.gz", "wt", encoding="utf-8") as file:
            file.write("<fcd-export/>")
        return folder

    def events(self, folder, rows):
        text = "".join(json.dumps(row) + "\n" for row in rows)
        (folder / "events.jsonl").write_text(text, encoding="utf-8")

    def excluded(self, code):
        summary = report.write_run(self.folder)
        self.assertEqual(summary["status"], "abnormal")
        self.assertIn(code, codes(summary))
        self.assertFalse(summary["training"]["eligible"])
        rows = json.loads((self.folder / "minutes.json").read_text(encoding="utf-8"))["intervals"]
        self.assertFalse(any(r["training"] for r in rows))
        return summary

    def test_complete_run_is_normal_and_offers_its_full_minute(self):
        summary = report.write_run(self.folder)
        self.assertEqual((summary["status"], summary["issues"]), ("normal", []))
        self.assertEqual(summary["missed_curbs"], dict(count=0, rows=[]))
        rows = json.loads((self.folder / "minutes.json").read_text(encoding="utf-8"))["intervals"]
        self.assertEqual([r["training"] for r in rows], [False, True, False])

    def test_missing_or_damaged_files_are_never_normal(self):
        names = (
            "stops.xml", "metrics.json", "observations.json", "events.jsonl",
            "traffic-samples.xml.gz", "fcd.xml.gz",
        )  # fmt: skip
        for name in names:
            with self.subTest(name):
                path = self.folder / name
                saved = path.read_bytes()
                path.unlink()
                self.excluded("incomplete_files")
                if name != "fcd.xml.gz":
                    path.write_bytes(saved[:-12])
                    self.excluded("incomplete_files")
                path.write_bytes(saved)

    def test_stop_count_mismatch(self):
        (self.folder / "stops.xml").write_text("<stops/>", encoding="utf-8")
        self.assertFalse(self.excluded("stop_mismatch")["stands"]["A"]["complete"])

    def test_missed_curb_survives_a_successful_second_taxi(self):
        first = [event(71, "assigned"), event(72, "approaching"), missed(73)]
        rows = service()
        self.events(self.folder, [rows[0], *first, *rows[1:]])
        summary = self.excluded("missed_curb")
        self.assertEqual(summary["requests"]["dropped"], 1)
        self.assertEqual(summary["missed_curbs"]["count"], 1)
        self.assertEqual(summary["missed_curbs"]["rows"][0]["t"], 73)

    def test_safety_notes_are_an_issue(self):
        path = self.folder / "metrics.json"
        metrics = json.loads(path.read_text(encoding="utf-8"))
        metrics["safety"]["notes"] = ["합계가 다릅니다."]
        path.write_text(json.dumps(metrics), encoding="utf-8")
        self.excluded("safety_notes")

    def test_changed_or_damaged_runs_are_not_comparable(self):
        control = self.make("control")

        def pair():
            for folder in (self.folder, control):
                report.write_run(folder)
            return report.write_pair(self.group)

        self.assertTrue(pair()["comparable"])
        (control / "stops.xml").unlink()
        got = pair()
        self.assertEqual((got["inputs_match"], got["comparable"]), (True, False))
        (control / "fleet.json").write_text("[]", encoding="utf-8")
        got = pair()
        self.assertEqual((got["inputs_match"], got["comparable"]), (False, False))
        self.assertEqual(got["inputs_unchanged"], dict(strict=True, control=False))
        self.assertIsNone(got["control_minus_strict"])


class WordingTest(unittest.TestCase):
    def test_long_standstill_is_not_called_a_proven_deadlock(self):
        facts = dict.fromkeys(report.ISSUES, 0)
        facts.update(simulated=True, stage="completed", deadlocks=1, background_deadlocks=2)
        result = report.judge(facts)
        self.assertEqual(codes(result), ["deadlocks", "background_deadlocks"])
        for issue in result["issues"]:
            self.assertIn("종료 시 장기 정지(교착 의심", issue["text"])
            self.assertNotIn("확정", issue["text"])


if __name__ == "__main__":
    unittest.main()
