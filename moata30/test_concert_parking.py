"""Taxis parked off the road stay in the testbed recording, without a SUMO process."""

import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import traci.constants as tc
from traci.exceptions import TraCIException

from . import fleet as F
from .lab_monitor import Monitor
from .live_control import Motion, Observation
from .live_session import FcdWriter, SumoSession

ROAD = "218899419#2"
LANE = ROAD + "_0"
PARKED = 131  # stopped + parking + parking area, as reported by SUMO 1.27


def car(lane="", stop=PARKED, road=ROAD, pos=30.0, speed=0.0):
    return {
        tc.VAR_ROAD_ID: road,
        tc.VAR_LANE_ID: lane,
        tc.VAR_LANEPOSITION: pos,
        tc.VAR_SPEED: speed,
        tc.VAR_POSITION: (100.0 + pos, 20.0),
        tc.VAR_ANGLE: 90.0,
        tc.VAR_STOPSTATE: stop,
        tc.VAR_DISTANCE: 0.0,
    }


def stop_at(lane, flags=tc.STOP_PARKING | tc.STOP_PARKING_AREA):
    return SimpleNamespace(lane=lane, stopFlags=flags)


class ParkingRecordTest(unittest.TestCase):
    def setUp(self):
        self.start(taxis_only=True)

    def start(self, **options):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "fcd.xml.gz"
        self.fcd = FcdWriter(self.path, 0, 100)
        self.addCleanup(self.fcd.close)
        self.sim = mock.MagicMock()
        self.get_stops = self.sim.vehicle.getStops
        self.get_stops.return_value = (stop_at(LANE),)
        self.session = SumoSession(self.sim, tc, TraCIException, ["t"], [], [], self.fcd, **options)
        self.taxi = SimpleNamespace(state="boarding", trip_no=2)
        self.fleet = SimpleNamespace(taxis={"t": self.taxi})

    def observe(self, second, **cars):
        self.sim.simulation.getSubscriptionResults.return_value = {
            tc.VAR_TIME: float(second),
            tc.VAR_DEPARTED_VEHICLES_IDS: (),
            tc.VAR_ARRIVED_VEHICLES_IDS: (),
            tc.VAR_TELEPORT_STARTING_VEHICLES_IDS: (),
            tc.VAR_TELEPORT_ENDING_VEHICLES_IDS: (),
            tc.VAR_COLLIDING_VEHICLES_NUMBER: 0,
            tc.VAR_EMERGENCYSTOPPING_VEHICLES_IDS: (),
        }
        self.sim.vehicle.getAllSubscriptionResults.return_value = cars
        return self.session.step()

    def tick(self, second, **cars):
        self.observe(second, **cars)
        self.session.record(second, self.fleet)

    def saved(self):
        self.fcd.close()
        with gzip.open(self.path, "rt", encoding="utf-8") as file:
            return [dict(v.attrib) for v in ET.parse(file).getroot().iter("vehicle")]

    def test_parked_taxi_keeps_its_observed_pose_and_state(self):
        self.tick(1, t=car())
        self.assertEqual(
            self.saved(),
            [
                dict(
                    id="t", x="130.00", y="20.00", angle="90.00", type="taxi", speed="0.00",
                    pos="30.00", lane=LANE, state="boarding", trip="2", parked="1",
                )
            ],
        )
        self.assertEqual(self.fcd.off_network, 0)

    def test_long_parking_asks_once_but_follows_the_fleet_state(self):
        for t in range(1, 50):
            self.tick(t, t=car())
        self.taxi.state = "idle"
        self.tick(50, t=car())
        self.get_stops.assert_called_once_with("t")
        rows = self.saved()
        self.assertEqual((len(rows), rows[0]["state"], rows[-1]["state"]), (50, "boarding", "idle"))

    def test_next_parking_is_asked_again(self):
        self.tick(1, t=car())
        self.tick(2, t=car(lane=LANE, stop=0, speed=3.0))
        self.get_stops.return_value = (stop_at(ROAD + "_1"),)
        self.tick(3, t=car())  # same place after driving
        self.get_stops.return_value = (stop_at("d_0"),)
        self.tick(4, t=car(road="d"))  # another place without a driving sample
        self.assertEqual([r["lane"] for r in self.saved()], [LANE, LANE, ROAD + "_1", "d_0"])
        self.assertEqual(self.get_stops.call_count, 3)

    def test_departure_command_never_borrows_the_next_stop(self):
        self.tick(1, t=car())
        self.observe(2, t=car())
        self.session.resume("t")
        self.get_stops.return_value = (stop_at(ROAD + "_1"),)
        self.session.record(2, self.fleet)  # still the pose observed before the command
        self.assertEqual(self.saved()[-1]["lane"], LANE)
        self.get_stops.assert_called_once_with("t")

    def test_departure_before_the_first_record_stays_missing(self):
        self.observe(1, t=car())
        self.session.resume("t")
        self.session.record(1, self.fleet)
        self.get_stops.assert_not_called()
        self.assertEqual((self.fcd.samples, self.fcd.off_network), (0, 1))

    def test_unconfirmed_lane_stays_missing_and_is_not_polled(self):
        cases = {
            "no stop": (),
            "other road": (stop_at("d_0"),),
            "no index": (stop_at(ROAD),),
            "empty": (stop_at(""),),
            "not parking": (stop_at(LANE, 0),),
            "error": TraCIException("no"),
        }
        for label, answer in cases.items():
            with self.subTest(label):
                self.start(taxis_only=True)
                if isinstance(answer, Exception):
                    self.get_stops.side_effect = answer
                else:
                    self.get_stops.return_value = answer
                self.tick(1, t=car())
                self.tick(2, t=car())
                self.assertEqual((self.fcd.samples, self.fcd.off_network), (0, 2))
                self.get_stops.assert_called_once_with("t")

    def test_teleport_and_background_gaps_are_not_filled(self):
        background = car()
        del background[tc.VAR_ROAD_ID]  # never subscribed for other cars
        self.tick(1, t=car(stop=0), b=background)
        self.get_stops.assert_not_called()
        self.assertEqual((self.fcd.samples, self.fcd.off_network), (0, 2))

    def test_known_lane_is_written_without_a_query(self):
        self.tick(1, t=car(lane=LANE))
        self.get_stops.assert_not_called()
        self.assertEqual(self.saved()[0]["lane"], LANE)

    def test_default_run_is_unchanged(self):
        self.start()
        self.tick(1, t=car())
        self.get_stops.assert_not_called()
        self.assertEqual((self.fcd.samples, self.fcd.off_network), (0, 1))


