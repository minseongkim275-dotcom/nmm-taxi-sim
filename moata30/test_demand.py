"""Offline checks for the Jamsil preset and paired random streams."""

import csv
import json
import math
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from demand import generate


def _ecef(lat, lon):
    """Independent WGS84 chord-distance check, within 3 cm over 30 km."""
    phi, lam = map(math.radians, (lat, lon))
    e2 = 0.006694379990141317
    n = 6378137 / math.sqrt(1 - e2 * math.sin(phi)**2)
    return (n * math.cos(phi) * math.cos(lam), n * math.cos(phi) * math.sin(lam),
            n * (1 - e2) * math.sin(phi))


class DemandTests(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads(Path(__file__).with_name("settings.json").read_text(encoding="utf-8"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def run_case(self, seed=11, pattern="concentrated", supply="normal", level="normal"):
        return generate(self.out, self.cfg, seed, pattern, supply, level)

    def test_jamsil_counts_and_time_windows(self):
        requests, taxis, background = self.run_case()
        times = [r["request_s"] for r in requests]
        self.assertEqual(times, sorted(times))
        self.assertEqual(Counter((t - 1800) // 900 for t in times),
                         {0: 180, 1: 60, 2: 39, 3: 21})
        self.assertEqual(Counter(r["gate"] for r in requests[:180]), {"A": 144, "B": 18, "C": 18})
        self.assertEqual(Counter((r["low_m"], r["high_m"]) for r in requests),
                         {(1200, 5000): 90, (5000, 15000): 135, (15000, 30000): 75})
        self.assertEqual(len({r["passenger_id"] for r in requests}), 300)
        self.assertEqual(len({v["taxi_id"] for v in taxis}), 300)
        self.assertEqual(len({v["vehicle_id"] for v in background}), 10800)
        for hour in range(3):
            rows = [v for v in background if v["depart_s"] // 3600 == hour]
            self.assertEqual(len(rows), 3600)
            self.assertEqual(sum(v["local"] for v in rows), 1080)

    def test_radius_and_bands(self):
        requests, taxis, _ = self.run_case()
        center = _ecef(37.515889, 127.072750)
        boundary = json.loads((self.out / "radius30km.geojson").read_text())
        ring = boundary["geometry"]["coordinates"][0]
        self.assertEqual(len(ring), 721)
        self.assertEqual(ring[0], ring[-1])
        self.assertEqual(len(set(map(tuple, ring))), 720)
        for lon, lat in ring:
            self.assertAlmostEqual(math.dist(center, _ecef(lat, lon)), 30000, delta=0.04)
        for row in requests + taxis:
            chord = math.dist(center, _ecef(row["lat"], row["lon"]))
            self.assertGreaterEqual(chord, row.get("low_m", 1000) - 0.04)
            self.assertLessEqual(chord, row.get("high_m", 3000))

    def test_policy_inputs_reproducible_and_isolated(self):
        base, fleet, traffic = self.run_case()
        before = {file: file.read_bytes() for file in self.out.iterdir()}
        self.run_case()
        for file, raw in before.items():
            self.assertEqual(file.read_bytes(), raw)
        uniform, short, same_traffic = self.run_case(pattern="uniform", supply="short")
        self.assertEqual(sum(r["gate"] == "A" for r in uniform[:180]), 60)
        for r, other in zip(base, uniform):
            self.assertEqual(dict(r, gate=other["gate"]), other)
        self.assertEqual(short, fleet[:150])
        self.assertEqual(same_traffic, traffic)
        changed, _, high = self.run_case(seed=101, level="high")
        self.assertNotEqual(base, changed)
        self.assertEqual(len(high), 21600)

    def test_empty_traffic_and_partial_hour(self):
        self.cfg["background_per_hour"]["normal"] = 0
        self.assertEqual(self.run_case()[2], [])
        with (self.out / "background.csv").open(newline="") as src:
            self.assertEqual(next(csv.reader(src)), ["vehicle_id", "depart_s", "local", "route_seed"])
        self.cfg["tail_s"] += 360
        traffic = self.run_case(level="low")[2]
        self.assertEqual(len(traffic), 3 * 1800 + 180)
        self.assertEqual(sum(v["local"] for v in traffic[-180:]), 54)

    def test_invalid_bands(self):
        self.cfg["destinations"][0][2] -= 1
        with self.assertRaisesRegex(ValueError, "count"):
            self.run_case()
        self.cfg["destinations"][0][1] = 30001
        with self.assertRaisesRegex(ValueError, "distance"):
            self.run_case()


if __name__ == "__main__":
    unittest.main()
