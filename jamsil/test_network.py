import unittest
import xml.etree.ElementTree as ET

from jamsil.network import prepare, extract, convert_args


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
