import unittest
from xml.etree import ElementTree as ET

from micro.network import NET


class NetworkTest(unittest.TestCase):
    def test_crossing_gets_protected_green_and_clearance(self):
        net = ET.parse(NET / "corridor.net.xml")
        phases = net.findall("tlLogic/phase")
        walk = [p for p in phases if p.get("state")[10] == "G"]
        self.assertEqual(len(walk), 1)
        self.assertGreaterEqual(float(phases[phases.index(walk[0]) - 1].get("duration")), 10)
        self.assertTrue(walk[0].get("state").startswith("rrr"))
        self.assertGreaterEqual(float(phases[phases.index(walk[0]) + 1].get("duration")), 22)
        self.assertEqual(sum(float(p.get("duration")) for p in phases), 120)

    def test_lanes(self):
        net = ET.parse(NET / "corridor.net.xml")
        for approach in "NEWS":
            links = [
                c
                for c in net.findall("connection")
                if c.get("from") == "from" + approach and c.get("tl")
            ]
            self.assertEqual(len(links), 3 if approach in "WE" else 2)
            for c in links:
                self.assertEqual(c.get("fromLane"), c.get("toLane"))
                self.assertIn(":J_", c.get("via"))

    def test_curb_stays_separate_on_both_sides(self):
        net = ET.parse(NET / "corridor.net.xml")
        for edge in ("fromE", "fromW", "toE", "toW"):
            for lane in net.findall(f'edge[@id="{edge}"]/lane')[1:]:
                self.assertEqual(
                    lane.get("allow"), "taxi" if lane.get("index") == "1" else "passenger"
                )
                for direction in ("changeLeft", "changeRight"):
                    self.assertEqual(lane.get(direction), "authority")

    def test_crossing_starts_inside_the_sidewalk(self):
        net = ET.parse(NET / "corridor.net.xml")
        lane = net.find('edge[@function="crossing"]/lane')
        # Six vehicle lanes plus 1.5 metres of waiting margin at each end.
        self.assertAlmostEqual(float(lane.get("length")), 6 * 3.4 + 2 * 1.5)
