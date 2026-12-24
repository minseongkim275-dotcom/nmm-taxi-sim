"""C1 fixes: U-turn loops, impossible weaves, overloaded turns, origins and taxi routes."""

import gzip
import json
import math
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest

from . import live
from . import live_motion as motion
from . import live_traffic as traffic
from .dispatch import RoutePlan
from .plans import Router
from .roads import RoadGraph
from .topis import HOURS


class NetworkCase(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def graph(self, edges, links, signals=""):
        """edges: (id, shape, name, kind, lanes, to). links: (from, to, lane pairs, extra)."""
        body = ""
        for key, shape, name, kind, lanes, to in edges:
            pts = [tuple(map(float, p.split(","))) for p in shape.split()]
            length = sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
            rows = "".join(
                f'<lane id="{key}_{i}" index="{i}" speed="10" length="{length}" shape="{shape}"/>'
                for i in range(lanes)
            )
            body += f'<edge id="{key}" name="{name}" type="highway.{kind}" to="{to}">{rows}</edge>'
        body += signals
        for to in sorted({e[-1] for e in edges}):
            body += f'<junction id="{to}" type="priority" x="0" y="0"/>'
        for a, b, pairs, extra in links:
            for f, t in pairs:
                body += (
                    f'<connection from="{a}" to="{b}" fromLane="{f}" toLane="{t}" {extra}/>'
                )
        path = self.folder / "net.xml.gz"
        with gzip.open(path, "wt", encoding="utf-8") as file:
            file.write(
                '<net><location projParameter="+proj=utm +zone=52 +datum=WGS84 +units=m"'
                f' netOffset="-500000,0"/>{body}</net>'
            )
        graph = RoadGraph(path, dict(center=dict(lon=129, lat=0), radius_m=30000))
        return graph, motion.Turns(path, graph)

    def path(self, graph, *keys):
        return [graph.index[k] for k in keys]


class LoopTest(NetworkCase):
    def avenue(self):
        """A 40 m wide avenue whose signal allows a U-turn, plus a cross street."""
        one = [(0, 0)]
        edges = [
            ("n0", "0,-2000 0,-1000", "큰길", "primary", 1, "a"),
            ("n1", "0,-1000 0,0", "큰길", "primary", 1, "j"),
            ("n2", "0,20 0,1500", "큰길", "primary", 1, "b"),
            ("s0", "-40,1500 -40,20", "큰길", "primary", 1, "j"),
            ("s1", "-40,0 -40,-1000", "큰길", "primary", 1, "a"),
            ("s2", "-40,-1000 -40,-2000", "큰길", "primary", 1, "c"),
            ("side", "10,10 1500,10", "옆길", "tertiary", 1, "d"),
            ("back", "1500,10 1500,-2000 0,-2000", "", "tertiary", 1, "c"),
            ("top", "0,1500 -40,1500", "", "tertiary", 1, "b"),
            ("low", "-40,-2000 0,-2000", "", "tertiary", 1, "c"),
        ]
        links = [("n0", "n1"), ("n1", "n2"), ("n1", "s1"), ("n1", "side"), ("side", "back")]
        links += [("back", "n0"), ("n2", "top"), ("top", "s0"), ("s0", "s1"), ("s1", "s2")]
        links += [("s2", "low"), ("low", "n0")]
        return self.graph(edges, [(a, b, one, 'state="M"') for a, b in links])

    def test_trips_never_return_along_the_road_they_came_from(self):
        graph, turns = self.avenue()
        node = graph.index["n1"]
        walks = traffic.Walks(graph, [dict(node=node, offset=500.0)], turns)
        self.assertTrue(walks.doubles_back(graph.index["s1"], {node}))
        self.assertFalse(walks.doubles_back(graph.index["n2"], {node}))
        self.assertFalse(walks.doubles_back(graph.index["side"], {node}))
        rng = random.Random(3)
        trips = [walks.trip(0, node, False, rng) for _ in range(200)]
        trips = [t for t in trips if t]
        self.assertGreater(len(trips), 50)
        for trip in trips:
            self.assertIn("n1", trip.route)
            self.assertTrue({"s0", "s1", "s2"}.isdisjoint(trip.route))

    def test_synthetic_loop_keeps_its_departure_but_gets_another_way(self):
        graph, turns = self.avenue()
        walks = traffic.Walks(graph, [], turns)
        good = ["n0", "n1", "n2"]
        self.assertEqual(walks.repair(good, random.Random(1)), good)
        fixed = walks.repair(["n0", "n1", "s1", "s2"], random.Random(1))
        self.assertEqual(fixed[:2], ["n0", "n1"])
        self.assertGreater(len(fixed), 2)
        self.assertNotIn("s1", fixed)


class LaneTest(NetworkCase):
    def wide(self, length):
        """Traffic enters lanes 3-4 of a short road whose right turn leaves from lane 0."""
        end = 500 + length
        edges = [
            ("in", "0,0 500,0", "길", "primary", 2, "a"),
            ("mid", f"500,0 {end},0", "길", "primary", 5, "j"),
            ("on", f"{end},0 {end + 500},0", "길", "primary", 2, "b"),
            ("right", f"{end},0 {end},-500", "", "primary", 1, "c"),
            ("home1", f"{end + 500},0 {end + 500},900 0,900 0,0", "", "primary", 1, "d"),
            ("home2", f"{end},-500 0,-500 0,0", "", "primary", 1, "d"),
        ]
        links = [
            ("in", "mid", [(0, 3), (1, 4)], 'state="M"'),
            ("mid", "on", [(3, 0), (4, 1)], 'state="M"'),
            ("mid", "right", [(0, 0)], 'state="M" dir="r"'),
            ("on", "home1", [(0, 0)], 'state="M"'),
            ("right", "home2", [(0, 0)], 'state="M"'),
            ("home1", "in", [(0, 0)], 'state="M"'),
            ("home2", "in", [(0, 1)], 'state="M"'),
        ]
        return self.graph(edges, links)

    def test_three_lane_changes_need_enough_road(self):
        for length, reached in ((65, 2), (200, 3)):
            graph, turns = self.wide(length)
            self.assertEqual(turns.reach(self.path(graph, "in", "mid", "right")), reached)
            self.assertEqual(turns.reach(self.path(graph, "in", "mid", "on")), 3)
        # The turn itself is legal for a car that starts on the short road.
        graph, turns = self.wide(65)
        self.assertEqual(turns.reach(self.path(graph, "mid", "right")), 2)


class CapacityTest(NetworkCase):
    def test_capacity_follows_lanes_green_time_and_right_of_way(self):
        edges = [
            ("a", "0,0 500,0", "", "primary", 3, "j"),
            ("b", "500,0 900,0", "", "primary", 2, "k"),
            ("c", "500,0 500,500", "", "primary", 1, "k"),
            ("d", "900,0 900,500 500,500 0,500 0,0", "", "primary", 1, "k"),
        ]
        links = [
            ("a", "b", [(0, 0), (1, 1)], 'state="O" tl="t" linkIndex="0"'),
            ("a", "c", [(2, 0)], 'state="o" dir="l" tl="t" linkIndex="1"'),
            ("b", "d", [(0, 0)], 'state="M"'),
            ("c", "d", [(0, 0)], 'state="m"'),
            ("d", "a", [(0, 0)], 'state="M"'),
        ]
        signal = (
            '<tlLogic id="t"><phase duration="40" state="Gg"/><phase duration="10" state="rG"/>'
            '<phase duration="50" state="rr"/></tlLogic>'
        )
        graph, turns = self.graph(edges, links, signal)
        turn = lambda a, b: turns.get(graph.index[a], graph.index[b])
        self.assertAlmostEqual(turn("a", "b").capacity, 2 * 1800 * 0.4, places=2)
        self.assertAlmostEqual(turn("a", "c").capacity, 1800 * (0.4 * 0.3 + 0.1), places=2)
        self.assertEqual(turn("b", "d").capacity, 1800)
        self.assertLess(turn("c", "d").capacity, 600)
        self.assertTrue(turn("c", "d").minor)
        self.assertFalse(turn("a", "c").minor)
        self.assertIsNone(turns.get(graph.index["a"], graph.index["d"]))

    def fork(self):
        """A screenline followed by a weak branch and an equally wide free branch."""
        edges = [
            ("o", "-1500,0 0,0", "", "primary", 1, "x"),
            ("m", "0,0 400,0", "", "primary", 1, "j"),
            ("weak", "400,0 1000,300", "", "primary", 1, "k"),
            ("free", "400,0 1000,-300", "", "primary", 1, "k"),
            ("end", "1000,0 4000,0", "", "primary", 2, "e"),
            ("ret", "4000,0 4000,3000 -1500,3000 -1500,0", "", "primary", 1, "e"),
        ]
        links = [
            ("o", "m", [(0, 0)], 'state="M"'),
            ("m", "weak", [(0, 0)], 'state="O" tl="t" linkIndex="0"'),
            ("m", "free", [(0, 0)], 'state="M"'),
            ("weak", "end", [(0, 0)], 'state="M"'),
            ("free", "end", [(0, 1)], 'state="M"'),
            ("end", "ret", [(0, 0), (1, 0)], 'state="M"'),
            ("ret", "o", [(0, 0)], 'state="M"'),
        ]
        signal = (
            '<tlLogic id="t"><phase duration="10" state="G"/><phase duration="90" state="r"/></tlLogic>'
        )
        return self.graph(edges, links, signal)

    def test_overload_moves_to_the_free_branch_without_losing_counts(self):
        graph, turns = self.fork()
        screens = [
            dict(code="A", direction="inbound", node=graph.index["m"], offset=200.0,
                 rates={h: 900 for h in HOURS})
        ]  # fmt: skip
        blind, before = traffic.assign(graph, screens, 3600, 11)
        aware, after = traffic.assign(graph, screens, 3600, 11, turns, motion.Loads(turns))
        weak = lambda cars: sum("weak" in c["route"] for c in cars)
        self.assertGreater(weak(blind), 300)  # 180 per hour can pass the signal.
        self.assertLess(weak(aware), 190)
        for cars, stats in ((blind, before), (aware, after)):
            row = stats[0]
            total = sum(row["planned"].values())
            self.assertEqual(total, len(cars))
            self.assertAlmostEqual(
                total + row["warmup_omitted"] + row["unfilled"], 900, delta=1
            )
        self.assertEqual(after[0]["unfilled"], 0)

    def test_merge_has_less_room_when_the_main_road_is_busy(self):
        edges = [
            ("main", "0,0 500,0", "", "trunk", 1, "j"),
            ("ramp", "0,-100 500,0", "", "trunk_link", 1, "j"),
            ("out", "500,0 1000,0", "", "trunk", 1, "k"),
            ("r1", "1000,0 1000,900 0,900 0,0", "", "trunk", 1, "k"),
            ("r2", "1000,0 1000,-900 0,-900 0,-100", "", "trunk", 1, "k"),
        ]
        links = [
            ("main", "out", [(0, 0)], 'state="M"'),
            ("ramp", "out", [(0, 0)], 'state="m"'),
            ("out", "r1", [(0, 0)], 'state="M"'),
            ("out", "r2", [(0, 0)], 'state="M"'),
            ("r1", "main", [(0, 0)], 'state="M"'),
            ("r2", "ramp", [(0, 0)], 'state="M"'),
        ]
        graph, turns = self.graph(edges, links)
        loads = motion.Loads(turns)
        ramp = turns.steps(self.path(graph, "ramp", "out"), 1.25)
        for _ in range(20):
            loads.add(ramp, 0)
        self.assertEqual(loads.excess(ramp, 0), 0)
        main = turns.steps(self.path(graph, "main", "out"), 1.25)
        for _ in range(300):
            loads.add(main, 0)
        self.assertGreater(loads.excess(ramp, 0), 0)
        self.assertEqual(loads.excess(ramp, 7200), 0)


class OriginTest(NetworkCase):
    def test_long_first_road_is_entered_where_the_drawn_trip_begins(self):
        edges = [
            ("long", "-5000,0 0,0", "", "trunk", 2, "a"),
            ("m", "0,0 400,0", "", "trunk", 2, "b"),
            ("end", "400,0 5000,0", "", "trunk", 2, "c"),
            ("ret", "5000,0 5000,900 -5000,900 -5000,0", "", "trunk", 2, "d"),
        ]
        pairs = [(0, 0), (1, 1)]
        links = [(a, b, pairs, 'state="M"') for a, b in
                 (("long", "m"), ("m", "end"), ("end", "ret"), ("ret", "long"))]  # fmt: skip
        graph, turns = self.graph(edges, links)
        walks = traffic.Walks(graph, [dict(node=graph.index["m"], offset=100.0)], turns)
        rng = random.Random(5)
        trips = [walks.trip(0, graph.index["m"], False, rng) for _ in range(100)]
        spots = [t.pos for t in trips]
        # Trips start 1000-2500 m before the counted road.
        self.assertGreaterEqual(min(spots), 2499)
        self.assertLessEqual(max(spots), 4001)
        self.assertGreater(max(spots) - min(spots), 1000)
        for t in trips:
            driven = (5000 - t.pos + 100) / 10 * traffic.SLOWDOWN
            self.assertAlmostEqual(t.lead, driven, delta=0.1)

    def test_route_file_keeps_plain_departures_unchanged(self):
        path = self.folder / "routes.rou.xml"
        rows = [
            dict(id="a", depart=1, route=["x", "y"]),
            dict(id="b", depart=2, route=["x", "y"], pos=1234.5),
        ]
        self.assertEqual(live.write_routes(path, rows, ["taxi_0000"]), 2)
        first, second = path.read_text(encoding="utf-8").splitlines()[1:3]
        self.assertNotIn("departPos", first)
        self.assertIn('departPos="1234.5"', second)
        self.assertIn('departLane="best" departSpeed="max"', second)
        with self.assertRaises(ValueError):
            live.write_routes(path, [dict(rows[1], pos=float("nan"))], [])


class TaxiRouteTest(NetworkCase):
    def median(self):
        """A 2.4 m gap in the median is quicker than the signalled turn further on."""
        edges = [
            ("start", "-600,0 0,0", "대로", "secondary", 2, "g"),
            ("gap", "0,0 0,2.4", "", "residential", 1, "h"),
            ("west", "0,10 -600,10", "대로", "secondary", 2, "w"),
            ("east", "0,0 200,0", "대로", "secondary", 2, "s"),
            ("turn", "200,0 200,10", "", "secondary", 1, "s"),
            ("westin", "200,10 0,10", "대로", "secondary", 2, "h"),
            ("around", "-600,10 -600,0", "", "secondary", 1, "w"),
        ]
        two = [(0, 0), (1, 1)]
        links = [
            ("start", "gap", [(1, 0)], 'state="M" dir="l"'),
            ("gap", "west", [(0, 1)], 'state="m" dir="l"'),
            ("start", "east", two, 'state="M" dir="s"'),
            ("east", "turn", [(1, 0)], 'state="M" dir="l"'),
            ("turn", "westin", [(0, 1)], 'state="M" dir="l"'),
            ("westin", "west", two, 'state="M" dir="s"'),
            ("west", "around", [(1, 0)], 'state="M" dir="l"'),
            ("around", "start", [(0, 0)], 'state="M" dir="l"'),
        ]
        return self.graph(edges, links)

    def test_background_does_not_stop_in_a_gap_shorter_than_a_car(self):
        graph, turns = self.median()
        self.assertEqual(turns.reach(self.path(graph, "start", "gap", "west")), 2)
        self.assertEqual(
            turns.reach(self.path(graph, "start", "east", "turn", "westin", "west")), 5
        )

    def test_taxi_trees_avoid_the_gap_and_saved_files_stay_consistent(self):
        graph, turns = self.median()
        curbs = dict(A=dict(edge="west", start=300.0, end=320.0, slots=2, name="A"))
        settings = dict(taxi_range_m=[0, 5000])
        plan = RoutePlan.from_router(Router(graph, curbs), settings)
        start, node = graph.index["start"], graph.index["west"]
        self.assertIn("gap", plan.names(plan.to_curb(start, "A")))
        free = float(plan.cost["A"][start])
        plan.save(self.folder)
        fleet = dict(
            taxis=[dict(taxi_id="t", edge="start", radius_m=1.0)],
            requests=[dict(request_id="r", destination=dict(edge="east", lane=0, pos=20))],
            exits={"A": ["around"]},
            observed=["west", "gap"],
        )
        (self.folder / "fleet.json").write_text(json.dumps(fleet), encoding="utf-8")
        (self.folder / "curb_edges.json").write_text(json.dumps(curbs), encoding="utf-8")
        result = motion.reroute_taxis(self.folder, graph, turns, motion.Loads(turns))
        self.assertGreater(result["slow_turns"], 0)
        new = RoutePlan.load(self.folder, curbs)
        self.assertEqual(
            new.names(new.to_curb(start, "A")), ["start", "east", "turn", "westin", "west"]
        )
        self.assertGreater(float(new.cost["A"][start]), free)
        self.assertEqual(new.names(new.from_curb("A", graph.index["east"])),
                         ["west", "around", "start", "east"])  # fmt: skip
        saved = json.loads((self.folder / "fleet.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["taxis"], saved["requests"]), (fleet["taxis"], fleet["requests"]))
        self.assertNotIn("gap", saved["observed"])
        self.assertIn("westin", saved["observed"])
        self.assertEqual(new.node["A"], node)

    def test_waiting_time_grows_with_the_crossing_flow(self):
        self.assertEqual(motion.gap_wait(0, 6), 0)
        self.assertLess(motion.gap_wait(300, 6), motion.gap_wait(1500, 6))
        self.assertEqual(motion.gap_wait(20000, 6), motion.WAIT_CAP_S)

    def test_without_taxi_files_nothing_is_written(self):
        graph, turns = self.median()
        before = sorted(p.name for p in self.folder.iterdir())
        self.assertIsNone(motion.reroute_taxis(self.folder, graph, turns, motion.Loads(turns)))
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), before)


if __name__ == "__main__":
    unittest.main()
