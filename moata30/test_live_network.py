"""Small OSM and SUMO fragments for verified joins, holds and preserved signal cycles."""

import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET

from . import live_network as live

LOCATION = (
    '<location netOffset="-500000,0" convBoundary="0,0,1,1" origBoundary="0,0,1,1"'
    ' projParameter="+proj=utm +zone=52 +datum=WGS84 +units=m"/>'
)


def edge(key, way, shape, lanes=2, a="p", b="q", name=""):
    body = "".join(
        f'<lane id="{key}_{i}" index="{i}" speed="10" length="50" shape="{shape}">'
        f'<param key="origId" value="{way}"/></lane>'
        for i in range(lanes)
    )
    return f'<edge id="{key}" from="{a}" to="{b}" name="{name}" type="highway.primary">{body}</edge>'


def link(a, b, i, j, turn="s", extra=""):
    return f'<connection from="{a}" to="{b}" fromLane="{i}" toLane="{j}" dir="{turn}" {extra}/>'


class Folder(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)


class OsmTest(Folder):
    def test_local_edits_merge_without_touching_other_roads_or_ids(self):
        src = self.path / "all.osm"
        src.write_text("""<osm version="0.6">
        <node id="1" lon="127.07" lat="37.51"/><node id="2" lon="127.071" lat="37.51"/>
        <node id="900" lon="127.5" lat="37.6"/><node id="901" lon="127.51" lat="37.6"/>
        <way id="5"><nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/><tag k="lanes" v="2"/></way>
        <way id="800"><nd ref="900"/><nd ref="901"/><tag k="highway" v="primary"/></way>
        <relation id="7"><member type="way" ref="5" role="from"/><tag k="type" v="restriction"/></relation>
        </osm>""")
        local, changed, out = (self.path / n for n in ("local.osm", "changed.osm", "out.osm"))
        live.local_osm(src, local, (127.07, 37.51), 3000)
        tree = ET.parse(local)
        root = tree.getroot()
        self.assertEqual({w.get("id") for w in root.findall("way")}, {"5", "801"})
        root.find("way[@id='5']/tag[@k='lanes']").set("v", "4")
        added = ET.Element("way", id="802")
        for ref in ("1", "903"):
            ET.SubElement(added, "nd", ref=ref)
        ET.SubElement(added, "tag", k="highway", v="primary")
        root.append(added)
        root.insert(0, ET.Element("node", id="903", lon="127.072", lat="37.51"))
        tree.write(changed)
        stats = live.merge_osm(src, local, changed, out)
        self.assertEqual(stats, dict(changed_ways=1, new_ways=1, changed_nodes=0, new_nodes=1))
        result = ET.parse(out)
        self.assertEqual([w.get("id") for w in result.findall("way")], ["5", "800", "802"])
        self.assertEqual(result.find("way[@id='5']/tag[@k='lanes']").get("v"), "4")
        self.assertEqual(len(result.findall("node")), 5)
        self.assertIsNotNone(result.find("node[@id='903']"))
        self.assertIsNotNone(result.find("relation[@id='7']"))


