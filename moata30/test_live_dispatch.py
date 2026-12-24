"""Dispatch choices, berth projection and the run's file handling, without SUMO."""

import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock
from xml.etree import ElementTree as ET

import numpy as np

from . import live
from .dispatch import RoutePlan, Traffic, can_turn, choose, project_berths
from .live_session import FcdWriter

SETTINGS = dict(max_walk_s=600, dwell_s=30, dispatch_s=5, interval_s=60)


def ring_plan():
    """One-way ring w -> x -> A -> m -> B -> d -> w, 100 m roads at 10 m/s."""
    keys = ["w", "x", "a", "m", "b", "d"]
    n = len(keys)
    curbs = {
        zone: dict(name=zone, edge=edge, lane=edge + "_0", start=70, end=90, slots=2, length=100)
        for zone, edge in (("A", "a"), ("B", "b"))
    }
    cost, inbound, outbound = {}, {}, {}
    for zone, edge in (("A", 2), ("B", 4)):
        cost[zone] = np.array([(edge - i) % n * 10 for i in range(n)], "f4")
        inbound[zone] = np.array([-9999 if i == edge else (i + 1) % n for i in range(n)], "i4")
        outbound[zone] = np.array([-9999 if i == edge else (i - 1) % n for i in range(n)], "i4")
    arrays = dict(
        length=np.full(n, 100, "f4"),
        travel=np.full(n, 10, "f4"),
        lane=np.zeros(n, "i2"),
        radius=np.array([1500, 1200, 100, 100, 100, 5000], "f4"),
        wait=np.array([True, False, False, False, False, False]),
    )
    return RoutePlan(keys, curbs, arrays, (cost, inbound, outbound))


def call(**walks):
    return SimpleNamespace(walks=walks, zone=None, curb_s=None)


def cab(name, eta):
    return name, dict(eta_s=eta, delay_s=0.0), None


class ChoiceTest(unittest.TestCase):
    def test_boarding_is_latest_of_walk_taxi_and_real_berth(self):
        taxis = {"A": [cab("t1", 60)], "B": [cab("t1", 90)]}
        best, records = choose(100, call(A=120, B=200), taxis, dict(A=[100, 100], B=[100, 100]), SETTINGS)
        self.assertEqual((best["zone"], best["board_s"]), ("A", 220))
        self.assertEqual(len(records), 2)
        best, _ = choose(100, call(A=120, B=200), taxis, dict(A=[400, 500], B=[100, 100]), SETTINGS)
        self.assertEqual((best["zone"], best["board_s"]), ("B", 300))

    def test_ties_use_walk_then_taxi_then_zone(self):
        taxis = {"A": [cab("t2", 10), cab("t1", 20)], "B": [cab("t0", 10)]}
        free = dict(A=[500, 500], B=[500, 500])
        best, _ = choose(0, call(A=100, B=200), taxis, free, SETTINGS)
        self.assertEqual((best["zone"], best["taxi_id"]), ("A", "t1"))

    def test_infeasible_options_keep_a_reason(self):
        taxis = {"A": [cab("t", 1)], "B": [("t", None, "turning"), ("u", None, None)]}
        best, records = choose(0, call(A=601, B=60), taxis, dict(A=[0], B=[0]), SETTINGS)
        self.assertIsNone(best)
        self.assertEqual(
            [r["rejected"] for r in records], ["walk_limit", "turning", "unreachable"]
        )

    def test_walking_passenger_keeps_the_first_curb(self):
        request = SimpleNamespace(walks=dict(A=60, B=60), zone="B", curb_s=130)
        taxis = {"A": [cab("t", 1)], "B": [cab("t", 90)]}
        best, _ = choose(100, request, taxis, dict(A=[0], B=[0]), SETTINGS)
        self.assertEqual((best["zone"], best["board_s"]), ("B", 190))


class BerthTest(unittest.TestCase):
    def job(self, key, order, **values):
        row = dict(key=key, order=order, parked=False, boarded_s=None, arrive_s=0, ready_s=0)
        return dict(row, **values)

    def test_early_car_occupies_until_its_passenger_and_full_service(self):
        free, _ = project_berths(100, 2, [self.job("t", 1, parked=True, ready_s=250)], 30, 5)
        self.assertEqual(free, [100, 285])

    def test_later_reservation_waits_for_the_first_real_exit(self):
        jobs = [
            self.job("a", 1, parked=True, boarded_s=90),
            self.job("b", 2, parked=True, ready_s=200),
            self.job("c", 3, arrive_s=110, ready_s=105),
        ]
        free, plan = project_berths(100, 2, jobs, 30, 0)
        self.assertEqual(plan["c"], (120, 120))
        self.assertEqual(free, [150, 230])

    def test_overdue_car_still_holds_its_berth(self):
        free, _ = project_berths(500, 1, [self.job("a", 1, parked=True, boarded_s=90)], 30, 12)
        self.assertEqual(free, [512])


