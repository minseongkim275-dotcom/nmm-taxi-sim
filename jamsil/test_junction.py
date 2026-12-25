import unittest
from xml.etree import ElementTree as ET
from jamsil.junction import links, separate_exit


class JunctionTest(unittest.TestCase):
    def test_traffic_lanes_reversed_and_sidewalk_excluded(self):
        info = dict(
            approaches={"S": dict(lane_ids=[3, 2, 1])},
            exits={"N": [46, 47, 48]},
            connections=[[1, 48], [3, 46]],
        )
        result = links(info, {"S": "south"}, {"N": "north"})
        self.assertEqual(
            [(a.get("fromLane"), a.get("toLane")) for a in result.findall("connection")],
            [("1", "1"), ("3", "3")],
        )
        self.assertFalse(any(a.get("fromLane") == "0" for a in result))

    def test_exit_preserves_geometry_at_shared_endpoint(self):
        way = ET.fromstring("""<way id="1"><nd ref="a"/><nd ref="b"/><nd ref="c"/>
          <tag k="lanes" v="2"/></way>""")
        rest = separate_exit(way, 1, 4, 7)
        self.assertEqual([n.get("ref") for n in way.findall("nd")], ["a", "b"])
        self.assertEqual([n.get("ref") for n in rest.findall("nd")], ["b", "c"])
        self.assertEqual(way.find("tag[@k='lanes']").get("v"), "4")
        self.assertEqual(rest.find("tag[@k='lanes']").get("v"), "2")

    def test_only_remove_unregistered_vehicle_turns_on_matched_approaches(self):
        from jamsil.junction import overrides

        root = ET.fromstring("""<net>
        <connection from="a" fromLane="0" to="walk" toLane="0"/>
        <connection from="a" fromLane="1" to="b" toLane="1"/>
        <connection from="a" fromLane="1" to="uturn" toLane="1"/>
        <connection from="other" fromLane="2" to="u" toLane="1"/>
        </net>""")
        desired = ET.fromstring("""<connections>
        <connection from="a" fromLane="1" to="b" toLane="1"/>
        <connection from="a" fromLane="2" to="b" toLane="2"/>
        </connections>""")
        result = overrides(root, desired)
        self.assertEqual([e.get("to") for e in result.findall("delete")], ["uturn"])
        self.assertEqual([e.get("fromLane") for e in result.findall("connection")], ["2"])

    def test_slip_road_only_turns_right(self):
        from jamsil.junction import SLIP, overrides

        root = ET.fromstring(f"""<net>
        <connection from="{SLIP}" fromLane="0" to="south" toLane="1" dir="r"/>
        <connection from="{SLIP}" fromLane="0" to="west" toLane="4" dir="l"/>
        </net>""")
        result = overrides(root, ET.Element("connections"))
        self.assertEqual([(e.tag, e.get("to")) for e in result], [("delete", "west")])
