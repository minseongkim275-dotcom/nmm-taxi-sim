import unittest
from xml.etree import ElementTree as ET
from .network import protect_left_turns


class TurnClearanceTest(unittest.TestCase):
    def test_keep_vehicle_at_stop_line_before_left_turn_and_preserve_other_links(self):
        root = ET.fromstring("""<net>
        <edge id="a"><lane shape="0,0 10,0"/></edge><edge id="b"><lane shape="10,0 10,10"/></edge>
        <edge id="c"><lane shape="10,0 20,0"/></edge><edge id="d"><lane shape="10,10 0,10"/></edge>
        <edge id="back"><lane shape="10,3 0,3"/></edge>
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

    def test_u_turn_also_waits_at_the_stop_line_whatever_its_label(self):
        root = ET.fromstring("""<net>
        <edge id="a"><lane shape="0,0 10,0"/></edge><edge id="back"><lane shape="10,3 0,3"/></edge>
        <edge id="right"><lane shape="10,0 10,-10"/></edge>
        <connection from="a" to="back" fromLane="1" toLane="0" via=":J_0_0" dir="r"/>
        <connection from="a" to="right" fromLane="0" toLane="0" via=":J_1_0" dir="r"/>
        </net>""")
        ops = ET.Element("connections")
        self.assertEqual(protect_left_turns(root, ops), 1)
        self.assertEqual(ops[0].get("to"), "back")

    def test_only_a_plain_ramp_onto_a_main_road_takes_turns(self):
        from .network import alternate_merges

        def net(lane, ramp="highway.primary_link", extra=""):
            return ET.fromstring(f"""<net>
            <edge id="m" from="a" to="J" type="highway.primary"><lane/><lane/></edge>
            <edge id="r" from="b" to="J" type="{ramp}"><lane/></edge>
            <edge id="o" from="J" to="c" type="highway.primary"><lane/><lane/></edge>{extra}
            <junction id="J" type="priority" x="1" y="2"/>
            <connection from="m" to="o" fromLane="0" toLane="0"/>
            <connection from="r" to="o" fromLane="0" toLane="{lane}"/></net>""")

        self.assertEqual([n.get("type") for n in alternate_merges(net(0))], ["zipper"])
        self.assertFalse(len(alternate_merges(net(1))))
        self.assertFalse(len(alternate_merges(net(0, "highway.residential"))))
        side = '<edge id="s" from="J" to="d" type="highway.residential"><lane/></edge>'
        self.assertFalse(len(alternate_merges(net(0, extra=side))))
        path = '<edge id="p" from="d" to="J" type="highway.footway"><lane allow="pedestrian"/></edge>'
        self.assertEqual(len(alternate_merges(net(0, extra=path))), 1)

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