class RouteTest(unittest.TestCase):
    def setUp(self):
        self.plan = ring_plan()
        self.traffic = Traffic(self.plan, dict(A=["m"], B=["d"]), memory_s=1)

    def test_eta_uses_position_and_observed_delay_only_on_the_route(self):
        free = self.plan.eta(0, 50, "A", self.traffic)
        self.assertAlmostEqual(free["eta_s"], 5 + 10 + 8)
        self.traffic.observe(dict(x=(2.0, 3), m=(0.0, 9)), {})
        slow = self.plan.eta(0, 50, "A", self.traffic)
        self.assertAlmostEqual(slow["delay_s"], 40, places=4)
        self.traffic.observe(dict(x=(-1.0, 0)), {})
        self.assertAlmostEqual(self.plan.eta(0, 50, "A", self.traffic)["delay_s"], 0)

    def test_congestion_changes_the_selected_curb(self):
        def pick():
            taxis = {
                z: [("t", self.plan.eta(3, 0, z, self.traffic), None)] for z in self.plan.curbs
            }
            return choose(0, call(A=60, B=60), taxis, dict(A=[0], B=[0]), SETTINGS)[0]["zone"]

        self.assertEqual(pick(), "A")  # both reachable before the passenger arrives
        self.traffic.observe(dict(w=(0.5, 8)), {})
        self.assertEqual(pick(), "B")

    def test_queue_and_road_delay_are_not_added_twice(self):
        self.traffic.observe(dict(a=(5.0, 4)), dict(A=2))
        self.assertAlmostEqual(self.traffic.curb_delay("A"), 9)
        self.traffic.observe({}, dict(A=10))
        self.assertAlmostEqual(self.traffic.curb_delay("A"), 20)

    def test_exit_delay_takes_measured_egress_or_road_ahead(self):
        self.traffic.observe(dict(m=(5.0, 2)), {})
        self.assertAlmostEqual(self.traffic.exit_delay("A"), 10)
        for _ in range(40):
            self.traffic.left_berth("A", 25)
        self.assertAlmostEqual(self.traffic.exit_delay("A"), 25, places=1)

    def test_car_past_the_berth_or_inside_a_turn_is_not_redirected(self):
        self.assertIsNone(self.plan.eta(2, 60, "A", self.traffic))
        self.assertIsNotNone(self.plan.eta(2, 0, "A", self.traffic))
        self.assertFalse(can_turn(self.plan, 0, 90, 10, 1, 3))
        self.assertTrue(can_turn(self.plan, 0, 90, 10, 1, 1))
        self.assertTrue(can_turn(self.plan, 0, 10, 10, 1, 3))

    def test_plan_survives_the_process_boundary(self):
        with TemporaryDirectory() as temp:
            self.plan.save(temp)
            copy = RoutePlan.load(temp, self.plan.curbs)
        self.assertEqual(copy.names(copy.to_curb(5, "A")), ["d", "w", "x", "a"])
        self.assertEqual(copy.names(copy.from_curb("B", 1)), ["b", "d", "w", "x"])

    def test_return_ends_on_a_waiting_road_without_backtracking(self):
        path, pos = self.plan.resting_place(5, 1500, "taxi_0001")
        self.assertEqual(self.plan.names(path), ["d", "w"])
        self.assertTrue(10 <= pos <= 90)
        self.assertEqual(self.plan.resting_place(0, 1500, "t"), ([0], None))

    def test_common_exit_stops_where_service_routes_part(self):
        self.assertEqual(live.common_exit(self.plan, "A", [4, 0]), ["m", "b"])


class FilesTest(unittest.TestCase):
    def test_trajectory_is_bounded_and_leaves_teleports_as_gaps(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "fcd.xml.gz"
            fcd = FcdWriter(path, 10, 11)
            for t in range(9, 14):
                rows = [
                    ("taxi_1", "taxi", "a_0", 5, 0, 1, 2, 90, 2, dict(state="curb", trip=2)),
                    ("car", "background", "", -1073741824.0, 0, 1, 2, 0, 0, {}),
                ]
                fcd.write(t, rows)
            fcd.close()
            with gzip.open(path) as source:
                steps = ET.parse(source).getroot().findall("timestep")
        self.assertEqual([s.get("time") for s in steps], ["10.00", "11.00"])
        self.assertEqual([v.get("id") for v in steps[0]], ["taxi_1"])
        self.assertLessEqual(
            {"id", "type", "lane", "pos", "speed", "x", "y", "angle"}, set(steps[0][0].attrib)
        )
        self.assertEqual(fcd.summary()["off_network_samples"], 2)

    def test_default_run_is_full_length_and_excerpt_must_reach_recording(self):
        args = live.options([])
        self.assertIsNone(args.until)
        self.assertEqual((args.fcd_begin, args.fcd_end), (2100, 2400))
        self.assertEqual(live.options(["--until", "2400"]).until, 2400)
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            live.options(["--until", "2000"])

    def test_resume_never_repeats_a_finished_simulation(self):
        run = dict(policy="live", stage="prepared")
        self.assertEqual(live.remaining(run), ["simulate", "finish", "export"])
        self.assertEqual(live.remaining(dict(run, stage="running", simulated=True)), ["finish", "export"])
        self.assertEqual(live.remaining(dict(run, stage="completed", simulated=True)), ["export"])
        with self.assertRaises(ValueError):
            live.remaining(dict(run, policy="nearest"))

    def test_failed_stage_stops_before_publication(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            live.write(folder / "run.json", dict(policy="live", stage="prepared"))
            with mock.patch.object(live, "child", return_value=1) as child, mock.patch("builtins.print"):
                code = live.main(["--resume", temp, "--until", "2400"])
            self.assertEqual(json.loads((folder / "run.json").read_text())["until"], 2400)
        self.assertEqual(code, 1)
        self.assertEqual([c.args[0] for c in child.call_args_list], ["simulate"])

    def test_background_routes_are_sorted_and_ids_are_unique(self):
        rows = [dict(id="b", depart=9, route=["x"]), dict(id="a", depart=2.5, route=["w", "x"])]
        with TemporaryDirectory() as temp:
            path = Path(temp) / "routes.rou.xml"
            self.assertEqual(live.write_routes(path, rows, ["taxi_1"]), 2)
            self.assertEqual([v.get("id") for v in ET.parse(path).getroot()], ["a", "b"])
            with self.assertRaises(ValueError):
                live.write_routes(path, [dict(rows[0], id="taxi_1")], ["taxi_1"])


if __name__ == "__main__":
    unittest.main()
