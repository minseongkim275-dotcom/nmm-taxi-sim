"""Concert scenario inputs, run verdicts and 60 second rows. No SUMO process is started."""

import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from . import concert, concert_report as report, live
from .demand import generate, load_settings
from .lab_monitor import Monitor, TaxiStalls
from .live_control import Motion, Observation


def event(t, name, request=None, zone=None, **extra):
    return dict(t=t, event=name, taxi_id="taxi_0000", request_id=request, trip_no=1, zone=zone, **extra)


def ride(request, zone, t=300):
    return [
        event(t, "requested", request, gate="A"),
        event(t + 5, "assigned", request, zone),
        event(t + 10, "approaching", request, zone),
        event(t + 90, "at_curb", request, zone),
        event(t + 125, "passenger_arrived", request, zone),
        event(t + 125, "boarded", request, zone),
        event(t + 156, "departed", request, zone),
        event(t + 600, "dropped", request, zone),
    ]


def good(**changes):
    facts = dict.fromkeys(report.ISSUES, 0)
    facts.update(condition="strict", stage="completed", simulated=True, partial=False)
    return dict(facts, **changes)


class InputTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_concert_demand_is_concentrated_and_stays_inside_five_km(self):
        s = concert.concert_settings()
        self.assertEqual(s["end_s"], s["warmup_s"] + s["demand_s"] + s["drain_s"])
        folder = self.root / "input"
        requests, taxis = generate(s, 11, "concentrated", "normal", folder)
        self.assertEqual(len(requests), 70)
        self.assertEqual(sum(r["gate"] == "A" for r in requests), 56)
        self.assertEqual({r["gate"] for r in requests}, {"A", "B", "C"})
        self.assertTrue(all(300 <= r["request_s"] < 900 for r in requests))
        self.assertTrue(all(r["distance_m"] <= 5000 for r in [*requests, *taxis]))
        self.assertGreaterEqual(len(taxis), len(requests))
        concert.label_boundary(folder)
        self.assertFalse([p.name for p in folder.iterdir() if "30km" in p.name])
        self.assertEqual(live.read(folder / "radius5km.geojson")["properties"]["radius_m"], 5000)

    def test_default_settings_stay_at_thirty_km(self):
        concert.concert_settings()
        self.assertEqual(load_settings()["radius_m"], 30000)
        self.assertEqual(concert.clock(300), "21:35")

    def test_prepared_roads_are_checked_not_only_the_drawn_points(self):
        s = concert.concert_settings()
        requests = [
            dict(gate=g, request_s=400, destination=dict(distance_m=4000))
            for g in "A" * 56 + "B" * 7 + "C" * 7
        ]
        live.write(self.root / "curb_edges.json", {z: dict(slots=2) for z in "ABC"})
        fleet = dict(requests=requests, taxis=[dict(radius_m=2000)])
        live.write(self.root / "fleet.json", fleet)
        self.assertEqual(concert.check_inputs(self.root, s)["requests"], 70)
        requests[3]["destination"]["distance_m"] = 5001
        live.write(self.root / "fleet.json", fleet)
        with self.assertRaises(ValueError):
            concert.check_inputs(self.root, s)

    def test_conditions_share_every_input_and_never_overwrite(self):
        source = self.root / "input"
        source.mkdir()
        (source / "routes.rou.xml").write_text("<routes/>")
        live.write(source / "run.json", dict(run_id="input", seed=11, stage="prepared"))
        inputs = concert.digest(source)
        runs = [live.read(concert.clone(self.root, n, inputs) / "run.json") for n in concert.TELEPORT_S]
        self.assertEqual([r["experiment"]["teleport_s"] for r in runs], [-1, 300])
        for run in runs:
            for key in ("run_id", "condition"):
                run.pop(key)
            run["experiment"].pop("teleport_s")
        self.assertEqual(*runs)
        with self.assertRaises(FileExistsError):
            concert.clone(self.root, "strict", inputs)
        self.assertEqual(report.changed_inputs(self.root / "strict", runs[0]), 0)
        (self.root / "strict" / "routes.rou.xml").write_text("<routes></routes>")
        self.assertEqual(report.changed_inputs(self.root / "strict", runs[0]), 1)


