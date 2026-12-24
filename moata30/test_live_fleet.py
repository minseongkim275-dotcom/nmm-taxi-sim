"""Whole taxi cycles on a toy ring road that stands in for the SUMO session."""

import unittest

from . import fleet as F
from .live_control import CommandError, Controller, Motion, Observation
from .test_live_dispatch import SETTINGS, ring_plan


class Ring:
    """Moves cars 10 m per second along their commanded routes and obeys stops."""

    def __init__(self, plan):
        self.plan = plan
        self.time = 0
        self.cars = {}
        self.new = []
        self.refuse_entry = False
        self.refuse = set()
        self.inserted = []
        self.gone = []

    def _check(self, action):
        if action in self.refuse:
            raise CommandError(action)

    def _curb_stop(self, zone):
        curb = self.plan.curbs[zone]
        return curb["edge"], (curb["start"] + curb["end"]) / 2

    def insert(self, name, route, zone, target):
        self._check("insert")
        if name in self.cars:
            raise AssertionError("duplicated taxi")
        self.inserted.append(name)
        self.new.append(name)
        stops = [self._curb_stop(zone), (target["edge"], target["pos"])]
        self.cars[name] = dict(route=list(route), k=0, pos=0.0, stops=stops, at=False, far=0.0)

    def withdraw(self, name):
        self.new.remove(name)
        del self.cars[name]

    def _reroute(self, name, route, stops, parked):
        car = self.cars[name]
        if route[0] != car["route"][car["k"]]:
            raise AssertionError("route must start on the current road")
        if car["at"] != parked:
            raise AssertionError("parking state mismatch")
        car.update(route=list(route), k=0, stops=stops, at=False)

    def redirect(self, name, route, zone, target, parked):
        self._check("redirect")
        stops = [self._curb_stop(zone), (target["edge"], target["pos"])]
        self._reroute(name, route, stops, parked)

    def send_back(self, name, route, pos, lane, parked):
        self._reroute(name, route, [(route[-1], pos)], parked)

    def resume(self, name):
        car = self.cars[name]
        if not car["at"]:
            raise CommandError("not stopped")
        car["at"] = False

    def _berths_full(self, car):
        """SUMO keeps a car in the lane while its parking area has no free space."""
        edge = car["route"][car["k"]]
        curbs = {c["edge"]: c for c in self.plan.curbs.values()}
        if edge not in curbs or not car["stops"] or car["stops"][0][0] != edge:
            return False
        inside = sum(c["at"] and c["route"][c["k"]] == edge for c in self.cars.values())
        return inside >= curbs[edge]["slots"] and car["pos"] + 10 >= car["stops"][0][1]

    def step(self):
        self.time += 1
        departed = []
        if not self.refuse_entry:
            departed, self.new = self.new, []
        seen = {}
        for name, car in list(self.cars.items()):
            if name in self.new:
                continue
            speed = 0.0
            if name in self.gone:
                del self.cars[name]
                continue
            if not car["at"] and name not in departed and not self._berths_full(car):
                speed = 10.0
                car["pos"] += speed
                car["far"] += speed
                if car["pos"] >= 100:
                    car["pos"] -= 100
                    car["k"] += 1
                edge = car["route"][car["k"]]
                if car["stops"] and car["stops"][0][0] == edge and car["pos"] >= car["stops"][0][1]:
                    # The destination may recur on the approach, but only in stop order.
                    car["stops"].pop(0)
                    car["at"], speed = True, 0.0
            edge = car["route"][car["k"]]
            seen[name] = Motion(
                edge, edge + "_0", car["pos"], speed, car["far"], car["at"], car["at"]
            )
        gone, self.gone = self.gone, []
        return Observation(self.time, seen, departed=departed, arrived=gone)


