import unittest
from xml.etree import ElementTree as ET
from .network import protect_left_turns


class TurnClearanceTest(unittest.TestCase):
    def test_keep_vehicle_at_stop_line_before_left_turn_and_preserve_other_links(self):
        root = ET.fromstring("""<net>
        <connection from="a" to="b" fromLane="0" toLane="1" via=":J_0_0" dir="l"/>
        <connection from="a" to="c" fromLane="1" toLane="1" via=":J_1_0" dir="s"/>
        <connection from="b" to="c" fromLane="0" toLane="2" via=":J_2_0" dir="l"/>
        <connection from="b" to="d" fromLane="0" toLane="2" via=":J_3_0" dir="l"/>
        <connection from=":J_0" to="b" fromLane="0" toLane="1" via=":J_5_0" dir="l"/>
        </net>""")
        ops = ET.fromstring(
            """<connections><delete from="b" to="d" fromLane="0" toLane="2"/></connections>"""
        )
        self.assertEqual(protect_left_turns(root, ops), 2)
        self.assertEqual([c.get("from") for c in ops.findall("connection")], ["a", "b"])
        self.assertEqual(ops[1].get("contPos"), "0")
        self.assertEqual(ops[2].get("toLane"), "2")
        self.assertIsNone(ops[0].get("contPos"))

    def test_separate_shallow_forks_only_with_an_alternative_through_lane(self):
        from .network import separate_forks

        root = ET.fromstring("""<net>
        <connection from="475470487" to="46677380#0" fromLane="0" toLane="0" dir="R"/>
        <connection from="475470487" to="218683625#0" fromLane="0" toLane="0" dir="s"/>
        <connection from="475470487" to="218683625#0" fromLane="0" toLane="1" dir="s"/>
        <connection from="475470487" to="218683625#0" fromLane="1" toLane="2" dir="s"/>
        <connection from="1595174756#9" to="1336757587#0" fromLane="0" toLane="0" dir="R"/>
        <connection from="1595174756#9" to="218790197#1" fromLane="0" toLane="0" dir="s"/>
        </net>""")
        actions = ET.Element("connections")
        self.assertEqual(separate_forks(root, actions), {"475470487": 2})
        self.assertEqual(
            [(a.tag, a.get("fromLane"), a.get("toLane")) for a in actions],
            [("delete", "0", "0"), ("delete", "0", "1")],
        )
