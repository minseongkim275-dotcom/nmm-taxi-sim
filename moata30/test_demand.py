"""Offline unit tests for synthetic 30 km inputs and the two fixed schedules."""

import csv
import json
import unittest
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from moata30.demand import (
    assign,
    boundary,
    distance_band,
    distance_m,
    generate,
    inside,
    load_settings,
)


class DemandTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.settings = load_settings()

    def inputs(self, pattern="concentrated", supply="normal", seed=11):
        return generate(self.settings, seed, pattern, supply, self.folder)

    def test_geojson_is_a_closed_wgs84_circle_in_lon_lat_order(self):
        settings = self.settings
        self.assertEqual(settings["center"], {"lon": 127.072750, "lat": 37.515889})
        shape = boundary(settings)
        self.assertEqual(shape["geometry"]["type"], "Polygon")
        (ring,) = shape["geometry"]["coordinates"]
        self.assertEqual(len(ring), 721)
        self.assertEqual(len(set(map(tuple, ring))), 720)
        self.assertEqual(ring[0], ring[-1])
        for point in ring:
            self.assertAlmostEqual(distance_m(settings, *point), 30000, places=4)
            self.assertTrue(inside(settings, *point))
        self.assertFalse(inside(settings, 127.07275, 37.9))
        self.assertEqual(
            [distance_band(settings, d) for d in (1199, 1200, 5000, 15000, 30000, 30001)],
            [None, "near", "mid", "far", "far", None],
        )

    def test_exact_quarter_and_destination_totals_and_files(self):
        requests, taxis = self.inputs()
        self.assertEqual(
            [r["request_s"] for r in requests], sorted(r["request_s"] for r in requests)
        )
        self.assertEqual(
            Counter((r["request_s"] - 1800) // 900 for r in requests), {0: 180, 1: 60, 2: 39, 3: 21}
        )
        self.assertEqual(Counter(r["gate"] for r in requests[:180]), {"A": 144, "B": 18, "C": 18})
        self.assertEqual(Counter(r["band"] for r in requests), {"near": 90, "mid": 135, "far": 75})
        self.assertEqual(len(set(r["request_id"] for r in requests)), 300)
        self.assertEqual(len(set(t["taxi_id"] for t in taxis)), 300)
        self.assertEqual([r["taxi_id"] for r in requests], [t["taxi_id"] for t in taxis])
        for row in requests + taxis:
            d = distance_m(self.settings, row["lon"], row["lat"])
            self.assertAlmostEqual(row["distance_m"], d, places=3)
            if "request_id" in row:
                self.assertEqual(row["band"], distance_band(self.settings, d))
                self.assertTrue(all(120 <= row[f"walk_{z}_s"] <= 600 for z in "ABC"))
            else:
                self.assertTrue(1000 <= d <= 3000)
        for filename, expected in (("requests.csv", requests), ("taxis.csv", taxis)):
            with (self.folder / filename).open(encoding="utf-8", newline="") as stream:
                self.assertEqual(
                    list(csv.DictReader(stream)),
                    [{k: str(v) for k, v in r.items()} for r in expected],
                )
        self.assertEqual(
            json.loads((self.folder / "radius30km.geojson").read_text()), boundary(self.settings)
        )

    def test_separate_random_streams_and_one_trip_per_available_taxi(self):
        requests, taxis = self.inputs()
        self.assertEqual((requests, taxis), self.inputs())
        uniform, uniform_taxis = self.inputs("uniform")
        self.assertEqual(Counter(r["gate"] for r in uniform[:180]), {"A": 60, "B": 60, "C": 60})
        self.assertEqual(taxis, uniform_taxis)
        other, _ = self.inputs(seed=101)
        self.assertNotEqual(other, requests)
        short, fewer = self.inputs(supply="short")
        self.assertEqual(fewer, taxis[:150])
        for variant in (short, uniform):
            for field in ("request_id", "request_s", "band", "lon", "lat"):
                self.assertEqual([r[field] for r in variant], [r[field] for r in requests])
        times = {t["taxi_id"]: dict(A=10, B=80, C=30) for t in fewer}
        for policy in ("nearest", "spread"):
            plan = assign(self.settings, short, fewer, policy, times)
            self.assertEqual(
                Counter(r["status"] for r in plan), {"assigned": 150, "unassigned": 150}
            )
            self.assertTrue(all(not r["taxi_id"] and r["reserved_s"] is None for r in plan[150:]))

    def test_time_order_slots_and_earliest_arrival_policy(self):
        requests, taxis = self.inputs()
        requests = [
            dict(r, request_s=1802, walk_A_s=120, walk_B_s=140, walk_C_s=600) for r in requests[:5]
        ]
        times = {t["taxi_id"]: dict(A=99.1, B=10, C=30) for t in taxis}
        nearest = assign(self.settings, requests[::-1], taxis, "nearest", times)
        spread = assign(self.settings, requests, taxis, "spread", times)
        self.assertEqual([r["request_id"] for r in nearest], [r["request_id"] for r in requests])
        self.assertEqual([r["zone"] for r in nearest], list("AAAAA"))
        self.assertEqual([r["zone"] for r in spread], list("AABBA"))
        self.assertEqual([r["reserved_s"] for r in nearest], [1925, 1925, 1955, 1955, 1985])
        self.assertEqual(spread[0]["depart_s"], 1825)
        self.assertEqual(spread[0]["plan_s"], 1805)
        for plan in (nearest, spread):
            released = defaultdict(int)
            for row in plan:
                key = row["zone"], row["slot"]
                self.assertIn(row["slot"], (0, 1))
                self.assertGreaterEqual(row["reserved_s"], released[key])
                self.assertGreaterEqual(row["reserved_s"], row["plan_s"] + row["walk_s"])
                self.assertGreaterEqual(row["depart_s"], row["plan_s"])
                self.assertEqual(row["reserved_s"], row["depart_s"] + row["approach_s"])
                self.assertEqual(row["release_s"], row["reserved_s"] + 30)
                released[key] = row["release_s"]

    def test_unreachable_curbs_walk_limit_and_fixed_pairing(self):
        requests, taxis = self.inputs()
        request = dict(requests[0], walk_A_s=120, walk_B_s=360, walk_C_s=601)
        times = {request["taxi_id"]: dict(A=500, B=60, C=10)}
        self.assertEqual(assign(self.settings, [request], taxis, "nearest", times)[0]["zone"], "A")
        self.assertEqual(assign(self.settings, [request], taxis, "spread", times)[0]["zone"], "B")
        times[request["taxi_id"]] = dict(A=None, B=float("inf"), C=10)
        self.assertEqual(
            assign(self.settings, [request], taxis, "nearest", times)[0]["status"], "unassigned"
        )
        with self.assertRaises(ValueError):
            assign(
                self.settings, [request, dict(request, request_id="extra")], taxis, "spread", times
            )
        with self.assertRaises(ValueError):
            assign(self.settings, requests, taxis, "unknown", times)
