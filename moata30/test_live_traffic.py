"""Observed counts: midnight, gaps, zeros, parallel roads, shared deductions and scales."""

import gzip
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
from xml.etree import ElementTree as ET

from . import live_traffic as live
from . import topis
from .roads import RoadGraph


def row(day, direction="유입", **hours):
    values = {"A": day, "D": "시험", "E": "X-1", "F": direction}
    values["G"] = "가->나" if direction == "유입" else "나->가"
    return {**values, **hours}


HEADER = {"H": "0시", "I": "21시", "J": "22시", "K": "23시"}
SITES = {"X-1": dict(name="시험", directions=dict(inbound="가->나", outbound="나->가"))}


class TopisTest(unittest.TestCase):
    def test_midnight_belongs_to_previous_weekend_evening(self):
        rows = [
            HEADER,
            row("20250704", H="1", I="1"),  # Friday
            row("20250705", H="2", I="10"),  # Saturday. 00h is Friday night
            row("20250706", H="3", I="20"),  # Sunday. 00h is Saturday night
            row("20250707", H="4", I="30"),  # Monday. 00h is Sunday night
        ]
        counts, rejected = topis.read_rows(iter(rows), SITES, "202507")
        self.assertEqual(counts["X-1", "inbound", "00"], [3, 4])
        self.assertEqual(counts["X-1", "inbound", "21"], [10, 20])
        self.assertEqual(rejected, {})

    def test_september_midnight_is_not_training(self):
        self.assertIsNone(topis.evening("20250901", "00"))
        self.assertIsNotNone(topis.evening("20250831", "23"))

    def test_missing_is_skipped_but_zero_is_a_count(self):
        rows = [HEADER, row("20250705", J="0"), row("20250706", J=None), row("20250712", J="8")]
        counts, _ = topis.read_rows(iter(rows), SITES, "202507")
        self.assertEqual(counts["X-1", "inbound", "22"], [0, 8])
        self.assertEqual(counts["X-1", "outbound", "22"], [])

    def test_inconsistent_station_is_rejected(self):
        rows = [HEADER, dict(row("20250705", J="1"), G="다->라")]
        _, rejected = topis.read_rows(iter(rows), SITES, "202507")
        self.assertIn("X-1", rejected)
        rows = [HEADER, dict(row("20250705", J="1"), G="가 -> 나")]
        counts, rejected = topis.read_rows(iter(rows), SITES, "202507")
        self.assertEqual((counts["X-1", "inbound", "22"], rejected), ([1], {}))
        self.assertEqual(topis.read_points([{"A": "※ 각주"}]), ({}, {}))

    def test_heading_requires_located_evidence(self):
        point = (127.0, 37.5)
        places = {"가사거리": [(126.99, 37.5)], "나역": [(127.01, 37.5)]}
        vector, _ = topis.heading("가사거리->나역", point, places)
        self.assertGreater(vector[0], 0.99)
        self.assertIsNone(topis.heading("미상1->미상2", point, places)[0])
        # Two distant places with one name are not evidence.
        places["나역"].append((126.98, 37.5))
        self.assertIsNone(topis.heading("미상->나역", point, places)[0])
        self.assertGreater(topis.heading("남단->북단", point, {})[0][1], 0.99)


def station(lat=0.0, headings=None):
    return dict(
        name="시험로",
        road="시험로",
        lon=129.0,
        lat=lat,
        directions=dict(inbound="서->동", outbound="동->서"),
        headings=headings
        or dict(inbound=dict(vector=[1, 0]), outbound=dict(vector=[-1, 0])),
    )


class NetworkCase(unittest.TestCase):
    def graph(self, edges, links):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        path = self.folder / "net.xml.gz"
        body = ""
        for key, shape, name, kind in edges:
            pts = [tuple(map(float, p.split(","))) for p in shape.split()]
            length = sum(live.math.dist(a, b) for a, b in zip(pts, pts[1:]))
            lanes = "".join(
                f'<lane id="{key}_{i}" index="{i}" speed="10" length="{length}" shape="{shape}"/>'
                for i in range(2)
            )
            body += f'<edge id="{key}" name="{name}" type="highway.{kind}">{lanes}</edge>'
        for a, b in links:
            body += f'<connection from="{a}" to="{b}" fromLane="0" toLane="0"/>'
        with gzip.open(path, "wt") as file:
            file.write(
                '<net><location projParameter="+proj=utm +zone=52 +datum=WGS84 +units=m"'
                f' netOffset="-500000,0"/>{body}</net>'
            )
        self.settings = dict(
            center=dict(lon=129, lat=0),
            radius_m=30000,
            end_s=1800,
            background_vph=dict(normal=0),
            background_local_fraction=0,
            background_local_radius_m=3000,
        )
        self.path = path
        return RoadGraph(path, self.settings)

    def corridor(self):
        """East then west on a divided road with a detector-bearing middle section."""
        edges = []
        for i, x in enumerate((-900, -300, 300)):
            edges.append((f"e{i}", f"{x},-5 {x + 600},-5", "시험로", "primary"))
            edges.append((f"w{i}", f"{-x},5 {-x - 600},5", "시험로", "primary"))
        edges += [
            ("turn_e", "900,-5 950,0 900,5", "", "primary"),
            ("turn_w", "-900,5 -950,0 -900,-5", "", "primary"),
        ]
        links = [("e0", "e1"), ("e1", "e2"), ("e2", "turn_e"), ("turn_e", "w0")]
        links += [("w0", "w1"), ("w1", "w2"), ("w2", "turn_w"), ("turn_w", "e0")]
        return edges, links


