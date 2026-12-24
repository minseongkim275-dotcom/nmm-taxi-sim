"""Blocked merges: taxi routes, detours with a passenger, ETA and background trips."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

import traci.constants as tc
from traci.exceptions import TraCIException

from . import fleet as F
from . import live_motion as motion
from . import live_traffic as traffic
from .dispatch import RoutePlan, Traffic
from .live_control import CommandError, Controller, Motion, Observation, Trip
from .live_session import SumoSession
from .plans import Router
from .test_critical_motion import NetworkCase
from .trip_safety import Detours, follow_lanes

ONE = [(0, 0)]


class MergeCase(NetworkCase):
    """The quick way from the curb yields into ``main``. The way round has a signal."""

    def town(self, side="living_street", around=700):
        edges = [
            ("curb", "0,0 200,0", "", "tertiary", 1, "a"),
            ("side", "200,0 300,0", "", side, 1, "m"),
            ("north", f"200,0 200,{around}", "", "secondary", 1, "n"),
            ("top", f"200,{around} 400,{around}", "", "secondary", 1, "s"),
            ("feed", "300,-900 300,0", "큰길", "secondary", 1, "m"),
            ("main", "300,0 400,0", "큰길", "secondary", 1, "s"),
            ("dest", "400,0 900,0", "", "secondary", 1, "e"),
            ("ret", "900,0 900,-900 0,-900 0,0", "", "secondary", 1, "r"),
            ("loop", "0,0 0,-950 300,-950 300,-900", "", "secondary", 1, "f"),
        ]
        links = [
            ("curb", "side", ONE, 'state="M" dir="s"'),
            ("curb", "north", ONE, 'state="M" dir="l"'),
            ("side", "main", ONE, 'state="m" dir="r"'),
            ("feed", "main", ONE, 'state="M" dir="s"'),
            ("north", "top", ONE, 'state="M" dir="r"'),
            ("top", "dest", ONE, 'state="O" tl="t" linkIndex="0"'),
            ("main", "dest", ONE, 'state="O" tl="t" linkIndex="1"'),
            ("dest", "ret", ONE, 'state="M"'),
            ("ret", "curb", ONE, 'state="M"'),
            ("ret", "loop", ONE, 'state="M"'),
            ("loop", "feed", ONE, 'state="M"'),
        ]
        signal = (
            '<tlLogic id="t"><phase duration="50" state="Gr"/>'
            '<phase duration="50" state="rG"/></tlLogic>'
        )
        return self.graph(edges, links, signal)

    def prepared(self, side="living_street", around=700, load=None):
        graph, turns = self.town(side, around)
        curbs = dict(
            A=dict(edge="curb", lane="curb_0", start=60.0, end=80.0, slots=2, name="A")
        )
        plan = RoutePlan.from_router(Router(graph, curbs), dict(taxi_range_m=[0, 5000]))
        plan.save(self.folder)
        fleet = dict(
            taxis=[dict(taxi_id="t", edge="ret", radius_m=1.0)],
            requests=[dict(request_id="r", destination=dict(edge="dest", lane=0, pos=300))],
            exits={},
            observed=[],
        )
        (self.folder / "fleet.json").write_text(json.dumps(fleet), encoding="utf-8")
        (self.folder / "curb_edges.json").write_text(json.dumps(curbs), encoding="utf-8")
        loads = motion.Loads(turns)
        for keys, cars in load or ():
            steps = turns.steps(self.path(graph, *keys), 1.25)
            for n in range(cars):
                loads.add(steps, n * 3600 / cars)
        self.result = motion.reroute_taxis(self.folder, graph, turns, loads)
        self.saved = json.loads((self.folder / "fleet.json").read_text(encoding="utf-8"))
        return RoutePlan.load(self.folder, curbs)

    def ride(self, plan):
        return plan.names(plan.from_curb("A", plan.index["dest"]))

    def queue(self, plan, *roads, seconds=600):
        seen = Traffic(plan, {})
        for _ in range(seconds):
            seen.observe({key: (0.2, 12) for key in roads}, {})
        return seen


class PlanTest(MergeCase):
    def test_taxi_does_not_leave_through_an_alley_to_save_seconds(self):
        plan = self.prepared(around=300)
        self.assertEqual(self.ride(plan), ["curb", "north", "top", "dest"])
        # Between roads of one class the same merge remains an ordinary turn.
        with TemporaryDirectory() as temp:
            self.folder = Path(temp)
            plan = self.prepared(side="secondary", around=300)
        self.assertEqual(self.ride(plan), ["curb", "side", "main", "dest"])

    def test_alley_is_kept_if_the_other_way_is_much_longer(self):
        plan = self.prepared(around=2500)
        self.assertEqual(self.ride(plan), ["curb", "side", "main", "dest"])

    def test_merge_into_a_planned_standing_queue_costs_the_full_wait(self):
        plan = self.prepared("secondary", 1200, [(("feed", "main", "dest"), 1500)])
        index = plan.index
        self.assertEqual(plan.links.expected_wait(index["side"], index["main"]), 300)
        self.assertEqual(self.ride(plan), ["curb", "north", "top", "dest"])

    def test_the_joined_road_is_observed_during_the_run(self):
        self.prepared(around=2500)
        self.assertIn("main", self.saved["observed"])
        self.assertGreaterEqual(self.result["observed_merges"], 1)

    def test_avoidance_never_enters_the_expected_arrival(self):
        plan = self.prepared(around=2500)
        links, index = plan.links, plan.index
        k = links.arc(index["side"], index["main"])
        self.assertGreater(float(links.avoid[k]), 0)
        self.assertEqual(float(links.wait[k]), 0)
        # ret has 2700 m, then 70 m to the middle of the berths, all at 10 m/s.
        trip = plan.eta(index["ret"], 0.0, "A", Traffic(plan, {}))
        self.assertAlmostEqual(trip["eta_s"], 277, places=2)
        self.assertEqual(trip["delay_s"], 0)


class ReleaseTest(NetworkCase):
    def pocket(self, length):
        """Two lanes open into six at a signal that is green half of the time."""
        end = 500 + length
        six = [(k, k) for k in range(6)]
        edges = [
            ("in", "0,0 500,0", "", "primary", 2, "a"),
            ("wide", f"500,0 {end},0", "", "primary", 6, "s"),
            ("out", f"{end},0 {end + 900},0", "", "primary", 6, "b"),
            ("back", f"{end + 900},0 {end + 900},900 0,900 0,0", "", "primary", 2, "c"),
        ]
        links = [
            ("in", "wide", [(0, 0), (0, 1), (0, 2), (1, 3), (1, 4), (1, 5)], 'state="M"'),
            ("wide", "out", six, 'state="O" tl="t" linkIndex="0"'),
            ("out", "back", [(0, 0), (1, 1)], 'state="M"'),
            ("back", "in", [(0, 0), (1, 1)], 'state="M"'),
        ]
        signal = '<tlLogic id="t"><phase duration="50" state="G"/><phase duration="50" state="r"/></tlLogic>'
        graph, turns = self.graph(edges, links, signal)
        return turns, graph.index["wide"]

    def test_short_pockets_do_not_multiply_the_feeding_lanes(self):
        turns, wide = self.pocket(42)
        # 2 lanes x 900 per hour, plus 4 pockets x 5 cars in each of 24 cycles.
        self.assertAlmostEqual(turns.release(wide), 1800 + 4 * 5 * 24)
        turns, wide = self.pocket(400)
        self.assertAlmostEqual(turns.release(wide), 6 * 900)

    def test_queue_must_cover_the_road_before_a_merge_counts_as_shut(self):
        turns, wide = self.pocket(42)
        flow = turns.release(wide)
        self.assertFalse(turns.stands(wide, flow - 1, 900))
        self.assertFalse(turns.stands(wide, flow + 40, 900))
        self.assertTrue(turns.stands(wide, flow + 400, 900))

    def test_lane_rule_adds_up_short_pieces(self):
        two_over = [((0, 0),), ((2, 0),)]
        self.assertEqual(follow_lanes(two_over, [100, 60], {0: 0.0}), 2)
        self.assertEqual(follow_lanes(two_over, [100, 80], {0: 0.0}), 3)
        self.assertEqual(follow_lanes([None], [100], {0: 0.0}), 1)


class DetourTest(MergeCase):
    def setUp(self):
        super().setUp()
        self.plan = self.prepared(around=2500)
        self.route = self.plan.from_curb("A", self.plan.index["dest"])

    def test_red_light_is_not_a_jam_but_a_lasting_queue_is(self):
        main = self.plan.index["main"]
        self.assertFalse(self.queue(self.plan, "main", seconds=90).jammed(main))
        seen = self.queue(self.plan, "main")
        self.assertTrue(seen.jammed(main))
        self.assertFalse(seen.jammed(self.plan.index["top"]))  # never observed
        for _ in range(300):
            seen.observe({"main": (9.0, 3)}, {})
        self.assertFalse(seen.jammed(main))

    def test_blocked_merge_is_replaced_by_the_legal_way_round(self):
        detours = Detours(self.plan, self.queue(self.plan, "main"))
        self.assertEqual(detours.blocked_ahead(self.route, 80), 1)
        new, tried = detours.from_here(self.route, 0, 80, 0.0)
        self.assertTrue(tried)
        self.assertEqual(self.plan.names(new), ["curb", "north", "top", "dest"])
        self.assertEqual(detours.blocked_ahead(new, 80), 0)

    def test_free_merge_and_missing_turn_data_change_nothing(self):
        self.assertEqual(Detours(self.plan, Traffic(self.plan, {})).blocked_ahead(self.route), 0)
        self.plan.links = None
        seen = self.queue(self.plan, "main")
        self.assertEqual(Detours(self.plan, seen).blocked_ahead(self.route), 0)

    def test_car_at_the_turn_is_not_pulled_across_it(self):
        detours = Detours(self.plan, self.queue(self.plan, "main"))
        new, _ = detours.from_here(self.route, 0, 190, 10.0)
        self.assertIsNone(new)
        side = self.route[1:]  # the alley has no other exit
        self.assertIsNone(detours.from_here(side, 0, 10, 0.0)[0])

    def test_detour_that_needs_an_impossible_lane_change_is_refused(self):
        detours = Detours(self.plan, self.queue(self.plan, "main"))
        self.assertIsNone(detours.better(self.route, {3: 0.0}, 60))
        self.assertIsNotNone(detours.better(self.route, {0: 0.0}, 60))


class RideTest(MergeCase):
    """The controller around one taxi that already carries its passenger."""

    def setUp(self):
        super().setUp()
        self.plan = self.prepared(around=2500)
        self.events = []
        self.session = mock.Mock()
        request = dict(
            request_id="r", request_s=0, gate="A", walks=dict(A=0),
            destination=dict(edge="dest", lane=0, pos=300),
        )  # fmt: skip
        self.control = Controller(
            dict(dispatch_s=5, interval_s=60, dwell_s=30, max_walk_s=600),
            self.plan, [dict(taxi_id="t", edge="ret", radius_m=1.0)], [request], {},
            self.session, self.events.append,
        )  # fmt: skip
        fleet = self.control.fleet
        fleet.reveal(0)
        fleet.assign(0, "r", "t", "A")
        taxi = fleet.taxis["t"]
        taxi.state, taxi.entered = F.ONBOARD, True
        fleet.requests["r"].status = "onboard"
        fleet.requests["r"].boarded_s = 0
        self.trip = self.control.trips["t"] = Trip((0, 0, "r"), 0)
        self.trip.route = [
            self.plan.index["ret"], *self.plan.from_curb("A", self.plan.index["dest"])
        ]  # fmt: skip
        self.trip.at = 1

    def drive(self, seconds, start=0, speed=0.2, pos=90.0):
        for t in range(start + 1, start + seconds + 1):
            cars = dict(t=Motion("curb", "curb_0", pos, 0.0, 0.0))
            self.control.step(Observation(t, cars, edges=dict(main=(speed, 12))))

    def test_passenger_is_driven_around_the_queue_once(self):
        self.drive(600)
        self.session.detour.assert_called_once_with(
            "t", ["curb", "north", "top", "dest"], dict(edge="dest", lane=0, pos=300)
        )
        rows = [e for e in self.events if e["event"] == "rerouted"]
        self.assertEqual([(e["taxi_id"], e["request_id"]) for e in rows], [("t", "r")])
        result = self.control.metrics()
        self.assertEqual(result["detours"], dict(rides=1, detours=1, without_option=0))
        # It remains the same ride, and a detour is not an incident.
        self.assertEqual(result["request_status"]["onboard"], 1)
        self.assertEqual((result["taxi_teleports"], result["rejected_commands"]), (0, 0))

    def test_moving_traffic_causes_no_commands(self):
        self.drive(600, speed=8.0)
        self.session.detour.assert_not_called()

    def test_refused_command_keeps_the_known_route_and_is_counted(self):
        self.session.detour.side_effect = CommandError("no")
        before = list(self.trip.route)
        self.drive(600)
        self.assertEqual(self.trip.route, before)
        result = self.control.metrics()
        self.assertGreater(result["rejected_commands"], 0)
        self.assertLessEqual(result["rejected_commands"], 600 // 30)
        self.assertEqual(result["detours"]["detours"], 0)


class CommandTest(unittest.TestCase):
    TARGET = dict(edge="d", lane=1, pos=42.0)

    def setUp(self):
        self.sim = mock.MagicMock()
        self.sim.vehicle.getStops.return_value = (1,)
        fcd = SimpleNamespace(end=0)
        self.session = SumoSession(self.sim, tc, TraCIException, ["t"], [], [], fcd)

    def names(self):
        return [c[0] for c in self.sim.vehicle.method_calls]

    def test_detour_keeps_the_same_drop_off(self):
        self.session.detour("t", ["a", "c", "d"], self.TARGET)
        self.assertEqual(self.names(), ["getStops", "replaceStop", "setRoute", "setStop"])
        call = self.sim.vehicle.setStop.call_args
        self.assertEqual(call.args, ("t", "d"))
        self.assertEqual((call.kwargs["pos"], call.kwargs["laneIndex"]), (42.0, 1))

    def test_refused_route_restores_the_drop_off(self):
        self.sim.vehicle.setRoute.side_effect = TraCIException("no")
        with self.assertRaises(CommandError):
            self.session.detour("t", ["a", "c", "d"], self.TARGET)
        self.assertEqual(self.names()[-1], "setStop")


class ReliefTest(MergeCase):
    def test_overloaded_trip_moves_without_changing_counts_or_length(self):
        graph, turns = self.town("secondary")

        def trip(*keys, passes=((1, 40.0),), pos=0.0, lead=30.0):
            path = self.path(graph, *keys)
            return traffic.Trip(
                list(keys), lead, list(passes), pos, turns.steps(path, 1.25, -lead)
            )

        blocked = trip("curb", "side", "main", "dest", "ret")
        free = trip("curb", "north", "top", "dest", "ret", pos=12.0)
        short = trip("curb", "north")
        other = trip("curb", "north", "top", "dest", "ret", passes=((2, 40.0),))
        late = trip("curb", "north", "top", "dest", "ret", passes=((1, 400.0),))

        def run(pool):
            loads = motion.Loads(turns)
            # The main road fills only after the ramp car was assigned.
            loads.add(blocked.steps, 100.0)
            main = turns.steps(self.path(graph, "feed", "main"), 1.25)
            for _ in range(400):
                loads.add(main, 0)
            car = dict(depart=70.0, route=blocked.route)
            stats = [{}]
            traffic.relieve([(car, 0, blocked, 100.0)], {0: [pool, []]}, loads, stats, 11)
            self.assertEqual(sum(v < 0 for v in loads.turn.values()), 0)
            return car, stats[0]

        car, row = run([blocked, short, other, late])
        self.assertEqual((car["route"], row), (blocked.route, dict(over_capacity=1)))
        car, row = run([blocked, short, other, late, free])
        self.assertEqual(car, dict(depart=70.0, route=free.route, pos=12.0))
        self.assertEqual(row, dict(over_capacity=0, relieved=1))


if __name__ == "__main__":
    unittest.main()
