import unittest
from copy import deepcopy
from xml.etree import ElementTree as ET

from jamsil.restrictions import recover


class RecoverTest(unittest.TestCase):
    def setUp(self):
        self.osm = ET.fromstring("""
        <osm>
          <way id="11"><nd ref="100"/><nd ref="101"/><tag k="oneway" v="yes"/></way>
          <way id="12"><nd ref="101"/><nd ref="102"/></way>
          <way id="13"><nd ref="102"/><nd ref="103"/><tag k="oneway" v="yes"/></way>
          <relation id="77">
            <member type="way" role="from" ref="11"/>
            <member type="way" role="via" ref="12"/>
            <member type="node" role="" ref="101"/>
            <member type="way" role="to" ref="13"/>
            <tag k="type" v="restriction"/><tag k="restriction" v="no_u_turn"/>
          </relation>
        </osm>""")
        self.net = ET.fromstring("""
        <net>
          <edge id="src" from="100" to="cluster_99_101_102">
            <lane index="4"><param key="origId" value="11"/></lane>
          </edge>
          <edge id="dst" from="cluster_99_101_102" to="103">
            <lane index="3"><param key="origId" value="13"/></lane>
          </edge>
          <connection from="src" to="dst" fromLane="4" toLane="3" dir="t"/>
          <connection from="src" to="other" fromLane="4" toLane="0" dir="l"/>
        </net>""")

    def test_only_recover_an_explicit_restriction_on_a_merged_via_way(self):
        self.assertEqual(recover(self.net, self.osm, [])[0], [])
        actions, status = recover(self.net, self.osm, ["77", "77"])
        self.assertEqual(status["recovered_ids"], ["77"])
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].tag, "delete")
        self.assertEqual(
            actions[0].attrib, {"from": "src", "to": "dst", "fromLane": "4", "toLane": "3"}
        )
        self.assertEqual(len(self.net.findall("connection")), 2)

    def test_do_not_apply_time_vehicle_or_conflicting_restrictions(self):
        for tag, value in (
            ("restriction:conditional", "no_u_turn @ 07:00-23:00"),
            ("except", "bus"),
            ("restriction:taxi", "only_straight_on"),
        ):
            osm = deepcopy(self.osm)
            ET.SubElement(osm.find("relation"), "tag", k=tag, v=value)
            self.assertEqual(recover(self.net, osm, ["77"])[0], [])
        duplicate = deepcopy(self.osm.find("relation"))
        duplicate.set("id", "88")
        ET.SubElement(duplicate, "tag", k="except", v="bus")
        self.osm.append(duplicate)
        self.assertEqual(recover(self.net, self.osm, ["77"])[0], [])

    def test_do_not_infer_a_turn_from_geometry_or_partial_ids(self):
        for xpath, attribute, value in (
            ("connection", "dir", "l"),
            ("connection", "allow", "bus"),
            ("edge/lane/param", "value", "11 22"),
            ("edge/lane/param", "value", "111"),
            ("edge/lane", "allow", "pedestrian"),
        ):
            net = deepcopy(self.net)
            net.find(xpath).set(attribute, value)
            self.assertEqual(recover(net, self.osm, ["77"])[0], [])
        self.net[0].set("to", "cluster_1101_102")
        self.net[1].set("from", "cluster_1101_102")
        self.assertEqual(recover(self.net, self.osm, ["77"])[0], [])

    def test_skip_missing_or_ambiguous_movement_and_unrelated_member(self):
        self.net.append(deepcopy(self.net.find("connection")))
        self.assertEqual(recover(self.net, self.osm, ["77"])[0], [])
        self.net.remove(self.net[-1])
        self.osm.find("relation/member[@role='']").set("ref", "600")
        self.assertEqual(recover(self.net, self.osm, ["77"])[0], [])
        self.net.remove(self.net.find("connection"))
        self.assertEqual(recover(self.net, self.osm, ["77"])[0], [])