class MonitorTest(unittest.TestCase):
    def watch(self, seconds, *, state="approach", moved_at=None, parked=False, teleported_at=None):
        stalls = TaxiStalls(180)
        taxi = SimpleNamespace(request="r", zone="A", state=state)
        for t in range(1, seconds + 1):
            speed = 3 if t == moved_at else 0
            motion = Motion("e", "e_0", 5, speed, 1, parked, parked)
            gone = ("t",) if t == teleported_at else ()
            stalls.observe(Observation(t, {"t": motion}, teleported=gone), {"t": taxi})
        return stalls.result(600)

    def test_only_an_unresolved_long_stall_is_confirmed(self):
        self.assertEqual(self.watch(179), [])
        self.assertEqual([r["level"] for r in self.watch(400)], ["suspected"])
        self.assertEqual([r["level"] for r in self.watch(600)], ["confirmed"])
        moved = self.watch(700, moved_at=650)
        self.assertEqual([(r["level"], r["ended_by"]) for r in moved], [("suspected", "moved")])
        forced = self.watch(310, teleported_at=301)
        self.assertEqual([(r["duration_s"], r["ended_by"]) for r in forced], [(300, "teleport")])

    def test_boarding_is_planned_but_a_blocked_berth_exit_is_not(self):
        self.assertEqual(self.watch(700, state="service", parked=True), [])
        rows = self.watch(200, state="leaving", parked=True)
        self.assertEqual([r["kind"] for r in rows], ["berth_exit"])

    def test_intervals_use_the_same_boundaries_as_the_curb_metrics(self):
        monitor = Monitor(dict(teleport_s=-1), dict(step_s=1, interval_s=60))
        taxi = SimpleNamespace(request="r", zone="A", state="approach", entered=True, trip_no=1)
        request = SimpleNamespace(status="assigned")
        fleet = SimpleNamespace(taxis={"t": taxi}, queue=[request], released=1, boardings=[])
        for t in range(1, 121):
            motion = Motion("e", "e_0", t, 10, t)
            seen = {} if t == 70 else {"t": motion}
            monitor.observe(Observation(t, seen), SimpleNamespace(fleet=fleet))
        result = json.loads(json.dumps(monitor.result(), allow_nan=False))
        rows = result["intervals"]
        self.assertEqual([(r["start_s"], r["samples"]) for r in rows], [(0, 59), (60, 60), (120, 1)])
        self.assertEqual(rows[1]["taxi_missing_samples"], 1)
        self.assertEqual(rows[0]["taxi_speed_kmh"], 36)
        self.assertEqual(rows[0]["requests_waiting_max"], 1)


