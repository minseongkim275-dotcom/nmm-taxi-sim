import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from micro.replay import trajectories
from jamsil.atlas import topology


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

    def test_crossing_membership_in_district_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.xml"
            path.write_text(
                '<fcd-export><timestep time="1"><person id="p" x="2" y="5" speed="1" edge=":j_c2"/></timestep></fcd-export>'
            )
            person = trajectories(path, [], [":j_c2"])["persons"][0]
            self.assertEqual(person["track"][0][-1], 1)
