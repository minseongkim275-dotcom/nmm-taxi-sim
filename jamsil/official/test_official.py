import unittest
import csv
import json
from io import StringIO, BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from jamsil.official.apply import (
    add_controls,
    crossing_controls,
    patch_osm,
    patch_signals,
    through_lanes,
)
from jamsil.official.load import cycle_seconds, make_approaches, signals, CARDINAL, KINDS


class StadiumConnectionsTest(unittest.TestCase):
    def test_outgoing_lanes_order_by_position_and_retain_only_map_connections(self):
        from jamsil.official.load import stadium_connections

        lanes = {5: "0", 6: "0", 7: "0", 10: "1", 20: "1", 30: "1"}
        offsets = {10: [(50, 1000)], 20: [(-90, 1000)], 30: [(1000, 10)]}
        links = [(5, 10, "S", "through"), (5, 30, "S", "right"), (7, 20, "S", "through")]
        info = stadium_connections(lanes, offsets, links)
        self.assertEqual(info["exits"]["N"], [20, 10])
        self.assertEqual(info["exits"]["E"], [30])
        self.assertEqual(info["connections"], [[5, 10], [5, 30], [7, 20]])

    def test_stadium_map_keeps_all_registered_links_without_inferred_turns(self):
        sites = json.loads(Path(__file__).with_name("map.json").read_text())["intersections"]
        self.assertEqual([s["id"] for s in sites if "exits" in s or "connections" in s], ["126"])
        stadium = next(s for s in sites if s["id"] == "126")
        self.assertEqual(
            stadium["exits"],
            {
                "N": [46, 47, 48, 49],
                "S": [7, 8, 9, 10, 11],
                "E": [68, 69, 70, 71],
                "W": [30, 31, 32, 33],
            },
        )
        self.assertEqual(
            stadium["connections"],
            [
                [1, 48],
                [1, 71],
                [2, 47],
                [3, 46],
                [5, 31],
                [6, 30],
                [21, 11],
                [22, 10],
                [23, 71],
                [24, 70],
                [25, 69],
                [26, 68],
                [27, 47],
                [28, 46],
                [41, 33],
                [42, 9],
                [43, 8],
                [44, 69],
                [45, 68],
                [61, 33],
                [61, 49],
                [62, 32],
                [63, 31],
                [64, 30],
                [65, 8],
                [66, 7],
            ],
        )


class ThroughLanesTest(unittest.TestCase):
    def road(self, extra=""):
        return ET.fromstring(f"""<osm>
        <node id="a" lat="37.498" lon="127"/><node id="b" lat="37.5" lon="127"/>
        <node id="c" lat="37.502" lon="127"/><node id="d" lat="37.504" lon="127"/>
        <way id="1"><nd ref="a"/><nd ref="b"/><nd ref="c"/><nd ref="d"/>
        <tag k="highway" v="secondary"/><tag k="name" v="역삼로"/>{extra}</way></osm>""")

    def sites(self, *lanes):
        side = lambda bearing, n: dict(bearing_deg=bearing, lanes=n + 1, through=n)
        return [
            dict(id=str(i), name="", lon=127, lat=37.5 + i * 0.002,
                 approaches={"S": side(180, n), "N": side(0, n)})
            for i, n in enumerate(lanes)
        ]

    def test_middle_of_a_way_counts_and_the_lower_median_is_used(self):
        key = ("역삼로", "secondary", False)
        self.assertEqual(through_lanes(self.road(), self.sites(2, 3)), {key: 2})
        self.assertEqual(through_lanes(self.road(), self.sites(2)), {key: 2})

    def test_bridges_and_unregistered_roads_are_not_guessed(self):
        self.assertEqual(
            through_lanes(self.road('<tag k="bridge" v="yes"/>'), self.sites(2, 2)), {}
        )
        self.assertEqual(through_lanes(self.road(), []), {})


