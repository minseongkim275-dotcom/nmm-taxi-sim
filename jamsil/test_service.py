import unittest
from unittest.mock import MagicMock
from micro.live import Snapshot
from jamsil.service import berth, choose, observe, schedule, compact_tracks


class ServiceTest(unittest.TestCase):
    def test_berth_fits_lane(self):
        self.assertEqual(berth(8, 80), (1, 33))
        self.assertEqual(berth(44, 46), (13, 45))
        self.assertEqual(berth(7, 30), (1, 29))

    def test_dispatch_respects_route_time_queue_and_delay(self):
        states = dict(N=Snapshot(), S=Snapshot())
        pending = dict(N=[], S=[])
        duration = dict(N=100, S=132)
        self.assertEqual(choose(3, "N", duration, states, pending)["side"], "N")
        self.assertEqual(pending["N"], [103])
        states["N"] = Snapshot(approach_s=50)
        self.assertEqual(choose(5, "N", duration, states, pending)["side"], "S")
        states["N"] = Snapshot(waiters=50)
        result = choose(200, "N", duration, states, pending)
        self.assertEqual(result["side"], "S")
        self.assertEqual(result["N"]["pending"], 0)

    def test_only_queueing_taxis_and_observed_road_speed(self):
        sim = MagicMock()
        sim.busstop.getPersonCount.return_value = 5
        sim.busstop.getVehicleCount.return_value = 2
        sim.lane.getLastStepVehicleIDs.return_value = ["t1", "t2", "c3"]
        sim.vehicle.getLanePosition.side_effect = lambda v: 12 if v == "t2" else 5
        sim.vehicle.getSpeed.return_value = 0.05
        sim.lane.getLastStepMeanSpeed.return_value = 5
        stop = dict(lane="curb", start=10, approach=[("a", 100, 10)])
        self.assertEqual(observe(sim, "S", stop), Snapshot(5, 2, 1, 10))

    def test_taxi_departure_after_last_release(self):
        self.assertEqual(schedule([30, 60], 90, 50), 100)
        self.assertEqual(schedule([30, 60], 30, 90), 60)

    def test_hold_does_not_skip_lane_or_departure(self):
        items = [dict(track=[[t, 1, 0, 0] for t in range(5)] + [[5, 2, 0, 0], [6, 2, 1, 1]])]
        compact_tracks(items)
        self.assertEqual([a[0] for a in items[0]["track"]], [0, 4, 5, 6])

    def test_approach_only_samples_connected_through_lanes(self):
        from jamsil.service import approach

        a, b = MagicMock(), MagicMock()
        a.getLength.return_value = 120
        lanes = []
        for name in ("left", "right"):
            lane = MagicMock()
            lane.getFromLane().getID.return_value = name
            lane.getFromLane().getSpeed.return_value = 12
            lanes.append(lane)
        a.getAllowedOutgoing.return_value = {b: lanes}
        self.assertEqual(approach((a, b), a, 90), [("left", 45, 12), ("right", 45, 12)])

    def test_walkers_released_one_second_apart_at_each_gate(self):
        from jamsil.service import release_walker

        gates = {}
        self.assertEqual([release_walker(gates, "A", 50) for _ in range(3)], [50, 51, 52])
        self.assertEqual(release_walker(gates, "B", 50), 50)
        self.assertEqual(release_walker(gates, "A", 51), 53)
        self.assertEqual(release_walker(gates, "A", 56), 56)
