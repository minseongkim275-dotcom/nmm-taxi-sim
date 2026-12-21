import unittest
from .live import Controller, Snapshot, observe
from unittest.mock import MagicMock


class LiveTest(unittest.TestCase):
    def test_quiet_prefers_shorter_walk_larger_platform_queue_moves_it_south(self):
        free = Snapshot()
        self.assertEqual(Controller().choose(0, "N", {"N": free, "S": free})["side"], "N")
        for busy in (Snapshot(waiters=38), Snapshot(queued=18)):
            result = Controller().choose(0, "N", {"N": busy, "S": free})
            self.assertEqual(result["side"], "S")
            self.assertEqual(Controller().choose(0, "N", {"N": busy, "S": busy})["side"], "N")

    def test_measured_road_delay_can_change_an_otherwise_identical_decision(self):
        free, busy, slow = Snapshot(), Snapshot(queued=12), Snapshot(queued=12, approach_s=55)
        self.assertEqual(Controller().choose(5, "N", {"N": busy, "S": free})["side"], "N")
        self.assertEqual(Controller().choose(5, "N", {"N": slow, "S": free})["side"], "S")
        self.assertEqual(Controller().choose(5, "N", {"N": slow, "S": slow})["side"], "N")

    def test_concurrent_requests_count_once_and_old_reservations_expire(self):
        ctrl = Controller()
        empty = {"N": Snapshot(), "S": Snapshot()}
        assignments = [ctrl.choose(100, "N", empty)["side"] for _ in range(42)]
        self.assertIn("S", assignments)
        self.assertEqual(assignments[0], "N")
        again = ctrl.choose(500, "N", empty)
        self.assertEqual(again["side"], "N")
        self.assertEqual(again["N"]["pending"], 0)
        self.assertEqual(again["S"]["pending"], 0)

    def test_get_current_traffic_and_distinguish_boarding_taxis(self):
        sim = MagicMock()
        sim.busstop.getPersonCount.return_value = 5
        sim.busstop.getVehicleCount.return_value = 3
        sim.lane.getLastStepHaltingNumber.return_value = 8
        sim.lane.getLastStepVehicleIDs.return_value = [
            "a",
            "b",
            "c",
            "d",
            "e",
            "on",
            "past",
            "moving",
        ]
        sim.vehicle.getLanePosition.side_effect = lambda vid: {"on": 110, "past": 132}.get(vid, 80)
        sim.vehicle.getSpeed.side_effect = lambda vid: 10 if vid == "moving" else 0
        sim.lane.getLastStepMeanSpeed.return_value = 5
        state = observe(sim, "N")
        self.assertEqual((state.waiters, state.occupied, state.queued), (5, 3, 5))
        self.assertGreater(state.approach_s, 0)
        sim.busstop.getPersonCount.assert_called_once_with("N")
        sim.lane.getLastStepHaltingNumber.assert_called_with("toW_1")
        sim.lane.getLastStepMeanSpeed.assert_any_call("fromE_2")
        sim.lane.getLastStepMeanSpeed.assert_any_call("fromE_3")

    def test_south_signal_queue_past_pickup_does_not_count(self):
        sim = MagicMock()
        sim.busstop.getVehicleCount.return_value = 0
        sim.lane.getLastStepHaltingNumber.return_value = 2
        sim.lane.getLastStepMeanSpeed.return_value = 5
        sim.lane.getLastStepVehicleIDs.return_value = ["waiting", "left"]
        sim.vehicle.getLanePosition.side_effect = lambda vid: 480 if vid == "waiting" else 555
        sim.vehicle.getSpeed.return_value = 0
        self.assertEqual(observe(sim, "S").queued, 1)
        sim.lane.getLastStepVehicleIDs.assert_called_with("fromW_1")

    def test_same_request_time_samples_once_and_pooled_walk_keeps_side(self):
        from unittest.mock import patch
        from .live import interact

        clock = [0]
        sim = MagicMock()
        sim.simulationStep.side_effect = lambda t: clock.__setitem__(0, t)
        group = {"id": 0, "departures": [10, 21], "release": 10, "side": "N", "parties": [0, 2]}
        other = {"id": 1, "departures": [10], "release": 10, "side": "N", "parties": [1]}
        reads = []

        def read(_, side, mode):
            reads.append((clock[0], side, mode))
            # A very congested N at t=10. No query allowed when a later
            # match joins a group already walking to S.
            return Snapshot(waiters=80 if side == "N" and clock[0] == 10 else 0)

        with patch("micro.live.observe", side_effect=read):
            decisions = interact(sim, [group, other], 90, "live", 2)
        self.assertEqual(reads, [(10, "N", "live"), (10, "S", "live")])
        self.assertEqual([r["side"] for r in decisions], ["S", "S"])
        self.assertEqual([r["S"]["pending"] for r in decisions], [0, 1])
        self.assertEqual(
            [call.kwargs["stopID"] for call in sim.person.appendWalkingStage.call_args_list],
            ["S"] * 3,
        )
        self.assertEqual(sim.vehicle.add.call_count, 2)
        self.assertEqual(sim.vehicle.add.call_args_list[-1].kwargs["depart"], "351")
        self.assertEqual(clock[0], 90)

    def test_ablation_does_not_use_disabled_sensors(self):
        sim = MagicMock()
        sim.busstop.getPersonCount.return_value = 3
        sim.busstop.getVehicleCount.return_value = 1
        sim.lane.getLastStepHaltingNumber.return_value = 0
        self.assertEqual(observe(sim, "N", "history"), Snapshot())
        self.assertEqual(sim.mock_calls, [])
        self.assertEqual(observe(sim, "N", "queue"), Snapshot(waiters=3, occupied=1))
        sim.lane.getLastStepMeanSpeed.assert_not_called()