class SourceTest(unittest.TestCase):
    def test_cycles_ignore_gaps_and_duplicate_reports(self):
        # Endpoints are clustered at one-second resolution for the same movement.
        ends = [50, 50, 51, 220, 390, 560, 900, 1070, 1240]
        self.assertEqual(cycle_seconds([ends]), 170)
        self.assertIsNone(cycle_seconds([[10, 160, 310]]))
        self.assertIsNone(cycle_seconds([[0, 80, 180, 300, 440, 600, 780]]))

    def test_lanes_are_unique_even_with_multiple_movements(self):
        lanes = {1: "0", 2: "0", 3: "1"}
        links = [(1, "N", "through"), (1, "N", "right"), (2, "N", "left")]
        offsets = {1: [(500, 2500), (0, 1000)], 2: [(200, 2500), (0, 1000)]}
        group = make_approaches(lanes, links, offsets)["N"]
        self.assertEqual(
            (group["lanes"], group["through"], group["right"], group["left"]), (2, 1, 1, 1)
        )

    def test_stadium_turn_slots_follow_physical_order_and_keep_gaps(self):
        lanes = {5: "0", 7: "0", 9: "0"}
        links = [(9, "S", "through"), (9, "S", "right"), (7, "S", "left")]
        offsets = {
            7: [(0, -2300), (0, -900)],
            5: [(300, -2300), (0, -900)],
            9: [(600, -2300), (0, -900)],
        }
        approach = make_approaches(lanes, links, offsets)["S"]
        self.assertEqual(approach["lane_ids"], [7, 5, 9])
        self.assertEqual(approach["turns"], ["left", None, "through;right"])

    def test_phase_endpoints_respect_hour_and_site_filter_and_tenths(self):
        header = [
            "DATA_ID",
            "TRSM_UTC_TIME",
            "TRSM_YEAR",
            "TRSM_MT",
            "TRSM_DY",
            "TRSM_HR",
            "TRSM_TM",
            "TRSM_MS",
            "ITST_ID",
        ]
        header += [
            f"{d}_{kind}_{field}"
            for d in CARDINAL
            for kind in KINDS
            for field in ("RMDR_CS", "STAT_NM")
        ]
        stream = StringIO()
        writer = csv.DictWriter(stream, header)
        writer.writeheader()
        for site, hour, timestamp, left in [
            ("999", 18, 32400000, 305),
            ("126", 17, 32399000, 315),
            ("126", 18, 32400000, 304),
            ("126", 18, 32401000, 294),
        ]:
            writer.writerow(
                dict(
                    DATA_ID="row",
                    ITST_ID=site,
                    TRSM_HR=hour,
                    TRSM_UTC_TIME=timestamp,
                    NT_STSG_RMDR_CS=left,
                    NT_STSG_STAT_NM="protected-Movement-Allowed",
                )
            )
        observed = signals(BytesIO(stream.getvalue().encode()), {"126": {}})
        self.assertEqual(observed["126"]["groups"]["N_through"], [18 * 3600 + 30])
        self.assertEqual(observed["126"]["observations"], 2)
        self.assertNotIn("999", observed)
        self.assertIsNone(observed["126"]["cycle_s"])


class PatchTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.src = Path(temp.name) / "before.xml"
        self.dst = Path(temp.name) / "after.xml"
        self.junctions = [
            dict(id="126", lat=37.5, lon=127, approaches={"N": dict(lanes=4, bearing_deg=0)})
        ]

    def test_change_only_the_unambiguous_one_way_approach(self):
        xml = """<osm>
        <node id="1" lat="37.502" lon="127"/><node id="2" lat="37.5006" lon="127"/>
        <node id="3" lat="37.5" lon="127"/>
        <way id="15"><nd ref="1"/><nd ref="2"/><nd ref="3"/>
          <tag k="highway" v="primary"/><tag k="oneway" v="yes"/><tag k="lanes" v="2"/></way>
        </osm>"""
        self.src.write_text(xml)
        result = patch_osm(self.src, self.dst, self.junctions)
        self.assertEqual(result["changed"], 1)
        self.assertEqual(self.src.read_text(), xml)
        root = ET.parse(self.dst)
        self.assertEqual(root.find("way[@id='15']/tag[@k='lanes']").get("v"), "4")
        self.assertEqual(
            sorted(w.find("tag[@k='lanes']").get("v") for w in root.findall("way")), ["2", "4"]
        )
        for replacement in ['v="no"', 'v="yes"/><tag k="turn:lanes" v="left|through"']:
            self.src.write_text(xml.replace('v="yes"', replacement))
            self.assertEqual(patch_osm(self.src, self.dst, self.junctions)["changed"], 0)
        self.src.write_text(xml)
        self.assertEqual(patch_osm(self.src, self.dst, self.junctions * 2)["changed"], 0)
        relation = '<relation id="42"><member type="way" ref="15" role="from"/></relation>'
        self.src.write_text(xml.replace("</osm>", relation + "</osm>"))
        self.assertEqual(patch_osm(self.src, self.dst, self.junctions)["changed"], 0)

    def test_signal_requires_observed_cycle_and_an_actual_junction(self):
        nodes = {"a": ET.Element("node"), "b": ET.Element("node")}
        positions = {"a": (0, 0), "b": (10, 2)}
        degree = {"a": 2, "b": 4}
        sites = [(self.junctions[0], (0, 0))]
        self.assertFalse(add_controls(nodes, positions, degree, sites, {}))
        timing = {"126": {"cycle_s": 160}}
        added = add_controls(nodes, positions, degree, sites, timing)
        self.assertEqual(added[0]["node"], "b")
        self.assertFalse(add_controls(nodes, positions, degree, sites, timing))

    def test_signal_needs_marked_crossings_on_two_roads_of_the_junction(self):
        def added(second, shared=False):
            crossing = '<tag k="highway" v="crossing"/><tag k="crossing:signals" v="yes"/>'
            root = ET.fromstring(
                f"<osm><node id='j'/><node id='a'>{crossing}</node><node id='b'>{crossing}</node></osm>"
            )
            nodes = {n.get("id"): n for n in root}
            positions = {"j": (0, 0), "a": (20, 0), "b": (0, 20)}
            names = {"j": {"A", "B"}, "a": {"A", "B"} if shared else {"A"}, "b": {second}}
            return crossing_controls(nodes, positions, {"j": 4, "a": 2, "b": 2}, names)

        self.assertEqual(added("B"), ["j"])
        self.assertEqual(added("A"), [])
        self.assertEqual(added("C"), [])
        self.assertEqual(added("C", shared=True), [])

    def test_stadium_south_split_leaves_unknown_turns_unassigned(self):
        self.src.write_text("""<osm>
        <node id="1" lat="37.4983" lon="127"/><node id="2" lat="37.49965" lon="127"/>
        <node id="3" lat="37.5" lon="127"/>
        <way id="218857634"><nd ref="1"/><nd ref="2"/><nd ref="3"/>
        <tag k="highway" v="secondary"/><tag k="oneway" v="yes"/><tag k="lanes" v="2"/></way></osm>""")
        for gap in (None, "through"):
            group = dict(lanes=3, bearing_deg=180, turns=["left", gap, "right"], lane_ids=[6, 4, 1])
            self.junctions[0]["approaches"] = {"S": group}
            result = patch_osm(self.src, self.dst, self.junctions)
            self.assertEqual(result["changed"], 1)
            tree = ET.parse(self.dst)
            entry, rest = tree.findall("way")
            shared = entry.find("nd").get("ref")
            self.assertEqual(shared, rest.findall("nd")[-1].get("ref"))
            split = tree.find(f"node[@id='{shared}']")
            self.assertAlmostEqual((37.5 - float(split.get("lat"))) * 111200, 80, places=2)
            self.assertIsNone(entry.find("tag[@k='turn:lanes']"))
            self.assertEqual(group["turns"][1], gap)
            self.assertEqual(result["matches"][0]["unassigned_lane_ids"], [] if gap else [4])

    def test_cycle_preserves_clearance_and_controlled_connections(self):
        xml = """<net>
          <location netOffset="0,0" convBoundary="0,0,1,1" origBoundary="0,0,1,1" projParameter="+proj=longlat +datum=WGS84"/>
          <tlLogic id="15" type="static" programID="0" offset="0">
            <phase duration="55" state="Gr"/><phase duration="4" state="yr"/>
            <phase duration="1" state="rr"/><phase duration="55" state="rG"/>
            <phase duration="4" state="ry"/><phase duration="1" state="rr"/>
          </tlLogic>
          <junction id="15" type="traffic_light" x="127" y="37.5"/>
          <connection from="a" to="b" tl="15" linkIndex="0"/>
        </net>"""
        self.src.write_text(xml)
        summary = patch_signals(self.src, self.dst, self.junctions, {"126": {"cycle_s": 160}})
        self.assertEqual(summary["changed"], 1)
        tree = ET.parse(self.dst)
        self.assertEqual(
            [int(p.get("duration")) for p in tree.findall("tlLogic/phase")], [75, 4, 1, 75, 4, 1]
        )
        self.assertEqual(
            tree.find("connection").attrib, ET.fromstring(xml).find("connection").attrib
        )
        self.assertEqual(patch_signals(self.src, self.dst, self.junctions, {})["changed"], 0)