class CycleTest(unittest.TestCase):
    def build(self, calls, taxis=1):
        plan = ring_plan()
        self.events = []
        self.ring = Ring(plan)
        cars = [
            dict(taxi_id=f"taxi_{i}", edge="w", radius_m=1500) for i in range(taxis)
        ]
        requests = [
            dict(
                request_id=f"req_{i}",
                request_s=t,
                gate="A",
                walks=dict(A=walk, B=600),
                destination=dict(edge="d", lane=0, pos=50),
            )
            for i, (t, walk) in enumerate(calls)
        ]
        self.control = Controller(
            SETTINGS, plan, cars, requests, dict(A=["m"], B=["d"]), self.ring, self.events.append
        )
        return self.control

    def run_until(self, end):
        while self.ring.time < end:
            self.control.step(self.ring.step())

    def named(self, name):
        return [e for e in self.events if e["event"] == name]

    def test_future_call_is_invisible_until_its_request_time(self):
        self.build([(42, 60)])
        self.run_until(41)
        self.assertEqual(self.events, [])
        self.assertEqual(self.control.metrics()["released"], 0)
        self.run_until(45)
        self.assertEqual([e["event"] for e in self.events[:2]], ["requested", "assigned"])
        self.assertEqual(self.events[1]["t"], 45)
        self.assertTrue(self.events[1]["candidates"])

    def test_early_car_waits_and_boarding_needs_both(self):
        self.build([(3, 100)])
        self.run_until(200)
        curb, person, board, leave = (
            self.named(n) for n in ("at_curb", "passenger_arrived", "boarded", "departed")
        )
        self.assertEqual(len(board), 1)
        self.assertLess(curb[0]["t"], person[0]["t"])
        self.assertEqual(board[0]["t"], 105)
        self.assertGreater(leave[0]["t"], board[0]["t"] + 30 - 1)
        # A car that could be early waits off the berth until it is nearly time.
        self.assertGreater(self.named("approaching")[0]["t"], 5)

    def test_same_car_serves_two_trips_without_being_inserted_again(self):
        self.build([(1, 60), (2, 60)])
        self.run_until(400)
        self.assertEqual(self.ring.inserted, ["taxi_0"])
        self.assertEqual([(e["taxi_id"], e["trip_no"]) for e in self.named("dropped")],
                         [("taxi_0", 1), ("taxi_0", 2)])
        self.assertEqual({e["request_id"] for e in self.named("dropped")}, {"req_0", "req_1"})
        result = self.control.metrics()
        self.assertEqual((result["reused_trips"], result["dropped"]), (1, 2))
        self.assertGreater(result["distance_m"]["occupied"], 0)
        self.assertGreater(result["empty_distance_m"], 0)
        self.assertEqual(self.control.fleet.taxis["taxi_0"].state, F.IDLE)

    def test_returning_car_can_take_a_new_call_on_the_road(self):
        self.build([(1, 30)])
        while not self.named("returning"):
            self.run_until(self.ring.time + 1)
        self.assertEqual(self.control.fleet.taxis["taxi_0"].state, F.RETURNING)
        extra = F.Request(dict(
            request_id="late", request_s=self.ring.time + 1, gate="A", walks=dict(A=20, B=600),
            destination=dict(edge="d", lane=0, pos=50),
        ))
        self.control.fleet.requests["late"] = extra
        self.control.fleet.queue.append(extra)
        self.run_until(self.ring.time + 250)
        self.assertEqual(extra.status, "dropped")
        second = [e for e in self.named("assigned") if e["request_id"] == "late"]
        self.assertEqual(second[0]["trip_no"], 2)
        between = [e["event"] for e in self.events]
        start = between.index("returning")
        self.assertNotIn("idle", between[start : between.index("approaching", start)])

    def test_berths_never_hold_more_cars_than_slots(self):
        self.build([(1, 60)] * 6, taxis=6)
        most = 0
        while self.ring.time < 500:
            self.run_until(self.ring.time + 1)
            states = [x.state for x in self.control.fleet.taxis.values()]
            most = max(most, sum(s in F.AT_BERTH for s in states))
        self.assertEqual(self.control.metrics()["dropped"], 6)
        self.assertEqual(most, 2)

    def test_blocked_entry_returns_the_call_and_keeps_its_curb(self):
        self.build([(1, 60)])
        self.ring.refuse_entry = True
        self.run_until(110)
        cancelled = self.named("assignment_cancelled")
        self.assertEqual(cancelled[0]["reason"], "entry_timeout")
        self.assertEqual(self.control.fleet.requests["req_0"].status, "waiting")
        self.ring.refuse_entry = False
        self.run_until(450)
        self.assertEqual({e["zone"] for e in self.named("assigned")}, {"A"})
        self.assertEqual(len(self.named("passenger_arrived")), 1)
        self.assertEqual(self.control.metrics()["dropped"], 1)

    def test_rejected_command_does_not_leave_a_phantom_reservation(self):
        self.build([(1, 60)])
        self.ring.refuse = {"insert"}
        self.run_until(50)
        result = self.control.metrics()
        self.assertGreater(result["rejected_commands"], 0)
        self.assertEqual(result["request_status"]["waiting"], 1)
        self.assertEqual(self.control.trips, {})

    def test_vanished_car_is_not_an_arrival(self):
        self.build([(1, 30)])
        while not self.named("departed"):
            self.run_until(self.ring.time + 1)
        self.ring.gone = ["taxi_0"]
        self.run_until(self.ring.time + 100)
        result = self.control.metrics()
        self.assertEqual((result["dropped"], result["request_status"]["lost"]), (0, 1))
        self.assertEqual(self.named("dropped"), [])

    def test_closing_account_puts_every_released_call_in_one_state(self):
        self.build([(1, 60), (2, 60), (3, 60), (9000, 60)])
        self.run_until(130)
        result = self.control.metrics()
        self.assertEqual(result["released"], 3)
        self.assertEqual(result["not_released"], 1)
        self.assertEqual(sum(result["request_status"].values()), 3)
        self.assertEqual(result["pickup_wait_s"]["denominator"], 3)
        self.assertEqual(result["pickup_wait_s"]["completed"], result["boarded"])


