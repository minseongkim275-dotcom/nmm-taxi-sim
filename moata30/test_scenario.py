import csv
import json
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree as ET

if __package__:
    from . import scenario
else:
    import scenario


class ScenarioTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.folder = self.root / "runs" / "nearest"
        self.net = self.root / "sample.net.xml"
        self.net.write_text("<net/>")
        self.settings = {
            "end_s": 180,
            "step_s": 1,
            "interval_s": 60,
            "dwell_s": 30,
            "curbs": {"A": {"slots": 2}, "B": {"slots": 1}},
        }
        self.curbs = {
            z: {
                "edge": z,
                "lane": z + "_1",
                "start": 55,
                "end": 75,
                "length": 100,
                "lon": 127.07,
                "lat": 37.51,
            }
            for z in ("A", "B")
        }
        self.assignments = [
            {
                "policy": "nearest",
                "status": "assigned",
                "request_id": f"r{i}",
                "request_s": t,
                "taxi_id": f"v{i}",
                "zone": zone,
                "slot": 0,
                "depart_s": t + 10,
                "reserved_s": t + 25,
                "release_s": t + 55,
                "origin_edge": "in",
                "destination_edge": "out",
                "route": ["in", zone, "out"],
            }
            for i, (t, zone) in enumerate(((5, "A"), (10, "B"), (80, "A"), (90, "B")))
        ]
        self.assignments.append(
            {
                "policy": "nearest",
                "status": "unassigned",
                "request_id": "r4",
                "request_s": 99,
                "taxi_id": "",
                "zone": None,
            }
        )
        self.bg = [{"id": "b1", "depart": 16.5, "route": ["w", "e"]}]

    def write(self):
        scenario.write_scenario(
            self.folder, self.settings, 11, self.net, self.curbs, self.assignments, self.bg
        )

    def test_plan_serialization_and_sumo_clock(self):
        self.write()
        cfg = ET.parse(self.folder / "jamsil.sumocfg")
        self.assertEqual(cfg.find("time/end").get("value"), "180")
        self.assertEqual(cfg.find("random_number/seed").get("value"), "11")
        self.assertEqual(
            (self.folder / cfg.find("input/net-file").get("value")).resolve(), self.net.resolve()
        )
        self.assertEqual(cfg.find("output/tripinfo-output.write-unfinished").get("value"), "true")
        self.assertEqual(cfg.find("output/tripinfo-output.write-undeparted").get("value"), "true")
        add = ET.parse(self.folder / "zones.add.xml")
        self.assertEqual(add.find("parkingArea[@id='A']").get("roadsideCapacity"), "2")
        self.assertEqual(add.find("parkingArea[@id='B']").get("roadsideCapacity"), "1")
        detectors = add.findall("laneAreaDetector")
        self.assertEqual([x.get("lane") for x in detectors], ["A_1", "B_1"])
        self.assertTrue(
            all(x.get("file") == "queue.xml" and x.get("period") == "60" for x in detectors)
        )
        cars = ET.parse(self.folder / "routes.rou.xml").findall("vehicle")
        self.assertEqual([v.get("id") for v in cars], ["v0", "b1", "v1", "v2", "v3"])
        self.assertEqual(cars[0].find("route").get("edges"), "in A out")
        stop = cars[0].find("stop")
        self.assertEqual(stop.get("parkingArea"), "A")
        self.assertEqual((stop.get("duration"), stop.get("until")), ("30", "60"))
        self.assertIsNone(cars[1].find("stop"))
        with (self.folder / "assignments.csv").open(encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["origin_edge"], "in")
        self.assertEqual(rows[0]["destination_edge"], "out")
        self.assertEqual(rows[-1]["status"], "unassigned")
        self.assertEqual(json.loads((self.folder / "curb_edges.json").read_bytes()), self.curbs)

    def test_reject_duplicate_taxis_and_routes_missing_the_assigned_curb(self):
        self.assignments[1]["taxi_id"] = "v0"
        with self.assertRaises(ValueError):
            self.write()
        self.assignments[1]["taxi_id"] = "v1"
        self.assignments[1]["route"] = ["in", "A", "out"]
        with self.assertRaises(ValueError):
            self.write()

    def outputs(self):
        (self.folder / "stops.xml").write_text("""<stops>
          <stopinfo id="v0" parkingArea="A" started="30" ended="60"/>
          <stopinfo id="v1" parkingArea="B" started="35" ended="104"/>
          <stopinfo id="v2" parkingArea="A" started="163" ended="-1"/>
        </stops>""")
        (self.folder / "trips.xml").write_text("""<tripinfos>
          <tripinfo id="b1" depart="17" arrival="75" departDelay="0.5"/>
          <tripinfo id="v0" depart="20" arrival="155" departDelay="5"/>
          <tripinfo id="v1" depart="20" arrival="-1" departDelay="0"/>
          <tripinfo id="v2" depart="90" arrival="-1" departDelay="0"/>
          <tripinfo id="v3" depart="-1" arrival="-1" departDelay="-1"/>
        </tripinfos>""")
        (self.folder / "statistics.xml").write_text("""<statistics>
          <performance end="180"/><teleports total="3" jam="2"/><safety collisions="1"/>
        </statistics>""")
        (self.folder / "queue.xml").write_text("""<detector>
          <interval id="A" begin="0" end="60" maxJamLengthInMeters="0"/>
          <interval id="A" begin="60" end="120" maxJamLengthInMeters="7.5"/>
          <interval id="B" begin="60" end="120" maxJamLengthInMeters="12.5"/>
          <interval id="A" begin="120" end="180" maxJamLengthInMeters="4.5"/>
        </detector>""")

    def test_completed_stops_include_wait_before_insertion_and_preserve_censoring(self):
        self.write()
        self.outputs()
        with patch.object(scenario.subprocess, "run") as command:
            metrics = scenario.simulate(self.folder, "sumo")
        self.assertEqual(command.call_args.args[0], ["sumo", "-c", "jamsil.sumocfg"])
        self.assertEqual(command.call_args.kwargs["cwd"], self.folder)
        self.assertEqual(
            (metrics["requests"], metrics["assigned"], metrics["unassigned"]), (5, 4, 1)
        )
        self.assertEqual(metrics["curb_departures"], 2)
        self.assertEqual(metrics["remaining"], 3)
        self.assertEqual(metrics["pickup_p95_s"], 94)
        self.assertEqual((metrics["arrived"], metrics["unfinished"]), (1, 3))
        self.assertEqual(metrics["departures_by_minute"], [0, 2, 0])
        self.assertEqual(metrics["zones"]["A"]["queue_m"], [0, 7.5, 4.5])
        self.assertEqual(metrics["zones"]["B"]["queue_m"], [None, 12.5, None])
        self.assertEqual(metrics["peak_queue_m"], 12.5)
        self.assertEqual((metrics["teleports"], metrics["jam_teleports"]), (3, 2))
        self.assertEqual(json.loads((self.folder / "metrics.json").read_bytes()), metrics)
        self.assertTrue((self.folder / "sumo.log").is_file())

    def test_missing_observations_are_not_zero_and_differences_are_spread_minus_nearest(self):
        self.write()
        self.outputs()
        (self.folder / "stops.xml").write_text("<stops/>")
        (self.folder / "queue.xml").write_text("<detector/>")
        nearest = scenario.read_metrics(self.folder)
        self.assertIsNone(nearest["pickup_p95_s"])
        self.assertIsNone(nearest["peak_queue_m"])
        spread = dict(nearest, policy="spread", curb_departures=2, remaining=3, pickup_p95_s=110)
        delta = scenario.comparison(nearest, spread)["delta"]
        self.assertEqual((delta["curb_departures"], delta["remaining"]), (2, -2))
        self.assertIsNone(delta["pickup_p95_s"])
        with self.assertRaises(ValueError):
            scenario.comparison(nearest, dict(spread, seed=22))

    def test_failed_process_does_not_publish_metrics(self):
        self.write()
        with patch.object(
            scenario.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "sumo")
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                scenario.simulate(self.folder, "sumo")
        self.assertFalse((self.folder / "metrics.json").exists())

    def test_p95_uses_rank_and_does_not_round_up_an_exact_rank(self):
        self.assertEqual(scenario._p95(range(20, 0, -1)), 19)
        self.assertEqual(scenario._p95(range(1, 22)), 20)
        self.assertIsNone(scenario._p95([]))

    def test_same_seed_and_count_do_not_mask_changed_request_times(self):
        self.write()
        self.outputs()
        nearest = scenario.read_metrics(self.folder)
        for row in self.assignments:
            row["policy"] = "spread"
        self.assignments[0]["request_s"] += 1
        self.write()
        self.outputs()
        with self.assertRaises(ValueError):
            scenario.comparison(nearest, scenario.read_metrics(self.folder))

    def test_comparison_allows_moved_taxi_departure_but_not_a_changed_background(self):
        self.bg[0]["depart"] = 110
        self.write()
        self.outputs()
        nearest = scenario.read_metrics(self.folder)
        for row in self.assignments:
            row["policy"] = "spread"
        self.assignments[3]["depart_s"] = 115
        self.write()
        self.outputs()
        scenario.comparison(nearest, scenario.read_metrics(self.folder))
        self.bg[0]["route"] = ["west", "south"]
        self.write()
        self.outputs()
        with self.assertRaises(ValueError):
            scenario.comparison(nearest, scenario.read_metrics(self.folder))