class ReportTest(unittest.TestCase):
    def test_only_a_complete_clean_strict_run_is_offered_for_training(self):
        normal = report.judge(good(stalls_ended=2))
        self.assertEqual((normal["status"], normal["training"]["eligible"]), ("normal", True))
        self.assertEqual([w["code"] for w in normal["warnings"]], ["stalls_ended"])
        cases = [
            (dict(simulated=False, stage="failed", error="x"), "failed", "run_failed"),
            (dict(partial=True), "partial", "partial_run"),
            (dict(teleports=1), "abnormal", "teleports"),
            (dict(missing_stands=1), "abnormal", "missing_stands"),
            (dict(not_dropped=3), "abnormal", "not_dropped"),
            (dict(collisions=None), "abnormal", "unverified"),
        ]
        for change, status, code in cases:
            with self.subTest(code):
                result = report.judge(good(**change))
                self.assertEqual(result["status"], status)
                self.assertIn(code, result["training"]["excluded_because"])
                self.assertFalse(result["training"]["eligible"])
        control = report.judge(good(condition="control"))
        self.assertEqual(control["status"], "normal")
        self.assertEqual(control["training"]["excluded_because"], ["control_run"])

    def test_requests_and_stands_follow_actual_events(self):
        events = ride("a", "A") + ride("b", "B")[:-1]
        rows = report.request_table(events)
        self.assertEqual([(r["wait_s"], r["ride_s"]) for r in rows], [(125, 475), (125, None)])
        stands = report.stand_table(events, "ABC", dict(A=1, B=1, C=0))
        self.assertEqual([z for z, r in stands.items() if r["complete"]], ["A"])
        self.assertFalse(report.stand_table(events, "A", dict(A=0))["A"]["complete"])

    def test_cancelled_approach_belongs_to_no_boarding(self):
        events = ride("a", "A")[:3] + [event(400, "assignment_cancelled", "a", "A")]
        row = report.request_table(events)[0]
        self.assertEqual((row["cancelled"], row["approach_s"], row["assigned_s"]), (1, None, 305))

    def test_minutes_keep_incidents_out_of_training(self):
        events = [event(59, "requested", "a"), event(60, "teleport", "a")]
        stall = dict(start_s=130, last_s=190)
        starts = (0, 60, 120, 180, 240)
        samples = dict(
            rows=[dict(t=float(s), vehicles=2, halted=0, speed_kmh=30.0) for s in starts]
        )
        observations = dict(
            intervals=[
                dict(start_s=s, samples=60, taxi_speed_kmh=None, taxi_missing_samples=0)
                for s in starts
            ],
            stalls=[stall],
        )
        metrics = dict(
            zones={z: dict(by_interval=[dict(start_s=s, samples=60) for s in starts]) for z in "ABC"}
        )
        rows = report.minutes(60, events, observations, metrics, samples, True)
        self.assertEqual([r["training"] for r in rows], [True, False, False, False, True])
        self.assertEqual(rows[0]["events"]["requested"], 1)
        self.assertEqual(rows[1]["background"]["vehicles"], 2)
        rows = report.minutes(60, events, observations, metrics, samples, False)
        self.assertFalse(any(r["training"] for r in rows))

    def test_background_samples_separate_queues_from_deadlock(self):
        def step(t):
            stuck = '<vehicle id="bg_1" lane="e_0" pos="50.00" speed="0.00"/>'
            queue = f'<vehicle id="bg_2" lane="e_1" pos="{5 if t < 240 else 80}.00" speed="0.00"/>'
            taxi = '<vehicle id="taxi_0001" lane="e_0" pos="9.00" speed="0.00"/>'
            return f'<timestep time="{t}.00">{stuck}{queue}{taxi}</timestep>'

        with TemporaryDirectory() as temp:
            path = Path(temp) / "traffic-samples.xml.gz"
            text = "<fcd-export>" + "".join(map(step, range(0, 661, 60)))
            with gzip.open(path, "wt") as out:
                out.write(text + "</fcd-export>")
            notes = []
            result = report.traffic_samples(path, notes)
            self.assertEqual((notes, len(result["rows"]), result["rows"][0]["vehicles"]), ([], 12, 2))
            self.assertEqual(
                [(s["vehicle_id"], s["duration_s"], s["level"]) for s in result["stalls"]],
                [("bg_1", 660, "confirmed"), ("bg_2", 420, "suspected"), ("bg_2", 180, "suspected")],
            )
            with gzip.open(path, "wt") as out:
                out.write(text)
            self.assertFalse(report.traffic_samples(path, notes)["complete"])
            self.assertEqual(len(notes), 1)

    def test_first_difference_and_cut_event_log(self):
        a, b = ride("a", "A"), ride("a", "A")
        self.assertIsNone(report.first_difference(a, b))
        b[5] = dict(b[5], t=426)
        self.assertEqual(report.first_difference(a, b), 425)
        self.assertEqual(report.first_difference(a, a[:-1]), 900)
        with TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            path.write_text(json.dumps(a[0]) + '\n{"t": 3', encoding="utf-8")
            notes = []
            self.assertEqual(report.read_events(path, notes), a[:1])
            self.assertEqual(len(notes), 1)


if __name__ == "__main__":
    unittest.main()
