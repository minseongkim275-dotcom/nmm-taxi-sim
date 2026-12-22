"""Offline suite. The full SUMO integration test has its own entry point."""
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from xml.etree import ElementTree as ET

from demand import generate
from experiment import ROOT, scenarios
from planner import match_pairs, plan, write_plan


class TestRoads:
    curbs = {z: {"lane": z + "_0", "edge": z, "start": 150, "end": 170} for z in "ABC"}

    def match(self, lat, lon, low_m, high_m, kind):
        return f"{kind}_{lat}_{lon}"

    def leg(self, src, dst):
        return [src, dst], 72.5


class Plans(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.roads = TestRoads()

    def pairs(self, supply="normal"):
        requests, taxis, _ = generate(self.root, self.cfg, 11, "concentrated", supply, "normal")
        return match_pairs(self.roads, self.cfg, requests, taxis)

    def test_equal_inputs_and_nonoverlap(self):
        pairs = self.pairs()
        a, _, _ = plan(self.roads, self.cfg, pairs, "nearest")
        b, decisions, _ = plan(self.roads, self.cfg, pairs, "spread")
        self.assertEqual(len(a), 300)
        self.assertTrue(all(r["gate"] == r["zone"] for r in a))
        self.assertTrue(any(r["gate"] != r["zone"] for r in b))
        self.assertEqual(sum(d["reason"] == "selected" for d in decisions), 300)
        for key in ("request_id", "request_s", "gate", "taxi_id", "from_edge", "to_edge"):
            self.assertEqual([r[key] for r in a], [r[key] for r in b])
        self.assertLess(sum(r["reserved_s"] for r in b), sum(r["reserved_s"] for r in a))
        for rows in (a, b):
            next_free = {}
            for row in rows:
                key = row["zone"], row["slot"]
                self.assertLessEqual(row["walk_s"], 600)
                self.assertLessEqual(row["walk_arrival_s"], row["reserved_s"])
                self.assertGreaterEqual(row["reserved_s"], next_free.get(key, 0))
                self.assertLessEqual(row["request_s"], row["plan_s"])
                self.assertEqual(row["plan_s"] % 5, 0)
                self.assertGreaterEqual(row["depart_s"], row["plan_s"])
                self.assertEqual(row["reserved_s"], row["depart_s"] + 73)
                next_free[key] = row["reserved_s"] + self.cfg["service_s"]

    def test_supply_short_and_stop_order(self):
        count = write_plan(self.root, self.cfg, self.roads, self.pairs("short"), "spread")
        self.assertEqual(count, 150)
        vehicles = ET.parse(self.root / "taxis.rou.xml").findall("vehicle")
        self.assertEqual(len({v.get("id") for v in vehicles}), 150)
        times = [int(v.get("depart")) for v in vehicles]
        self.assertEqual(times, sorted(times))
        for vehicle in vehicles:
            stop, = vehicle.findall("stop")
            self.assertEqual(stop.get("duration"), "30")
            self.assertEqual(int(stop.get("until")), int(vehicle.get("depart")) + 73 + 30)
            self.assertEqual(vehicle.find("route").get("edges").split()[1], stop.get("parkingArea"))

    def test_limit_exclusion(self):
        pairs = self.pairs()
        self.cfg["walk_limit_s"] = 119
        rows, decisions, routes = plan(self.roads, self.cfg, pairs, "spread")
        self.assertFalse(routes)
        self.assertEqual(len(decisions), 900)
        self.assertTrue(all(x["reason"] == "walk_limit" for x in rows))

    def test_pilot(self):
        jobs = scenarios(Namespace(pilot=True), self.cfg)
        self.assertEqual(len(set(jobs)), 8)
        self.assertEqual(set(seed for seed, _ in jobs), {11, 22, 33, 44})
        self.assertEqual(set(p for _, p in jobs), {"concentrated", "uniform"})


if __name__ == "__main__":
    loader = unittest.defaultTestLoader
    suite = loader.loadTestsFromNames(["__main__", "test_demand", "test_routing", "test_results"])
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
