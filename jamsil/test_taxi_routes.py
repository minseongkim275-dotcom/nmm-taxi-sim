"""Route extension tests on small in-memory SUMO graphs."""

import unittest

from sumolib.net import Net

from .taxi_routes import variants


class TaxiRoutesTest(unittest.TestCase):
    def setUp(self):
        self.net = Net()
        self.entry = self.edge("in", "a", "b", 150)
        self.curb = self.edge("stop", "b", "c", 220)
        self.exit = self.edge("out", "c", "d", 130)
        self.core = self.entry, self.curb, self.exit
        self.link(self.entry, self.curb)
        self.link(self.curb, self.exit)

    def edge(self, name, start, end, length, kind="residential", allow="passenger taxi"):
        e = self.net.addEdge(name, start, end, 2, "", "", "highway." + kind)
        self.net.addLane(e, 12, length, 3, allow=allow)
        return e

    def link(self, a, b, direction="s", allow=None):
        self.net.addConnection(
            a, b, a.getLanes()[0], b.getLanes()[0], direction, "", -1, -1, allow, None, "M"
        )

    def test_preserves_stand_and_can_extend_either_or_both_ends(self):
        source = self.edge("home", "u", "v", 400)
        approach = self.edge("approach", "v", "a", 200)
        exit_road = self.edge("station", "d", "x", 520)
        self.link(source, approach, "l")
        self.link(approach, self.entry, "r")
        self.link(self.exit, exit_road, "l")
        paths = variants(self.core, "N", 7, {"stop"})
        self.assertEqual(paths[0], self.core)
        before, after = (source, approach), (exit_road,)
        self.assertCountEqual(
            paths[1:], [before + self.core, self.core + after, before + self.core + after]
        )

    def test_no_extension_through_counter_private_lane_or_prohibited_turn(self):
        for name in ("curb2", "counter", "uturn", "taxi_only", "no_taxi", "no_car"):
            e = self.edge(
                name, "d", name, 400, allow="taxi" if name == "taxi_only" else "passenger taxi"
            )
            self.link(
                self.exit,
                e,
                "t" if name == "uturn" else "s",
                {"no_taxi": "passenger", "no_car": "taxi"}.get(name),
            )
        self.link(self.edge("back", "b", "a", 410), self.entry)
        self.link(self.edge("restricted", "p", "a", 410), self.entry, allow="passenger")
        self.link(self.exit, self.edge("too-short", "d", "f", 349))
        self.link(self.exit, self.edge("too-long", "d", "g", 1501))
        self.link(self.exit, self.edge("ramp", "d", "h", 500, "motorway_link"))
        self.assertEqual(variants(self.core, "S", 7, {"counter", "curb2"}), [self.core])

    def test_avoid_approach_exit_loops_and_overlong_pairs(self):
        self.link(self.edge("before", "x", "a", 800), self.entry)
        self.link(self.exit, self.edge("loop", "d", "x", 450))
        self.link(self.exit, self.edge("far", "d", "y", 900))
        paths = variants(self.core, "N", 11, set())
        self.assertEqual(len(paths), 4)
        self.assertTrue(all(len(p) <= 4 for p in paths))

    def test_many_endpoints_are_distinct_seeded_and_bounded(self):
        for i in range(40):
            self.link(self.exit, self.edge(f"e{i}", "d", f"x{i}", 400 + 20 * i))
        paths = variants(self.core, "N", 7, set())
        self.assertEqual(len(paths), 16)
        self.assertEqual(len(set(paths)), len(paths))
        self.assertEqual(paths, variants(self.core, "N", 7, set()))
        self.assertNotEqual(paths, variants(self.core, "N", 8, set()))
