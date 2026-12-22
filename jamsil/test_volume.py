"""Isolated fixtures for the detector-constrained 5km demand changes."""

from collections import Counter
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree as ET

from .volume import arrivals, regulate, baseline, profiles
from .flows import detector_summary


def car(i, route, time):
    v = ET.Element("vehicle", id=f"c{i}", depart=str(time), departSpeed="0")
    ET.SubElement(v, "route", edges=route)
    return v


def road(key, lanes, link=False):
    edge = Mock()
    edge.getID.return_value = key
    edge.getType.return_value = "highway.primary_link" if link else "highway.primary"
    edge.getLanes.return_value = [Mock(**{"allows.return_value": True}) for _ in range(lanes)]
    return edge


class VolumeTest(unittest.TestCase):
    def test_seeded_stratification_preserves_rate_and_within_period_randomness(self):
        one = arrivals(1852.86, 750, random.Random(7))
        self.assertEqual(one, arrivals(1852.86, 750, random.Random(7)))
        self.assertNotEqual(one, arrivals(1852.86, 750, random.Random(8)))
        self.assertEqual(sorted(one), one)
        self.assertTrue(all(0 <= x < 750 for x in one))
        self.assertLess(abs(len(one) - 1852.86 * 750 / 3600), 1)
        for n in Counter(int(x / 150) for x in one).values():
            self.assertLess(abs(n - 1852.86 * 150 / 3600), 1)
        self.assertEqual(arrivals(0, 750, random.Random(7)), [])
        self.assertLess(max(arrivals(2400, 215, random.Random(8))), 215)

    def test_main_carriageway_keeps_its_share_without_duplicating_trips(self):
        roads = {
            key: road(key, 1 if key == "ramp" else 3, key == "ramp")
            for key in ("start", "ramp", "main", "link", "screen", "tail")
        }
        roads["ramp"].getAllowedOutgoing.return_value = {
            roads["link"]: [Mock(**{"getToLane.return_value.getIndex.return_value": 0})]
        }
        cars = [car(i, "start ramp link screen tail", i * 10) for i in range(8)]
        cars.extend(car(8 + i, "start ramp link screen tail", 150 + i * 10) for i in range(8))
        before = [(v.get("id"), v.get("depart")) for v in cars]
        report = regulate(cars, roads, {"screen": ("main", "link", "screen")}, random.Random(4))
        self.assertEqual(report["screen"]["rerouted"], 12)
        self.assertEqual(before, [(v.get("id"), v.get("depart")) for v in cars])
        for batch in (cars[:8], cars[8:]):
            self.assertEqual(
                Counter(v[0].get("edges") for v in batch),
                {"main link screen tail": 6, "start ramp link screen tail": 2},
            )
            for v in batch:
                self.assertEqual(
                    v.get("departSpeed"), "max" if v[0].get("edges").startswith("main") else "0"
                )

    def test_parallel_entrances_can_use_two_distinct_receiving_lanes(self):
        roads = {
            k: road(k, 1 if k.startswith("r") else 4, k.startswith("r"))
            for k in ("r1", "r2", "main", "link", "screen")
        }
        for ramp in ("r1", "r2"):
            roads[ramp].getAllowedOutgoing.return_value = {
                roads["link"]: [
                    Mock(**{"getToLane.return_value.getIndex.return_value": i}) for i in [0, 1]
                ]
            }
        cars = [car(i, f"r{1 + i % 2} link screen", i) for i in range(12)]
        stats = regulate(cars, roads, {"screen": ("main", "link", "screen")}, random.Random(4))
        self.assertEqual(stats["screen"]["rerouted"], 8)

    def test_unobserved_reverse_flow_is_a_scenario_only(self):
        from .volume import modeled_rate

        flow = {"inbound": 1725.25, "outbound": None}
        self.assertEqual(modeled_rate("D-39", flow, "outbound"), 1725.25)
        self.assertIsNone(flow["outbound"])
        self.assertIsNone(modeled_rate("other", flow, "outbound"))
        self.assertEqual(modeled_rate("D-39", dict(flow, outbound=0), "outbound"), 0)

    def test_pedestrian_gap_covers_one_walking_step(self):
        from .service import walker_type, STEP, WALK_SPEED

        root = ET.Element("routes")
        walker_type(root)
        walker = root.find("vType")
        self.assertEqual(walker.get("vClass"), "pedestrian")
        self.assertGreaterEqual(float(walker.get("minGap")), STEP * WALK_SPEED)

    def test_cars_and_taxis_wait_for_conflicting_traffic(self):
        from .service import vehicle_types

        root = ET.Element("routes")
        vehicle_types(root)
        self.assertEqual({v.get("id") for v in root}, {"car", "taxi"})
        for v in root:
            self.assertEqual(v.get("jmAdvance"), "0")
            self.assertEqual(v.get("jmExtraGap"), v.get("minGap"))
            self.assertGreater(float(v.get("jmTimegapMinor")), float(v.get("tau")))

    def test_outer_lane_at_five_lane_split_is_for_exits_only(self):
        from .network import separate_forks

        net = ET.fromstring("""<net>
        <connection from="908608594" to="908608595#1" fromLane="0" toLane="0" dir="R"/>
        <connection from="908608594" to="908608597#0" fromLane="0" toLane="0" dir="s"/>
        <connection from="908608594" to="908608597#0" fromLane="1" toLane="1" dir="s"/>
        </net>""")
        edits = ET.Element("connections")
        self.assertEqual(separate_forks(net, edits), {"908608594": 1})
        self.assertEqual(
            (edits[0].tag, edits[0].get("to"), edits[0].get("fromLane")),
            ("delete", "908608597#0", "0"),
        )

    def test_opposing_turns_do_not_share_a_green_and_pedestrian_phase_is_untouched(self):
        from .official.apply import separate_approaches

        logic = ET.fromstring("""<tlLogic>
        <phase duration="70" state="GggGr"/>
        <phase duration="4" state="yyyyr"/>
        <phase duration="86" state="rrrrG"/>
        </tlLogic>""")
        self.assertFalse(separate_approaches(logic, {0, 1}, {3}))
        self.assertEqual(len(logic), 3)
        self.assertTrue(separate_approaches(logic, {0, 1}, {2, 3}))
        self.assertEqual(
            [(p.get("state"), int(p.get("duration"))) for p in logic],
            [("Ggrrr", 32), ("yyrrr", 4), ("rrrrr", 2), ("rrgGr", 32), ("rryyr", 4), ("rrrrG", 86)],
        )
        self.assertEqual(sum(int(p.get("duration")) for p in logic), 160)
        self.assertFalse(separate_approaches(logic, {0, 1}, {2, 3}))

    def test_scarce_valid_and_unmeasured_directions_are_not_zero_filled(self):
        sites, hourly = profiles()
        self.assertEqual(sites["D-39"]["road"], "남부순환로")
        self.assertAlmostEqual(sites["D-39"]["targets"]["inbound"], 1725.25)
        self.assertIsNone(sites["D-39"]["targets"]["outbound"])
        self.assertEqual(hourly["D-39"]["inbound"]["22"]["days"], 4)
        self.assertNotIn("OLY", hourly)
        self.assertIn("C-16", hourly)

    def test_previous_counts_only_apply_to_same_case_and_sample_window(self):
        self.assertEqual(baseline(500, 7, 450, 750)["C-16"]["inbound"], 110)
        self.assertFalse(baseline(500, 8, 450, 750))
        self.assertFalse(baseline(501, 7, 450, 750))
        self.assertFalse(baseline(500, 7, 300, 750))

    def test_speed_uses_completed_crossing_weights_and_empty_windows_are_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "detector.xml"
            rows = [dict(target=120, detectors=["a"]), dict(target=None, detectors=["b"])]
            path.write_text(
                '<detector><interval begin="450" end="600" id="a" speed="20" nVehContrib="2"/><interval begin="600" end="750" id="a" speed="10" nVehContrib="6"/></detector>'
            )
            good, absent = detector_summary(tmp, rows)
            self.assertEqual(good["speed_kmh"], 45)
            self.assertIsNone(absent["speed_kmh"])
            self.assertIsNone(absent["expected"])
