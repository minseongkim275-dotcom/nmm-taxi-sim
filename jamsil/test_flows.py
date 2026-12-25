import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

from . import flows


def edge(name, shape):
    e = Mock()
    e.getName.return_value = name
    e.getID.return_value = name
    e.getShape.return_value = shape
    e.getLength.return_value = 100
    e.getFunction.return_value = ""
    e.allows.return_value = True
    e.getAllowedOutgoing.return_value = {}
    e.getIncoming.return_value = {}
    return e


class FlowTest(unittest.TestCase):
    def test_real_counters_only_share_vehicles_along_bundang_suseo(self):
        self.assertIn(("F-07", "C-17"), flows.CHAINS)
        self.assertIn(("D-42",), flows.CHAINS)
        self.assertIn(("OLY",), flows.CHAINS)
        self.assertCountEqual(
            [site for group in flows.CHAINS for site in group], flows.INBOUND.keys()
        )

    def test_local_stream_stays_on_bridge_and_stops_at_the_first_signal(self):
        edges = [edge(str(i), [(0, 100 * i), (0, 100 * (i + 1))]) for i in range(5)]
        for i, e in enumerate(edges):
            lane = Mock()
            lane.getParam.return_value = ["approach", "bridge", "bridge", "bridge", "exit"][i]
            e.getLanes.return_value = [lane]
            e.getLaneNumber.return_value = 3
            e.getToNode.return_value.getType.return_value = "priority"
            if i:
                e.getIncoming.return_value = {edges[i - 1]: [Mock()]}
                edges[i - 1].getAllowedOutgoing.return_value = {e: [Mock()]}
        marker = edges[2]
        self.assertEqual(flows._extend((marker,), {marker}, {"bridge"}), tuple(edges[1:4]))
        edges[1].getToNode.return_value.getType.return_value = "traffic_light"
        self.assertEqual(flows._extend((marker,), {marker}, {"bridge"}), tuple(edges[2:4]))

    def test_bridge_stream_includes_the_same_road_right_before_the_bridge(self):
        import gzip

        osm = """<osm>
        <way id="1"><nd ref="a"/><nd ref="b"/><tag k="name" v="영동대로"/></way>
        <way id="2"><nd ref="b"/><nd ref="c"/><tag k="name" v="영동대로"/><tag k="bridge" v="yes"/></way>
        <way id="3"><nd ref="b"/><nd ref="d"/><tag k="name" v="옆길"/></way>
        <way id="4"><nd ref="z"/><nd ref="a"/><tag k="name" v="영동대로"/></way></osm>"""
        with TemporaryDirectory() as folder:
            path = Path(folder) / "roads.osm.gz"
            path.write_bytes(gzip.compress(osm.encode()))
            with patch.object(flows, "OSM", path):
                self.assertEqual(flows._bridge_ways(), {"1", "2"})

    def test_match_by_name_and_direction_even_if_opposite_side_is_closer(self):
        backward = edge("송파대로", [(0, 100), (0, 0)])
        forward = edge("송파대로", [(10, 0), (10, 100)])
        link = edge("옆길", [(3, 0), (3, 100)])
        internal = edge("송파대로", [(1, 0), (1, 100)])
        internal.getFunction.return_value = "internal"
        edges = [backward, internal, link, forward]
        match, dist, offset = flows.match(edges, (1, 30), "송파대로", (0, 1))
        self.assertIs(match, forward)
        self.assertEqual((dist, offset), (9, 30))
        with self.assertRaises(ValueError):
            flows.match(edges, (1000, 0), "송파대로", (0, 1))

    def test_consecutive_counters_share_through_flow_and_keep_only_residual(self):
        first = edge("a", [(0, 0), (0, 100)])
        second = edge("b", [(0, 100), (0, 200)])
        first.getAllowedOutgoing.return_value = {second: [Mock()]}
        net = Mock()
        net.getShortestPath.return_value = ((first, second), 200)
        pair = [(first, 200), (second, 240)]
        parts = flows.combine(net, pair, {first, second})
        self.assertEqual(sum(rate for _, rate in parts), 240)
        for marker, expected in pair:
            self.assertEqual(sum(r for path, r in parts if marker in path), expected)
        self.assertEqual(parts[0], ((first, second), 200))
        net.getShortestPath.return_value = (None, float("inf"))
        self.assertEqual(
            flows.combine(net, pair, {first, second}), [((first,), 200), ((second,), 240)]
        )

    def test_no_detours_via_unrelated_counters(self):
        a, b, c = [edge(k, [(0, 0), (0, 100)]) for k in "abc"]
        net = Mock()
        net.getShortestPath.return_value = ((a, b, c), 300)
        self.assertEqual(
            flows.combine(net, [(a, 100), (c, 100)], {a, b, c}),
            [((a,), 100), ((c,), 100)],
        )

    def test_seeded_sorted_departures_and_assignment_rates(self):
        a, b = [edge(k, [(0, 0), (0, 100)]) for k in "ab"]
        a.getAllowedOutgoing.return_value = {b: [Mock()]}
        rows = [{"station": "test", "edge": "a", "direction": "inbound", "target": 240}]
        with patch.object(flows, "plan", return_value=([((a, b), 240)], rows)):
            vehicles, meta = flows.background(Mock(), 7, scale=1.5)
            again, _ = flows.background(Mock(), 7, scale=1.5)
            other, _ = flows.background(Mock(), 8, scale=1.5)
        self.assertEqual(list(map(ET.tostring, vehicles)), list(map(ET.tostring, again)))
        self.assertNotEqual(list(map(ET.tostring, vehicles)), list(map(ET.tostring, other)))
        self.assertEqual(meta[0]["rate"], 360)
        self.assertEqual(meta[0]["target"], 240)
        times = [float(v.get("depart")) for v in vehicles]
        self.assertEqual(times, sorted(times))
        self.assertLess(max(times), 750)
        self.assertGreaterEqual(min(times), 0)
        self.assertEqual(len({v.get("id") for v in vehicles}), len(vehicles))
        self.assertTrue(all(v.find("route").get("edges") == "a b" for v in vehicles))
        self.assertTrue(
            all(v.get("type") == "car" and v.get("departLane") == "best" for v in vehicles)
        )
        json.dumps(meta, allow_nan=False)

    def test_bad_scale_never_starts_generation(self):
        for scale in (0, -1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                flows.background(Mock(), 7, scale=scale)


class DetectorTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.net = Mock()
        road = edge("marker", [(10, 20), (10, 60), (70, 60)])
        lanes = [Mock(), Mock(), Mock()]
        for i, lane in enumerate(lanes):
            lane.getID.return_value = f"marker_{i}"
            lane.getLength.return_value = 100
            lane.allows.return_value = i > 0
        road.getLanes.return_value = lanes
        self.net.getEdge.return_value = road
        self.rows = [
            {
                "station": "D-44",
                "direction": "inbound",
                "edge": "marker",
                "offset_m": 100.0,
                "target": 845.94,
                "rate": 1268.91,
            }
        ]
        self.root = ET.Element("additional")
        flows.add_detectors(self.root, self.net, self.rows)
        self.loops = self.root.findall("inductionLoop")

    def test_detectors_use_vehicle_lanes_and_interior_locations(self):
        self.assertEqual([row.get("lane") for row in self.loops], ["marker_1", "marker_2"])
        self.assertTrue(all(float(row.get("period")) == 150 for row in self.loops))
        self.assertTrue(all(float(row.get("pos")) == 95 for row in self.loops))
        row = self.rows[0]
        self.assertEqual((row["x"], row["y"]), (65, 60))

    def test_only_complete_crossings_in_last_five_minutes_count(self):
        data = ET.Element("detector")
        for loop in self.loops:
            for start, end, n in [(300, 450, 70), (450, 600, 8), (600, 750, 6), (750, 750.5, 50)]:
                ET.SubElement(
                    data,
                    "interval",
                    id=loop.get("id"),
                    begin=str(start),
                    end=str(end),
                    nVehContrib=str(n),
                    nVehEntered="99",
                )
        path = self.folder / self.loops[0].get("file")
        ET.ElementTree(data).write(path)
        summary = flows.detector_summary(self.folder, self.rows)[0]
        self.assertEqual(summary["count"], 28)
        self.assertAlmostEqual(summary["expected"], 845.94 / 12)
        self.assertAlmostEqual(summary["rate"], 1268.91)
        self.rows[0]["target"] = None
        self.assertIsNone(flows.detector_summary(self.folder, self.rows)[0]["expected"])
        data.remove(data[1])
        ET.ElementTree(data).write(path)
        self.assertIsNone(flows.detector_summary(self.folder, self.rows)[0]["count"])
        json.dumps(summary, allow_nan=False)
