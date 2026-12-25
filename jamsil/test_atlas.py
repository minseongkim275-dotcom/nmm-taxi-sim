import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from micro.replay import trajectories
from jamsil.atlas import heights, topology


class AtlasTest(unittest.TestCase):
    def test_directed_turn_via_internal_lane_and_signal_link_index(self):
        fixture = ET.fromstring("""<net>
        <edge id="a" name="올림픽로"><lane id="a_0" index="0" length="9" shape="1,0 10,0"/></edge>
        <edge id=":mid" function="internal"><lane id=":mid_0" index="0" length="2" shape="10,0 12,0"/></edge>
        <edge id="b"><lane id="b_0" index="0" length="1" shape="12,0 13,0"/></edge>
        <edge id=":c" function="crossing"><lane id=":c_0" index="0" length="2" shape="12,0 12,2"/></edge>
        <connection from="a" fromLane="0" to="b" toLane="0" via=":mid_0" tl="J" linkIndex="1" dir="l"/>
        <connection from=":mid" fromLane="0" to="b" toLane="0"/>
        <tlLogic id="J" offset="5"><phase state="rG" duration="20"/></tlLogic></net>""")
        data = topology(fixture)
        self.assertEqual(data["lanes"][0]["next"], [1])
        self.assertEqual(data["lanes"][1]["next"], [2])
        self.assertEqual(data["lights"]["J"]["links"], [[0, 1, "l"]])
        self.assertEqual(data["crossings"], [":c"])

    def test_road_class_height_and_foot_paths_reach_the_map(self):
        osm = ET.fromstring("""<osm>
        <way id="1"><tag k="bridge" v="yes"/><tag k="layer" v="2"/></way>
        <way id="2"><tag k="tunnel" v="yes"/></way>
        <way id="3"><tag k="tunnel" v="building_passage"/></way></osm>""")
        self.assertEqual(heights(osm), {"1": 2, "2": -1})
        net = ET.fromstring("""<net>
        <edge id="1#0" type="highway.trunk_link"><lane id="1#0_0" index="0" length="9" shape="1,0 10,0"/></edge>
        <edge id=":j" function="internal"><lane id=":j_0" index="0" length="2" shape="10,0 12,0"/></edge>
        <edge id="9" type="highway.service"><lane id="9_0" index="0" length="1" allow="pedestrian delivery" shape="12,0 13,0"/></edge>
        <edge id="8" type="highway.footway"><lane id="8_0" index="0" length="1" allow="pedestrian" shape="12,0 13,0"/></edge>
        <edge id=":k" function="internal"><lane id=":k_0" index="0" length="2" shape="10,0 12,0"/></edge>
        <junction id="j" type="priority" incLanes="1#0_0" shape="0,0 1,0 1,1"/>
        <junction id="k" type="priority" incLanes="8_0" shape="0,0 1,0 1,1"/>
        <connection from="1#0" fromLane="0" to="9" toLane="0" via=":j_0"/>
        <connection from=":j" fromLane="0" to="9" toLane="0"/>
        <connection from="8" fromLane="0" to="8" toLane="0" via=":k_0"/>
        </net>""")
        data = topology(net, heights(osm))
        road, turn, alley, walk, step = data["lanes"]
        self.assertEqual((road["type"], road["kind"], road["level"]), ("road", "trunk", 2))
        self.assertEqual((alley["type"], alley["kind"]), ("service", "service"))
        self.assertEqual(turn["kind"], "trunk")
        self.assertNotIn("level", turn)
        self.assertEqual((walk["type"], step.get("foot")), ("sidewalk", True))
        self.assertEqual([j.get("foot", False) for j in data["junctions"]], [False, True])

    def test_crossing_membership_in_district_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.xml"
            path.write_text(
                '<fcd-export><timestep time="1"><person id="p" x="2" y="5" speed="1" edge=":j_c2"/></timestep></fcd-export>'
            )
            person = trajectories(path, [], [":j_c2"])["persons"][0]
            self.assertEqual(person["track"][0][-1], 1)
