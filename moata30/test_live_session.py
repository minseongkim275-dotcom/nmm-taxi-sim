"""Command and subscription wiring against a mocked TraCI surface, without SUMO."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

import traci.constants as tc
from traci.exceptions import TraCIException

from . import live, test_roads
from .demand import load_settings
from .dispatch import RoutePlan
from .live_control import CommandError
from .live_session import FcdWriter, SumoSession, sumo_command
from .plans import Router

TARGET = dict(edge="d", lane=1, pos=42.0)


def vehicle(edge, distance=0.0, stop=0):
    return {
        tc.VAR_ROAD_ID: edge,
        tc.VAR_LANE_ID: edge and edge + "_0",
        tc.VAR_LANEPOSITION: 5.0,
        tc.VAR_SPEED: 3.0,
        tc.VAR_POSITION: (10.0, 20.0),
        tc.VAR_ANGLE: 90.0,
        tc.VAR_STOPSTATE: stop,
        tc.VAR_DISTANCE: distance,
    }


class SessionTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fcd = FcdWriter(Path(temp.name) / "fcd.xml.gz", 5, 6)
        self.addCleanup(self.fcd.close)
        self.sim = mock.MagicMock()
        self.sim.edge.getAllSubscriptionResults.return_value = {
            "a": {tc.LAST_STEP_MEAN_SPEED: 4.0, tc.LAST_STEP_VEHICLE_NUMBER: 2}
        }
        self.sim.lanearea.getAllSubscriptionResults.return_value = {
            "A": {
                tc.LAST_STEP_VEHICLE_ID_LIST: ("t",),
                tc.LAST_STEP_VEHICLE_HALTING_NUMBER: 1,
                tc.JAM_LENGTH_METERS: 7.5,
            }
        }
        self.session = SumoSession(self.sim, tc, TraCIException, ["t"], ["a"], ["A"], self.fcd)

    def advance(self, t, departed=(), cars=None, returned=()):
        self.sim.simulation.getSubscriptionResults.return_value = {
            tc.VAR_TIME: float(t),
            tc.VAR_DEPARTED_VEHICLES_IDS: departed,
            tc.VAR_ARRIVED_VEHICLES_IDS: (),
            tc.VAR_TELEPORT_STARTING_VEHICLES_IDS: (),
            tc.VAR_TELEPORT_ENDING_VEHICLES_IDS: returned,
            tc.VAR_COLLIDING_VEHICLES_NUMBER: 0,
            tc.VAR_EMERGENCYSTOPPING_VEHICLES_IDS: (),
        }
        self.sim.vehicle.getAllSubscriptionResults.return_value = cars or {}
        return self.session.step()

    def subscribed(self):
        return [c.args[0] for c in self.sim.vehicle.subscribe.call_args_list]

    def test_other_cars_are_only_subscribed_inside_the_recording(self):
        self.advance(4, ("t", "early"))
        self.assertEqual(self.subscribed(), ["t"])
        self.sim.vehicle.getIDList.return_value = ("t", "early")
        cars = {"t": vehicle("a", 12.0, 3), "early": vehicle("b")}
        obs = self.advance(5, (), cars)
        self.assertEqual(self.subscribed(), ["t", "early"])
        self.assertEqual(self.sim.vehicle.subscribe.call_args.kwargs, dict(end=7.0))
        self.assertTrue(obs.taxis["t"].parked)
        self.assertEqual(obs.edges, {"a": (4.0, 2)})
        self.assertEqual(obs.zones["A"][1:], (1, 7.5))
        fleet = SimpleNamespace(taxis={"t": SimpleNamespace(state="curb", trip_no=1)})
        self.session.record(5, fleet)
        self.assertEqual(self.fcd.samples, 2)
        self.advance(6, ("new",), cars, returned=("moved",))
        self.advance(7, ("late",), cars)
        self.assertEqual(self.subscribed(), ["t", "early", "new", "moved"])

    def test_redirect_clears_old_stops_but_keeps_the_active_one_until_resume(self):
        self.sim.vehicle.getStops.return_value = (1, 2)
        self.session.redirect("t", ["a", "d"], "A", TARGET, True)
        names = [c[0] for c in self.sim.vehicle.method_calls]
        self.assertEqual(
            names,
            ["getStops", "replaceStop", "setRoute", "setParkingAreaStop", "setStop", "resume"],
        )
        self.sim.vehicle.replaceStop.assert_called_once_with("t", 1, "")
        self.sim.vehicle.reset_mock()
        self.sim.vehicle.getStops.return_value = (1,)
        self.session.send_back("t", ["a", "w"], 30, 0, False)
        self.sim.vehicle.replaceStop.assert_called_once_with("t", 0, "")
        self.sim.vehicle.resume.assert_not_called()

    def test_failed_stop_removes_the_new_car(self):
        self.sim.vehicle.setParkingAreaStop.side_effect = TraCIException("no")
        with self.assertRaises(CommandError):
            self.session.insert("t", ["a", "d"], "A", TARGET)
        self.sim.vehicle.remove.assert_called_once_with("t")

    def test_command_records_seed_and_never_hides_collisions(self):
        command = sumo_command("n.net.xml.gz", 11, 1, 2400, 9)
        options = dict(zip(command[1::2], command[2::2]))
        self.assertEqual((options["--seed"], options["--end"]), ("11", "2400"))
        self.assertEqual(options["--collision.action"], "warn")
        self.assertEqual(options["--time-to-teleport"], "300")


class PreparationTest(unittest.TestCase):
    def test_plan_and_drop_stops_come_from_the_actual_graph(self):
        case = test_roads.RoadsTest()
        self.addCleanup(case.doCleanups)
        graph, s = case.fixture()
        s = {**load_settings(), **s, "taxi_range_m": [0, 200]}
        s["distance_bands"] = {"near": [0, 1000, 1]}
        router = Router(graph, graph.curbs(s))
        plan = RoutePlan.from_router(router, s)
        self.assertEqual(plan.names(plan.to_curb(plan.index["a"], "A")), ["a", "b"])
        self.assertFalse(plan.wait[plan.index["b"]])
        self.assertTrue(plan.wait[plan.index["a"]])
        exits = {"A": live.common_exit(plan, "A", [plan.index["c"]])}
        self.assertEqual(exits["A"], ["c"])
        self.assertEqual(live.observed_edges(plan, [plan.index["a"]], exits), ["b", "c", "a"])
        stop = live.drop_stop(graph, s, graph.roads[graph.index["c"]], "near")
        self.assertEqual((stop["edge"], stop["lane"], stop["pos"]), ("c", 1, 20))


if __name__ == "__main__":
    unittest.main()