class RuleTest(Folder):
    def root(self, body):
        return ET.fromstring(f"<net>{LOCATION}{body}</net>")

    def fork(self, through):
        ways = live.FORKS["본선A"]
        body = edge("in", ways[0], "0,0 50,0") + edge("ramp", ways[1], "50,0 90,-9", 1)
        body += edge("on", ways[2], "50,0 100,0") + link("in", "ramp", 0, 0, "R")
        body += "".join(link("in", "on", i, i) for i in through)
        actions = ET.Element("connections")
        return actions, live.fork_lanes(self.root(body), actions)["본선A"]

    def test_exit_lane_needs_another_through_lane(self):
        actions, report = self.fork((0, 1))
        self.assertEqual([a.tag for a in actions], ["delete"])
        self.assertEqual(actions[0].get("to"), "on")
        self.assertTrue(report["applied"])
        actions, report = self.fork((0,))
        self.assertEqual(len(actions), 0)
        self.assertFalse(report["applied"])
        self.assertIn("직진", report["reason"])

    def test_fork_is_found_by_ramp_and_mainline_after_approach_id_changes(self):
        _, ramp, main = live.FORKS["본선C"]
        body = edge("in", "new-id", "0,0 50,0") + edge("ramp", ramp, "50,0 90,-9", 1)
        body += edge("on", main, "50,0 100,0") + link("in", "ramp", 0, 0, "R")
        body += link("in", "on", 0, 0) + link("in", "on", 1, 1)
        report = live.fork_lanes(self.root(body), ET.Element("connections"))
        self.assertTrue(report["본선C"]["applied"])
        self.assertFalse(report["본선A"]["applied"])

    def test_stadium_accepts_verified_way_when_joining_bends_its_last_metres(self):
        ways = {("S", True): "2"}
        self.assertFalse(self.stadium(bend=True)[1]["applied"])
        actions, report = self.stadium(bend=True, ways=ways)
        self.assertTrue(report["applied"])
        self.assertFalse(self.stadium(bend=True, ways=ways, lanes=2)[1]["applied"])

    def stadium(self, lanes=1, duplicate=False, bend=False, ways=None):
        # Four straight movements exist. MAP also lists W to S, absent from the net.
        legs = dict(N=(0, 1), E=(1, 0), S=(0, -1), W=(-1, 0))
        bearing = dict(N=0, E=90, S=180, W=270)
        body, site = "", dict(id="126", lon=129, lat=0, approaches={}, exits={})
        for n, (side, (x, y)) in enumerate(legs.items()):
            far, near = f"{x * 60},{y * 60}", f"{x * 10},{y * 10}"
            entry = "-60,-40 0,-10" if bend and side == "S" else f"{far} {near}"
            body += edge("in" + side, n, entry, lanes, side, "J")
            body += edge("out" + side, n + 10, f"{near} {far}", 1, "J", side)
            site["approaches"][side] = dict(bearing_deg=bearing[side], lanes=1, lane_ids=[n])
            site["exits"][side] = [n + 10]
        if duplicate:
            body += edge("twin", 99, "3,-60 3,-10", 1, "S", "J")
        site["connections"] = [[0, 12], [1, 13], [2, 10], [3, 11], [3, 12]]
        body += "".join(link("in" + a, "out" + b, 0, 0) for a, b in ("NS", "EW", "SN", "WE"))
        body += link("inS", "outE", 0, 0, "r")
        actions = ET.Element("connections")
        return actions, live.stadium_links(self.root(body), site, actions, ways)

    def test_stadium_uses_verified_lanes_and_keeps_missing_turn_restricted(self):
        actions, report = self.stadium()
        self.assertTrue(report["applied"])
        self.assertEqual([(a.tag, a.get("from"), a.get("to")) for a in actions],
                         [("delete", "inS", "outE")])
        self.assertEqual(report["restricted_kept"], 1)

    def test_stadium_holds_ambiguous_or_wrong_lane_counts(self):
        for options in (dict(lanes=2), dict(duplicate=True)):
            actions, report = self.stadium(**options)
            self.assertFalse(report["applied"])
            self.assertEqual(len(actions), 0)

    def logic(self):
        # The opposite way ID differs between OSM snapshots.
        body = edge("s", live.DAECHI_WAY, "0,-50 0,-9", name="삼성로")
        body += edge("n", 77, "0,50 0,9", name="삼성로") + edge("x", 9, "9,0 50,0")
        body += """<tlLogic id="T" type="static" programID="0" offset="0">
          <phase duration="10" state="rrG"/><phase duration="4" state="rry"/>
          <phase duration="42" state="Ggr"/><phase duration="4" state="yyr"/></tlLogic>"""
        body += link("s", "x", 0, 0, "r", 'tl="T" linkIndex="0"')
        return body, link("n", "x", 0, 0, "l", 'tl="T" linkIndex="1"')

    def test_opposed_turns_are_split_without_changing_cycle(self):
        body, last = self.logic()
        root = self.root(body + last)
        logic = root.find("tlLogic")
        self.assertTrue(live.split_opposed(root, logic)["applied"])
        phases = logic.findall("phase")
        self.assertEqual(sum(int(p.get("duration")) for p in phases), 60)
        self.assertEqual(phases[0].get("state"), "rrG")
        self.assertFalse(any(p.get("state")[:2] in ("Gg", "GG") for p in phases))

    def test_opposed_turns_without_common_lane_stay_unchanged(self):
        body, last = self.logic()
        root = self.root(body + last.replace('toLane="0"', 'toLane="1"'))
        before = ET.tostring(root)
        self.assertFalse(live.split_opposed(root, root.find("tlLogic"))["applied"])
        self.assertEqual(ET.tostring(root), before)
        root = self.root((body + last).replace('name="삼성로"', 'name="다른길"', 1))
        self.assertFalse(live.split_opposed(root, root.find("tlLogic"))["applied"])

    def test_survey_and_signal_replacement_are_streamed(self):
        net, out = self.path / "a.net.xml.gz", self.path / "b.net.xml.gz"
        body, last = self.logic()
        # netconvert starts and ends every program on its own line.
        body = body.replace("<tlLogic", "\n<tlLogic").replace("</tlLogic>", "\n</tlLogic>\n")
        far = edge("far", 1, "90000,0 90100,0")
        with gzip.open(net, "wt", encoding="utf-8") as file:
            file.write(f"<net>\n{LOCATION}\n{far}\n{body}\n{last}\n</net>\n")
        root = live.survey(net, (129, 0), 3000)
        self.assertEqual({e.get("id") for e in root.findall("edge")}, {"s", "n", "x"})
        self.assertEqual(root.find("edge/lane/param").get("key"), "origId")
        logic = root.find("tlLogic")
        logic.find("phase").set("duration", "33")
        live.replace_logics(net, out, {"T": logic})
        with gzip.open(out) as file:
            result = ET.parse(file).getroot()
        self.assertEqual(result.find("tlLogic/phase").get("duration"), "33")
        self.assertEqual(len(result.findall("tlLogic")), 1)
        self.assertEqual(len(result.findall("edge")), 4)
        with self.assertRaises(ValueError):
            live.replace_logics(net, out, {"absent": logic})


if __name__ == "__main__":
    unittest.main()
