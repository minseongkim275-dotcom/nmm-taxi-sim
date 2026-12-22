"""Tiny lane graphs exercise filtering, direction, connectivity and curb fitting."""

import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from .roads import RoadGraph, passenger, project_on_lane, route_steps


class RoadsTest(unittest.TestCase):
    def test_lane_and_connection_permissions(self):
        self.assertFalse(passenger({"allow": "bus taxi"}))
        self.assertFalse(passenger({"disallow": "taxi passenger"}))
        self.assertTrue(passenger({"allow": "passenger taxi"}))
        self.assertTrue(passenger({}))

    def test_length_scaled_projection_on_bend(self):
        self.assertEqual(project_on_lane([(0, 0), (10, 0), (10, 10)], 40, (15, 5)), (30, 10, 5))

    def test_directional_routing_and_circle(self):
        graph, settings = self.fixture()
        # Drop a cul-de-sac, a bus-only lane and an edge ending outside.
        self.assertEqual({e.key for e in graph.roads if e.usable}, {"a", "b", "c"})
        self.assertNotIn("outside", graph.index)
        self.assertNotIn("bus", graph.index)
        self.assertEqual(graph.summary["restricted_turns"], 1)
        self.assertEqual(graph.summary["signals"], 1)
        curbs = graph.curbs(settings)
        self.assertEqual(curbs["A"]["lane"], "b_1")
        self.assertAlmostEqual(curbs["A"]["end"] - curbs["A"]["start"], 20)
        self.assertEqual(route_steps([1, 2, -9999], 0, 2), [0, 1, 2])
        with self.assertRaises(ValueError):
            route_steps([-9999, 2, -9999], 0, 2)

    def test_missing_or_out_of_range_override_is_fatal(self):
        graph, s = self.fixture()
        for edge in ["outside", "dead", "bus", "absent"]:
            s["curb_edge_overrides"] = {"A": edge}
            with self.assertRaisesRegex(ValueError, "A"):
                graph.curbs(s)

    def fixture(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        f = Path(folder.name) / "sample.net.xml.gz"
        edges = []
        for name, a, b in [
            ("a", 0, 60),
            ("b", 60, 120),
            ("c", 120, 0),
            ("outside", 60, 2000),
            ("dead", 80, 90),
            ("bus", 0, 100),
        ]:
            only = 'allow="bus"' if name == "bus" else ""
            edges.append(
                f'<edge id="{name}" type="highway.secondary"><lane index="0" id="{name}_0" allow="bus" shape="{a},0 {b},0" speed="10" length="60"/><lane index="1" id="{name}_1" {only} shape="{a},0 {b},0" speed="10" length="60"/></edge>'
            )
        links = [("a", "b"), ("b", "c"), ("c", "a"), ("a", "dead"), ("a", "outside")]
        for a, b in links:
            edges.append(f'<connection from="{a}" to="{b}" fromLane="1" toLane="1"/>')
        with gzip.open(f, "wt") as fp:
            fp.write(
                '<net><location projParameter="+proj=utm +zone=52 +datum=WGS84 +units=m" netOffset="-500000,0"/>'
                + "".join(edges)
                + '<connection from="a" to="c" fromLane="0" toLane="1"/><tlLogic id="1"/></net>'
            )
        s = dict(
            center=dict(lon=129, lat=0),
            radius_m=1000,
            curbs={"A": dict(name="one", lon=129.0008, lat=0, slots=2)},
            curb_edge_overrides={"A": "b"},
        )
        return RoadGraph(f, s), s

    def test_follow_all_internal_lanes_or_reject_turn(self):
        from .roads import resolve_turn

        lanes = {":x_0": (0.5, "1,0 2,1"), ":y_0": (1.25, "2,1 2,3")}
        self.assertEqual(resolve_turn(":x_0", lanes, {":x_0": ":y_0"}), (1.75, "1,0 2,1 2,1 2,3"))
        self.assertIsNone(resolve_turn(":x_0", lanes, {":x_0": ":blocked_1"}))
        self.assertIsNone(resolve_turn(":x_0", lanes, {":x_0": ":x_0"}))