class FleetTest(unittest.TestCase):
    def setUp(self):
        self.events = []
        request = dict(gate="A", walks=dict(A=10), destination=None, request_s=0)
        self.fleet = F.Fleet(
            [dict(taxi_id="t", edge=0, radius_m=1000)],
            [dict(request, request_id=k) for k in ("r", "q")],
            self.events.append,
        )
        self.fleet.reveal(0)

    def test_car_in_service_cannot_take_a_second_call(self):
        self.fleet.assign(0, "r", "t", "A")
        with self.assertRaises(ValueError):
            self.fleet.assign(0, "q", "t", "A")
        self.fleet.approach(0, "t")
        self.fleet.at_curb(5, "t")
        self.assertFalse(self.fleet.board(5, "t"))
        self.fleet.walk(10)
        self.assertTrue(self.fleet.board(10, "t"))
        with self.assertRaises(ValueError):
            self.fleet.board(11, "t")
        self.assertEqual(self.fleet.available(11), [])

    def test_return_after_dropoff_is_not_an_unfinished_ride(self):
        self.fleet.assign(0, "r", "t", "A")
        self.fleet.approach(0, "t")
        self.fleet.at_curb(10, "t")
        self.fleet.walk(10)
        self.fleet.board(10, "t")
        self.fleet.pull_out("t")
        self.fleet.depart(41, "t")
        self.fleet.stop_to_drop("t")
        self.fleet.drop(90, "t")
        self.fleet.go_back(95, "t")
        result = self.fleet.summary()
        self.assertEqual((result["not_dropped"], result["returning_unfinished"]), (0, 1))
        self.assertEqual(result["request_status"], dict(waiting=1, assigned=0, onboard=0, dropped=1, lost=0))

    def test_p95_uses_completed_nearest_rank(self):
        self.assertEqual(F.p95(list(range(1, 21))), 19)
        self.assertIsNone(F.p95([]))


if __name__ == "__main__":
    unittest.main()