class MatchTest(NetworkCase):
    def test_pair_uses_opposite_carriageways(self):
        graph = self.graph(*self.corridor())
        found, reason = live.match_station(graph, live.names(graph), station())
        self.assertIsNone(reason)
        self.assertEqual({k: graph.roads[m["node"]].key for k, m in found.items()},
                         dict(inbound="e1", outbound="w1"))

    def test_parallel_deck_distance_and_missing_direction_are_unmatched(self):
        edges, links = self.corridor()
        edges.append(("deck", "-300,-9 300,-9", "시험로", "primary"))
        graph = self.graph(edges, links + [("e0", "deck"), ("deck", "e2")])
        index = live.names(graph)
        found, reason = live.match_station(graph, index, station())
        self.assertEqual(found, {})
        self.assertIn("평행", reason)
        self.assertIn("125m", live.match_station(graph, index, station(lat=0.0015))[1])
        unknown = dict(inbound=dict(vector=None), outbound=dict(vector=None))
        self.assertIn("방향", live.match_station(graph, index, station(headings=unknown))[1])


class FlowTest(NetworkCase):
    def screen(self, graph, key, rate, code):
        node = graph.index[key]
        return dict(code=code, direction="inbound", node=node, offset=300.0,
                    rates={h: rate for h in topis.HOURS})

    def test_one_car_is_deducted_at_every_screen(self):
        # A single eastbound line. Every downstream passage can be shared.
        edges, links = self.corridor()
        graph = self.graph(edges, links)
        screens = [self.screen(graph, "e1", 720, "A"), self.screen(graph, "e2", 720, "B")]
        cars, stats = live.assign(graph, screens, 1800, 11)
        crossings = [sum(graph.roads[s["node"]].key in c["route"] for c in cars) for s in screens]
        self.assertLess(len(cars), 2 * 360 * 0.75)  # Independent flows would need 720 cars.
        for count in crossings:
            self.assertLessEqual(count, 361)
            self.assertGreater(count, 250)
        # Trips reaching B only after the last window are not charged there.
        late = [n - s["planned"]["21"] for n, s in zip(crossings, stats)]
        self.assertEqual(late[0], 0)
        self.assertTrue(0 <= late[1] < 40)
        for car in cars:
            self.assertGreaterEqual(car["depart"], 0)
            self.assertNotIn(car["route"][0], ("e1",) if "e1" in car["route"] else ())

    def test_turns_are_less_likely_than_straight_roads(self):
        edges, links = self.corridor()
        edges.append(("side", "300,-5 300,300", "다른길", "primary"))
        graph = self.graph(edges, links + [("e1", "side"), ("side", "w0")])
        walks = live.Walks(graph, [])
        weights = {graph.roads[j].key: w for j, w in walks.options(graph.index["e1"], False)}
        self.assertAlmostEqual(weights["side"], 2 * live.TURN_WEIGHT)
        self.assertAlmostEqual(weights["e2"], 8)

    def test_quota_distinguishes_zero_and_missing(self):
        zero = live.quota({h: 0 for h in topis.HOURS}, 1800, random.Random(1))
        gap = live.quota({h: None for h in topis.HOURS}, 1800, random.Random(1))
        self.assertEqual(zero, [0] * 12)
        self.assertEqual(gap, [None] * 12)
        self.assertEqual(sum(live.quota({"21": 100, "22": 200, "23": 300, "00": 400}, 10800,
                                        random.Random(2))), 50 + 200 + 300 + 200)

    def test_scale_and_detector_summary_keep_original_observation(self):
        graph = self.graph(*self.corridor())
        hours = {h: dict(days=2, mean=720) for h in topis.HOURS}
        blank = {h: dict(days=0, mean=None) for h in topis.HOURS}
        profile = dict(
            source_sha256={},
            stations={"X-1": dict(station(), hours=dict(inbound=hours, outbound=blank))},
            excluded={},
        )
        self.settings["live_traffic"] = dict(core_radius_m=0, outer_scale=0.5)
        with mock.patch.object(live, "load_profile", return_value=profile):
            cars, info = live.prepare_traffic(
                graph, self.settings, 11, "normal", self.folder, self.path
            )
        json.dumps(info, allow_nan=False)
        self.assertEqual((info["matched_sites"], info["matched_directions"]), (1, 2))
        self.assertAlmostEqual(sum("e1" in c["route"] for c in cars), 180, delta=20)
        loops = ET.parse(self.folder / "traffic.add.xml").findall("inductionLoop")
        self.assertEqual(len(loops), 4)
        self.assertFalse(live.traffic_summary(self.folder)["available"])

        root = ET.Element("detector")
        for loop in loops:
            for begin, end in ((0, 300), (300, 600), (600, 700)):
                ET.SubElement(root, "interval", id=loop.get("id"), begin=str(begin),
                              end=str(end), nVehContrib="15", speed="10")
        ET.ElementTree(root).write(self.folder / "traffic.xml")
        result = live.traffic_summary(self.folder)
        json.dumps(result, allow_nan=False)
        # The trailing 100 s is incomplete. The unobserved direction has no target.
        self.assertEqual(
            (result["observed"], result["target"], result["simulated"]), (120.0, 60.0, 60)
        )
        rows = {r["direction"]: r["hours"]["21"] for r in result["sites"]}
        self.assertEqual(rows["inbound"]["speed_kmh"], 36.0)
        self.assertIsNone(rows["outbound"]["observed"])
        self.assertEqual(rows["outbound"]["simulated"], 60)

    def test_synthetic_trip_stops_before_observed_section(self):
        self.assertEqual(live.outside_screens(["a", "b", "x", "c"], {"x"}), ["a", "b"])
        self.assertIsNone(live.outside_screens(["a", "x", "c"], {"x"}))


if __name__ == "__main__":
    unittest.main()
