"""Small directed fixtures for the new 5 km traffic demand."""

from collections import Counter
from random import Random
from unittest.mock import patch, Mock
import unittest
from xml.etree import ElementTree as ET

from .circulation import (
    CounterBudget,
    PickupPool,
    accessible,
    boundary_role,
    edge_set,
    route_between,
    settings,
)


def car(name, ids):
    el = ET.Element("vehicle", id=name, depart="100", type="car", departSpeed="max")
    ET.SubElement(el, "route", edges=ids)
    return el


class CirculationTest(unittest.TestCase):
    def test_preserve_both_counted_directions_and_departures(self):
        base = [car("c0", "m x n"), car("c1", "n"), car("c2", "back")]
        budget = CounterBudget(base, {"m", "n", "back"}, Random(1))
        self.assertTrue(budget.replace(("from", "m", "x", "n", "to"), "0"))
        self.assertFalse(budget.replace(("m", "x", "n"), "max"))
        self.assertFalse(budget.replace(("n", "m"), "max"))
        self.assertFalse(budget.replace(("x", "x"), "0"))
        self.assertEqual(base[0].find("route").get("edges"), "from m x n to")
        self.assertEqual(base[0].get("departSpeed"), "0")
        self.assertEqual(base[0].get("depart"), "100")
        actual = Counter(x for v in base for x in v[0].get("edges").split() if x in budget.markers)
        self.assertEqual(actual, Counter(m=1, n=2, back=1))

    def test_distant_trips_leave_early_enough_to_keep_their_time_at_the_counter(self):
        from unittest.mock import Mock

        from .circulation import advance, lead_time

        def road(length, node):
            return Mock(
                **{
                    "getLength.return_value": length,
                    "getSpeed.return_value": 10,
                    "getToNode.return_value.getType.return_value": node,
                }
            )

        roads = Mock()
        roads.getEdge = {"far": road(500, "traffic_light"), "near": road(100, "priority"), "m": road(50, "priority")}.__getitem__
        cars = [car("c0", "near m"), car("c1", "near m"), car("c2", "near")]
        planned = {c: lead_time(c, roads, {"m"}) for c in cars}
        self.assertEqual(list(planned.values()), [10, 10, None])
        cars[0].find("route").set("edges", "far near m")
        self.assertEqual(advance(planned, roads, {"m"}), 1)
        self.assertEqual([float(c.get("depart")) for c in cars], [38, 100, 100])

    def test_directed_cost_and_unreachable_path(self):
        arcs = {"a": [("x", 10), ("b", 1)], "b": [("x", 2), ("a", 4)], "x": [("y", 3)], "y": []}
        reverse = {k: [] for k in arcs}
        for u, pairs in arcs.items():
            for v, t in pairs:
                reverse[v].append((u, t))
        self.assertEqual(route_between(arcs, reverse, "a", "y"), ("a", "b", "x", "y"))
        self.assertIsNone(route_between(arcs, reverse, "y", "a"))
        self.assertIsNone(route_between(arcs, reverse, "x", "x"))

    def test_public_road_access(self):
        for tags in (
            {"access": "private"},
            {"motor_vehicle": "no"},
            {"vehicle": "permit"},
            {"motorcar": "customers"},
            {"service": "parking_aisle"},
            {"highway": "construction"},
        ):
            self.assertFalse(accessible(tags))
        self.assertTrue(accessible({"highway": "residential"}))
        self.assertTrue(accessible({"highway": "secondary", "motor_vehicle": "yes"}))

    def test_boundary_requires_correct_direction(self):
        bounds = (0, 0, 5000, 5000)
        self.assertEqual(boundary_role((10, 900), (220, 900), bounds), (True, False))
        self.assertEqual(boundary_role((4800, 1800), (4990, 1800), bounds), (False, True))
        self.assertEqual(boundary_role((10, 150), (10, 300), bounds), (False, False))
        self.assertEqual(boundary_role((1200, 1000), (2000, 1500), bounds), (False, False))

    def test_weighted_sampling_is_deterministic_and_uses_activity(self):
        choices = PickupPool([("a", 1), ("b", 8), ("c", 0)])

        def batch():
            rng = Random(8)
            return Counter(choices.sample(rng) for _ in range(500))

        self.assertEqual(batch(), batch())
        self.assertGreater(batch()["b"], batch()["a"] * 4)
        self.assertNotIn("c", batch())
        with self.assertRaises(ValueError):
            PickupPool([])

    def test_only_count_sampled_edges_once_and_separate_sources(self):
        lanes = [dict(edge="a"), dict(edge=":j"), dict(edge="a"), dict(edge="b")]
        samples = [
            dict(id="d1", kind="car", track=[[451, 2], [453, 3]]),
            dict(id="c1", kind="car", track=[[450, 0], [451, 1], [452, 2]]),
            dict(id="t1", kind="taxi", track=[[455, 3]]),
        ]
        self.assertEqual(edge_set(samples, lanes), ({"a"}, {"a", "b"}, {"b"}))

    def test_default_rates_and_validation(self):
        self.assertEqual(set(settings()), {"through", "inbound", "outbound", "local"})
        for invalid in (-1, 2.5, True, "3"):
            with self.assertRaises(ValueError):
                settings(dict(settings(), through=invalid))

    def test_group_members_keep_the_same_route_and_alighting_point(self):
        from .service import taxi_trip

        stop = {
            "routes": [
                dict(route="N", exit="a", drive_s=10),
                dict(route="N_1", exit="b", drive_s=25),
            ]
        }
        group = {"id": 71, "side": "N"}
        choice = taxi_trip(group, stop, 7)
        self.assertIn(choice, stop["routes"])
        self.assertEqual(choice, taxi_trip(group, stop, 7))
        self.assertEqual(
            {taxi_trip(dict(id=i, side="N"), stop, 7)["exit"] for i in range(16)}, {"a", "b"}
        )

    def test_neighborhood_demand_generates_ordered_trips_and_never_routes_wrong_way(self):
        from .circulation import disperse

        roads = {}
        for i, key in enumerate(("a", "b", "c")):
            edge = Mock()
            edge.getLength.return_value = 200
            edge.getShape.return_value = [(i * 200, 0), ((i + 1) * 200, 0)]
            roads[key] = edge
        forward = {"a": [("b", 1)], "b": [("c", 1)], "c": []}
        reverse = {"a": [], "b": [("a", 1)], "c": [("b", 1)]}

        def with_dest(src, dst):
            endpoints = {"start": PickupPool([(src, 1)]), "end": PickupPool([(dst, 1)])}
            cars = [car("c1", "m")]
            with (
                patch(
                    "jamsil.circulation.settings",
                    return_value={"through": 0, "inbound": 0, "outbound": 0, "local": 24},
                ),
                patch("jamsil.activity.load", return_value=None),
                patch(
                    "jamsil.circulation.build_graph",
                    return_value=(roads, [(forward, reverse)], endpoints),
                ),
            ):
                report = disperse(None, cars, [{"edge": "m"}], 7, set())
            return cars, report

        cars, result = with_dest("a", "c")
        times = [float(c.get("depart")) for c in cars]
        self.assertEqual(times, sorted(times))
        self.assertEqual(result["generated"], dict(base=1, extra=5))
        self.assertEqual([c[0].get("edges") for c in cars if c.get("id") != "c1"], ["a b c"] * 5)
        self.assertEqual(
            [ET.tostring(c) for c in cars], [ET.tostring(c) for c in with_dest("a", "c")[0]]
        )
        self.assertEqual(with_dest("c", "a")[1]["types"]["local"]["unrouted"], 5)
