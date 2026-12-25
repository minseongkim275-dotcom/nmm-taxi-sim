import unittest
import xml.etree.ElementTree as ET

from jamsil.network import ROOT, prepare, extract, convert_args, set_back_stops


class NetworkTest(unittest.TestCase):
    def test_missing_attributes_only_same_road_and_directionality(self):
        osm = ET.fromstring("""<osm>
        <way id="1"><tag k="name" v="올림픽로"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/><tag k="lanes" v="6"/><tag k="maxspeed" v="40"/></way>
        <way id="2"><tag k="name" v="올림픽로"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/></way>
        <way id="3"><tag k="name" v="올림픽로"/><tag k="highway" v="primary"/></way>
        </osm>""")
        stats = prepare(osm)
        self.assertEqual(stats["lanes_imputed"], 1)
        self.assertEqual(osm[0].find("tag[@k='sidewalk']").get("v"), "right")
        self.assertEqual(stats["curb_sidewalks"], 2)
        self.assertEqual(osm[0].find("tag[@k='maxspeed']").get("v"), "40")
        self.assertEqual(osm[1].find("tag[@k='lanes']").get("v"), "6")
        self.assertEqual(osm[1].find("tag[@k='maxspeed']").get("v"), "50")
        self.assertIsNone(osm[2].find("tag[@k='lanes']"))

    def test_city_lanes_fill_gaps_and_a_bridge_does_not_set_the_whole_road(self):
        osm = ET.fromstring("""<osm>
        <way id="1"><tag k="name" v="영동대로"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/><tag k="bridge" v="yes"/><tag k="lanes" v="3"/></way>
        <way id="2"><tag k="name" v="영동대로"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/></way>
        <way id="3"><tag k="name" v="역삼로"/><tag k="highway" v="secondary"/></way>
        </osm>""")
        through = {("영동대로", "primary", True): 4, ("역삼로", "secondary", False): 2}
        stats = prepare(osm, through)
        self.assertEqual(
            [w.find("tag[@k='lanes']").get("v") for w in osm], ["3", "4", "4"]
        )
        self.assertEqual(stats["lanes_from_seoul"], 2)

    def test_whole_bridge_width_and_closed_roads_do_not_reach_the_lanes(self):
        osm = ET.fromstring("""<osm>
        <way id="1"><tag k="highway" v="trunk"/><tag k="width" v="27"/><tag k="lanes" v="3"/></way>
        <way id="2"><tag k="highway" v="residential"/><tag k="motor_vehicle" v="no"/></way>
        <way id="3"><tag k="highway" v="footway"/><tag k="width" v="2"/></way></osm>""")
        prepare(osm)
        self.assertIsNone(osm[0].find("tag[@k='width']"))
        self.assertEqual(osm[1].find("tag[@k='access']").get("v"), "no")
        self.assertEqual(osm[2].find("tag[@k='width']").get("v"), "2")

    def test_walking_and_cycle_paths_never_take_a_car_lane(self):
        osm = ET.fromstring("""<osm>
        <way id="1"><tag k="highway" v="cycleway"/><tag k="foot" v="yes"/><tag k="bicycle" v="yes"/></way>
        <way id="2"><tag k="highway" v="footway"/><tag k="bicycle" v="yes"/></way>
        <way id="3"><tag k="highway" v="cycleway"/></way></osm>""")
        prepare(osm)
        self.assertEqual(
            [w.find("tag[@k='highway']").get("v") for w in osm], ["footway", "footway", "cycleway"]
        )
        self.assertFalse(osm.findall(".//tag[@k='bicycle']"))
        types = ET.parse(ROOT / "walk.typ.xml").getroot()
        self.assertEqual({t.get("allow") for t in types}, {"pedestrian"})
        self.assertIn("walk.typ.xml", " ".join(convert_args("in", "out")))

    def test_unnamed_link_continues_with_the_lanes_of_the_road_it_joins(self):
        osm = ET.fromstring("""<osm>
        <node id="a" lat="37.5" lon="127.000"/><node id="b" lat="37.5" lon="127.001"/>
        <node id="c" lat="37.5" lon="127.002"/><node id="d" lat="37.5" lon="127.003"/>
        <node id="e" lat="37.501" lon="127.002"/>
        <way id="5"><nd ref="c"/><nd ref="e"/><tag k="highway" v="secondary"/><tag k="oneway" v="yes"/></way>
        <way id="1"><nd ref="a"/><nd ref="b"/><tag k="highway" v="secondary"/><tag k="oneway" v="yes"/><tag k="lanes" v="3"/></way>
        <way id="2"><nd ref="b"/><nd ref="c"/><tag k="highway" v="secondary"/><tag k="oneway" v="yes"/></way>
        <way id="3"><nd ref="c"/><nd ref="d"/><tag k="highway" v="secondary"/><tag k="oneway" v="yes"/></way>
        <way id="4"><nd ref="c"/><nd ref="e"/><tag k="highway" v="residential"/></way></osm>""")
        self.assertEqual(prepare(osm)["lanes_continued"], 2)
        self.assertEqual(len(osm.findall(".//tag[@k='lanes'][@v='3']")), 3)

    def test_extract_keeps_restrictions_and_discards_user_metadata(self):
        osm = ET.fromstring("""<osm><node id="1" user="x"/><node id="2"/>
        <way id="3"><nd ref="1"/><tag k="highway" v="residential"/></way>
        <way id="4"><nd ref="2"/><tag k="building" v="yes"/></way>
        <relation id="5"><member type="way" ref="3"/><tag k="type" v="restriction"/><tag k="restriction" v="no_u_turn"/></relation>
        </osm>""")
        clean = extract(osm)
        self.assertEqual([e.get("id") for e in clean], ["1", "3", "5"])
        self.assertIsNone(clean[0].get("user"))
        self.assertIn("--no-turnarounds.except-turnlane", convert_args("in", "out"))
        self.assertIn("--osm.turn-lanes", convert_args("in", "out"))

    def test_shared_pedestrian_crossing_is_not_a_vehicle_turn(self):
        osm = ET.fromstring("""<osm><way id="7"><tag k="highway" v="cycleway"/>
            <tag k="cycleway" v="crossing"/><tag k="foot" v="designated"/>
            <tag k="width" v="0.3"/><tag k="bicycle" v="designated"/></way></osm>""")
        prepare(osm)
        self.assertEqual(osm[0].find("tag[@k='highway']").get("v"), "footway")
        self.assertIsNone(osm[0].find("tag[@k='width']"))
        self.assertIsNone(osm[0].find("tag[@k='bicycle']"))

    def test_stop_line_moves_back_only_when_it_lies_beyond_crossing_traffic(self):
        def stops(end):
            return set_back_stops(
                ET.fromstring(f"""<net>
            <edge id="side" to="j"><lane id="side_0" length="{end}" shape="0,-50 0,{end - 50}"/></edge>
            <edge id="main" to="j"><lane id="main_0" length="50" shape="-60,0 -10,0"/></edge>
            <edge id=":j_0" function="internal"><lane id=":j_0_0" length="20" shape="-10,0 10,0"/></edge>
            <edge id=":j_1" function="internal"><lane id=":j_1_0" length="9" shape="0,{end - 50} 10,9"/></edge>
            <connection from="main" fromLane="0" to="x" toLane="0" via=":j_0_0"/>
            <connection from="side" fromLane="0" to="y" toLane="0" via=":j_1_0"/>
            </net>""")
            )

        beyond = stops(52)
        self.assertEqual([(e.get("id"), e.get("endOffset")) for e in beyond], [("side", "4.5")])
        self.assertEqual(len(stops(46)), 0)