class ParkingMonitorTest(unittest.TestCase):
    def setUp(self):
        self.taxi = SimpleNamespace(state=F.SERVICE, request="r", trip_no=1, zone="A", entered=True)
        fleet = SimpleNamespace(taxis={"t": self.taxi}, queue=[], released=0, boardings=[])
        self.controller = SimpleNamespace(fleet=fleet)
        self.start()

    def start(self):
        self.monitor = Monitor(dict(stall_s=3), dict(step_s=1, interval_s=60))

    def watch(self, seconds, state, edge=ROAD, lane="", stopped=True, parked=True, teleported=()):
        self.taxi.state = state
        for second in seconds:
            motion = Motion(edge, lane, 30.0, 0.0, 0.0, stopped, parked)
            obs = Observation(second, {"t": motion}, teleported=teleported)
            self.monitor.observe(obs, self.controller)

    def missing(self):
        return sum(r["taxi_missing_samples"] for r in self.monitor.result()["intervals"])

    def stalls(self):
        return self.monitor.result()["stalls"]

    def test_planned_parking_is_neither_missing_nor_a_stall(self):
        for state in (F.CURB, F.SERVICE, F.DROPPING, F.FREE, F.IDLE):
            with self.subTest(state):
                self.start()
                self.watch(range(1, 5), state)
                self.assertEqual((self.missing(), self.stalls()), (0, []))
                self.assertEqual(self.monitor.result()["intervals"][0]["taxis_on_road_mean"], 0)

    def test_blocked_exit_counts_only_from_the_leaving_state(self):
        self.watch(range(1, 5), F.SERVICE)
        self.watch(range(5, 9), F.LEAVING)
        (stall,) = self.stalls()
        self.assertEqual(
            (stall["kind"], stall["start_s"], stall["duration_s"], stall["edge"]),
            ("berth_exit", 4, 4, ROAD),
        )
        self.assertIsNone(stall["ended_by"])
        self.assertEqual(self.missing(), 0)
        self.watch([9], F.SERVICE)
        self.assertEqual(self.stalls()[0]["ended_by"], "planned_stop")

    def test_unconfirmed_places_stay_missing(self):
        cases = {
            "no road": dict(edge=""),
            "not parked": dict(parked=False),
            "not stopped": dict(stopped=False),
            "off network": dict(stopped=False, parked=False),
            "teleport": dict(teleported=("t",)),
        }
        for label, options in cases.items():
            with self.subTest(label):
                self.start()
                self.watch(range(1, 5), F.LEAVING, **options)
                self.assertEqual((self.missing(), self.stalls()), (4, []))

    def test_lost_sight_ends_a_blocked_exit(self):
        self.watch(range(1, 5), F.LEAVING)
        self.watch([5], F.LEAVING, edge="", stopped=False, parked=False)
        self.assertEqual(self.stalls()[0]["ended_by"], "missing")
        self.assertEqual(self.missing(), 1)

    def test_road_stall_is_unchanged(self):
        self.watch(range(1, 5), F.ONBOARD, lane=LANE, stopped=False, parked=False)
        self.assertEqual([s["kind"] for s in self.stalls()], ["road"])
        self.assertEqual(self.missing(), 0)


if __name__ == "__main__":
    unittest.main()
