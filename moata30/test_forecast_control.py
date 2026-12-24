"""Lab controller on a toy ring road that really moves cars. No SUMO."""

import copy
from types import SimpleNamespace
import unittest

from .forecast_lab import config, contract, control, exchange, ledger, minutes, policies
from .live_control import Motion, Observation
from .test_live_dispatch import ring_plan

CLOCK = contract.Clock("2026-12-24T12:30:00Z")
BAYS = {"A": ("A-1", "A-2"), "B": ("B-1", "B-2")}
SPOT = {"A-1": 80, "A-2": 90, "B-1": 80, "B-2": 90, "STAGE-A": 40, "STAGE-B": 60}
EDGE = {"A-1": "a", "A-2": "a", "B-1": "b", "B-2": "b", "STAGE-A": "x", "STAGE-B": "m"}


class Road:
    """10 m/s along the given route, stopping at each stop until told to go on."""

    def __init__(self):
        self.t = 0
        self.cars = {}
        self.log = []
        self.fresh = []

    def _stops(self, stops):
        return [
            (EDGE[s[1]], SPOT[s[1]], s[1]) if s[0] == "park" else (s[1]["edge"], s[1]["pos"], None)
            for s in stops
        ]

    def insert(self, name, route, stops, pos=0.0):
        self.log.append((self.t, "insert", name))
        self.cars[name] = SimpleNamespace(
            route=list(route), at=0, pos=pos, stops=self._stops(stops), stopped=False, metres=0.0, place=None
        )
        self.fresh.append(name)

    def go(self, name, route, stops, parked):
        car = self.cars[name]
        assert route[0] == car.route[car.at], (route, car.route[car.at :])
        self.log.append((self.t, "go", name))
        car.route, car.at, car.stops, car.stopped, car.place = list(route), 0, self._stops(stops), False, None

    def resume(self, name):
        car = self.cars[name]
        car.stops.pop(0)
        car.stopped, car.place = False, None

    def withdraw(self, name):
        del self.cars[name]

    def parked_at(self, name):
        return self.cars[name].place

    def lane_speed(self, lane, speed):
        self.log.append((self.t, "lane", lane, speed))

    def step(self):
        self.t += 1
        departed, self.fresh = self.fresh, []
        for car in self.cars.values():
            left = 10.0
            while left > 0 and not car.stopped:
                target = car.stops[0] if car.stops else None
                here = car.route[car.at]
                goal = target[1] if target and target[0] == here and target[1] >= car.pos else 100.0
                move = min(left, goal - car.pos)
                car.pos += move
                car.metres += move
                left -= move
                if target and target[0] == here and car.pos == target[1]:
                    car.stopped, car.place = True, target[2]
                elif car.pos >= 100:
                    if car.at + 1 == len(car.route):
                        break
                    car.at, car.pos = car.at + 1, 0.0
        motions = {
            n: Motion(c.route[c.at], c.route[c.at] + "_0", c.pos, 0.0 if c.stopped else 10.0, c.metres, c.stopped, c.stopped)
            for n, c in self.cars.items()
        }
        return Observation(self.t, motions, departed=departed)


class Paths:
    def __init__(self, plan):
        self.plan = plan

    def between(self, i, j):
        path = [i]
        while path[-1] != j or len(path) == 1:
            path.append((path[-1] + 1) % 6)
        return path

    def seconds(self, path):
        return 10.0 * (len(path) - 1)

    def resting(self, i, radius, taxi_id):
        return self.between(i, self.plan.index["w"]), 50.0


def person(name, t, people=1, zone="A", dest="d", **more):
    row = dict(
        call_id=name, party_id="P" + name, headcount=people, gate_id="A", preferred_zone_id=zone,
        eligible_zones=["A", "B"], walks=dict(A=60, B=60), exit_s=t, declared_ready_s=t, request_s=t,
        wait_limit_s=t + 900, pool_consent=False, outside_s=0, report_delay_s=0,
        destination=dict(edge=dest, lane=0, pos=20.0, distance_m=1000.0, band="near"),
    )  # fmt: skip
    return dict(row, **more)


def taxi(name, **more):
    row = dict(taxi_id=name, edge="w", radius_m=1500, stage_zone=None, seats=3, shift_from_s=0,
               shift_until_s=99999, other_jobs=[])  # fmt: skip
    return dict(row, **more)


CALM = dict(cancel_per_min_waiting=0.0, cancel_per_min_assigned=0.0, no_show=0.0, driver_accept=1.0,
            rep_accept=1.0, recommend_accept=1.0)  # fmt: skip


class Lab:
    def __init__(self, calls, taxis, policy="P1", predictor=None, **change):
        c = config.scenario(**{**CALM, **change})
        plan = ring_plan()
        self.road = Road()
        self.ledger = ledger.Ledger("R", "E", "SHOW", CLOCK, BAYS)
        lots = {z: dict(id=f"STAGE-{z}", edge=EDGE[f"STAGE-{z}"], lane=0, pos=SPOT[f"STAGE-{z}"], slots=4) for z in BAYS}
        self.control = control.LabController(
            c, plan, dict(calls=calls, taxis=taxis), dict(exits={}, lots=lots), self.road, self.ledger,
            pair_id="PAIR", paths=Paths(plan), policy=policies.make(policy, c), clock=CLOCK, predictor=predictor,
        )  # fmt: skip

    def run(self, until):
        while self.road.t < until:
            self.control.step(self.road.step())
        return self

    def names(self, *kinds):
        return [(e["sim_s"], e["event_type"], e["entity_id"]) for e in self.ledger.events if e["event_type"] in kinds]

    def first(self, kind):
        return next((e for e in self.ledger.events if e["event_type"] == kind), None)

    def reasons(self, kind):
        return [e["reason"] for e in self.ledger.events if e["event_type"] == kind]


class ServiceTest(unittest.TestCase):
    def test_one_party_goes_through_every_stage_once(self):
        lab = Lab([person("C1", 10, people=2)], [taxi("V1")]).run(600)
        kinds = [k for _, k, _ in lab.names("requested", "held", "assigned", "passenger_arrived", "boarded", "departed", "dropped")]
        self.assertEqual(kinds, ["requested", "held", "assigned", "passenger_arrived", "boarded", "departed", "dropped"])
        self.assertEqual(len(lab.names("bay_occupied")), 1)
        self.assertEqual(len(lab.names("bay_left")), 1)
        self.assertEqual(minutes.balance_errors(lab.ledger.events, CLOCK, BAYS, 600), [])
        self.assertGreaterEqual(lab.first("boarded")["sim_s"], lab.first("passenger_arrived")["sim_s"])

    def test_same_policy_order_for_p0(self):
        lab = Lab([person("C1", 10), person("C2", 11)], [taxi("V1"), taxi("V2")], policy="P0").run(600)
        self.assertEqual(len(lab.names("dropped")), 2)
        self.assertEqual({e["policy"] for e in lab.ledger.events if e["event_type"] == "held"}, {"P0_CHOOSE"})

    def test_two_parties_share_one_trip_and_two_stops(self):
        calls = [person("C1", 10, 2, pool_consent=True, dest="d"), person("C2", 10, 1, pool_consent=True, dest="w")]
        lab = Lab(calls, [taxi("V1"), taxi("V2")]).run(700)
        trips = {e["trip_id"] for e in lab.ledger.events if e["event_type"] == "assigned"}
        self.assertEqual(len(trips), 1)
        self.assertEqual([n for _, _, n in lab.names("dropped")], ["C1", "C2"])
        self.assertEqual(sum(k == "insert" for _, k, *_ in lab.road.log), 1)
        self.assertEqual(len(lab.names("bay_occupied")), 1)

    def test_without_a_quote_parties_ride_alone(self):
        calls = [person("C1", 10, 2, pool_consent=True), person("C2", 10, 1, pool_consent=True, dest="w")]
        lab = Lab(calls, [taxi("V1"), taxi("V2")], quote_mode="missing").run(700)
        self.assertEqual(len({e["trip_id"] for e in lab.ledger.events if e["event_type"] == "assigned"}), 2)
        self.assertIn("QUOTE_MISSING", lab.reasons("share_blocked"))

    def test_a_taxi_is_reused_after_the_drop(self):
        lab = Lab([person("C1", 10), person("C2", 400)], [taxi("V1")]).run(1200)
        self.assertEqual(len(lab.names("dropped")), 2)

    def test_no_double_booking_under_pressure(self):
        calls = [person(f"C{i:02d}", 10 + i, zone="AB"[i % 2]) for i in range(24)]
        lab = Lab(calls, [taxi(f"V{i}") for i in range(5)]).run(3000)
        self.assertEqual(len(lab.names("boarded")), 24)
        self.assertEqual(minutes.balance_errors(lab.ledger.events, CLOCK, BAYS, 3000), [])


class FailureTest(unittest.TestCase):
    def test_a_released_car_never_keeps_a_bay_it_no_longer_holds(self):
        """On the real map resting_place finds nothing from a stand."""
        for cancel_at in range(12, 140, 8):
            lab = Lab([person("C1", 10), person("C2", 200)], [taxi("V1"), taxi("V2")])
            lab.control.plan.resting_place = lambda *a: None
            lab.run(cancel_at)
            if lab.control.calls["C1"].waiting:
                lab.control.cancel(cancel_at, lab.control.calls["C1"])
            lab.run(900)
            self.assertEqual(len(lab.names("dropped")), 1 if lab.names("canceled") else 2, cancel_at)
            self.assertIsNone(lab.road.cars["V1"].place, cancel_at)

    def test_a_car_that_cannot_be_redirected_yet_is_reported_and_not_offered(self):
        lab = Lab([person("C1", 10), person("C2", 100)], [taxi("V1")])
        lab.control.plan.resting_place = lambda *a: None
        resting, lab.control.paths.resting = lab.control.paths.resting, lambda *a: None
        lab.run(40)
        self.assertEqual(lab.control.trips["T0001"].phase, "APPROACH")
        bay = lab.control.trips["T0001"].bay
        lab.control.cancel(40, lab.control.calls["C1"])
        lab.run(300)
        self.assertEqual([n for _, _, n in lab.names("bay_blocked")], [bay])
        self.assertEqual(len(lab.names("driver_offered")), 1)
        lab.control.paths.resting = resting
        lab.run(900)
        self.assertEqual([n for _, _, n in lab.names("bay_cleared")], [bay])
        self.assertEqual([n for _, _, n in lab.names("dropped")], ["C2"])

    def test_drivers_refuse_three_times_then_the_hold_is_returned_once(self):
        lab = Lab([person("C1", 10)], [taxi(f"V{i}") for i in range(4)], driver_accept=0.0).run(120)
        self.assertEqual(lab.names("assigned"), [])
        self.assertEqual(lab.reasons("hold_released")[0], "DRIVER_REJECTED")
        first = lab.first("held")["trip_id"]
        self.assertEqual(sum(e["event_type"] == "bay_released" and e["trip_id"] == first for e in lab.ledger.events), 1)
        self.assertEqual(sum(e["event_type"] == "driver_rejected" and e["trip_id"] == first for e in lab.ledger.events), 3)
        self.assertEqual(lab.ledger.accounts.endings, {})

    def test_representative_refusal_is_neither_a_new_call_nor_a_cancellation(self):
        calls = [person("C1", 10, 1, pool_consent=True), person("C2", 10, 1, pool_consent=True, dest="w")]
        lab = Lab(calls, [taxi("V1"), taxi("V2")], rep_accept=0.0).run(600)
        self.assertIn("REP_REJECTED", lab.reasons("hold_released"))
        self.assertEqual(len(lab.names("requested")), 2)
        self.assertEqual(lab.names("canceled"), [])
        self.assertEqual(len(lab.names("dropped")), 2)  # 이후 각자 탑승

    def test_deadline_expires_only_unassigned_people(self):
        lab = Lab([person("C1", 10, wait_limit_s=70), person("C2", 10, wait_limit_s=70)], [taxi("V1")]).run(700)
        self.assertEqual([t for t, _, _ in lab.names("expired")], [70])
        self.assertEqual(len(lab.names("boarded")), 1)

    def test_acceptance_in_the_deadline_second_is_too_late(self):
        lab = Lab([person("C1", 10)], [taxi("V1")]).run(10)
        offer = next(iter(lab.control.offers.values()))
        offer.respond_s = 20
        lab.control.calls["C1"].limit_s = 20
        lab.run(40)
        self.assertEqual(lab.names("assigned"), [])
        self.assertEqual(lab.names("expired"), [(20, "expired", "C1")])

    def test_no_show_frees_the_taxi_and_the_bay(self):
        lab = Lab([person("C1", 10)], [taxi("V1")], no_show=1.0).run(900)
        self.assertEqual(len(lab.names("no_show")), 1)
        self.assertEqual(lab.names("canceled", "expired", "boarded"), [])
        self.assertEqual(len(lab.names("bay_left")), 1)
        self.assertEqual(lab.control.taxis["V1"].state, "IDLE")

    def test_closure_releases_the_trip_and_blocks_new_ones(self):
        lab = Lab([person("C1", 10, eligible_zones=["A"], exit_s=400, declared_ready_s=400)], [taxi("V1")],
                  closures=[dict(zone_id="A", from_s=60, until_s=300)]).run(299)  # fmt: skip
        self.assertEqual(lab.reasons("assignment_released"), ["ZONE_CLOSED"])
        self.assertEqual(sum(t >= 60 for t, *_ in lab.names("assigned")), 0)
        table = minutes.build(lab.ledger.events, CLOCK, BAYS, 240, dict(scenario_id="S", run_id="R", show_id="X", notices=[(0, "2026-12-24T13:00:00Z", 1)]))
        shut = [r for r in table if r["zone_id"] == "A" and r["bucket_at"] == CLOCK.at(120)][0]
        self.assertEqual([shut["free_bays"], shut["is_closed"], shut["waiting_people"]], [0, 1, 1])
        lab.run(900)
        self.assertEqual(len(lab.names("dropped")), 1)

    def test_a_car_that_vanishes_returns_its_waiting_party_once(self):
        lab = Lab([person("C1", 10, exit_s=230, declared_ready_s=100)], [taxi("V1"), taxi("V2")])
        lab.run(150)
        trip = lab.first("assigned")
        name = trip["taxi_id"]
        obs = lab.road.step()
        del lab.road.cars[name], obs.taxis[name]
        obs.arrived = (name,)
        lab.control.step(obs)
        self.assertEqual(lab.reasons("assignment_released"), ["VEHICLE_LOST"])
        lab.run(1200)
        self.assertEqual(len(lab.names("boarded")), 1)
        self.assertEqual(lab.control.taxis[name].state, "LOST")

    def test_cancellation_after_assignment_keeps_the_other_party(self):
        calls = [person("C1", 10, 2, pool_consent=True, walks=dict(A=300, B=300)), person("C2", 10, 1, pool_consent=True, dest="w", walks=dict(A=300, B=300))]
        lab = Lab(calls, [taxi("V1")]).run(100)
        self.assertEqual(len(lab.names("assigned")), 2)
        lab.control.cancel(100, lab.control.calls["C2"])
        lab.run(900)
        self.assertEqual([n for _, _, n in lab.names("boarded")], ["C1"])
        self.assertEqual([n for _, _, n in lab.names("canceled")], ["C2"])
        self.assertEqual(lab.ledger.accounts.endings, dict(canceled=1, boarded=2))


class FutureTest(unittest.TestCase):
    def test_changes_after_t_leave_everything_before_t_unchanged(self):
        calls = [person("C1", 10), person("C2", 200)]
        other = copy.deepcopy(calls)
        other[1].update(destination=dict(other[1]["destination"], edge="w"), headcount=3, request_s=230)
        other.append(person("C3", 240, zone="B"))
        a = Lab(calls, [taxi("V1"), taxi("V2")]).run(199)
        b = Lab(other, [taxi("V1"), taxi("V2")], closures=[dict(zone_id="B", from_s=250, until_s=300)]).run(199)
        self.assertEqual(a.ledger.events, b.ledger.events)
        self.assertEqual(a.road.log, b.road.log)

    def test_policies_never_see_hidden_traits(self):
        info = Lab([person("C1", 10)], [taxi("V1")]).run(10).control.calls["C1"].public()
        for name in ("exit_s", "no_show", "outside_s"):
            self.assertFalse(hasattr(info, name))


def forecaster(new, delay_ids=()):
    """A fixed zone forecast in the contract format, built from the current minute."""

    def predict(current, history, roads, as_of):
        from .forecast_lab import baseline

        rows = baseline.predict(current, history, [], as_of, entrances=[])
        for row in rows:
            for f in row["forecasts"]:
                f["new_request_people"] = new.get(row["zone_id"], 0)
        return rows

    return predict


class RecommendTest(unittest.TestCase):
    def lab(self, policy="P2", new=None, calls=(), **change):
        change = dict(dict(actual_end_offset_s=0), **change)
        return Lab(list(calls), [taxi(f"V{i}") for i in range(4)], policy, forecaster(new or dict(A=3)), **change)

    def test_empty_cars_move_before_the_first_call(self):
        lab = self.lab().run(1700)
        started = [t for t, _, _ in lab.names("recommended")]
        self.assertTrue(started and min(started) >= 1500)  # 1440초 예측은 1560초까지 유효하다
        self.assertEqual(lab.names("requested"), [])
        self.assertTrue(lab.names("staged"))
        self.assertEqual(lab.names("bay_reserved", "assigned", "boarded"), [])
        rows = minutes.build(lab.ledger.events, CLOCK, BAYS, 1680, dict(scenario_id="S", run_id="R", show_id="X", notices=[(0, "2026-12-24T13:00:00Z", 1)]))
        self.assertGreater(max(r["available_vehicles"] for r in rows if r["zone_id"] == "A"), 0)

    def test_ignoring_every_recommendation_equals_p1(self):
        calls = [person(f"C{i}", 1500 + 40 * i) for i in range(6)]
        a = self.lab("P1", calls=calls, recommend_accept=0.0).run(2400)
        b = self.lab("P2", calls=calls, recommend_accept=0.0).run(2400)
        self.assertEqual(a.road.log, b.road.log)
        self.assertTrue(b.names("recommended"))
        self.assertEqual(b.names("staged"), [])
        self.assertEqual(control.physical(a.ledger.events), control.physical(b.ledger.events))

    def test_a_staged_car_serves_a_later_call(self):
        lab = self.lab(calls=[person("C1", 1800)]).run(2400)
        self.assertEqual(len(lab.names("dropped")), 1)

    def test_a_forecast_older_than_120_seconds_starts_nothing(self):
        lab = self.lab(forecast_outages=[dict(from_s=1380, until_s=5000)]).run(1800)
        self.assertEqual(lab.names("recommended"), [])
        lab = self.lab(forecast_delay_s=120).run(1800)
        self.assertEqual(lab.names("recommended"), [])

    def test_a_result_is_used_only_after_it_arrived(self):
        lab = self.lab(forecast_delay_s=70, forecast_outages=[dict(from_s=0, until_s=1500)]).run(1700)
        self.assertEqual(min(t for t, _, _ in lab.names("recommended")), 1570)

    def test_dispatch_goes_on_without_any_forecast(self):
        lab = self.lab(calls=[person("C1", 1800)], forecast_outages=[dict(from_s=0, until_s=7200)]).run(2400)
        self.assertEqual(len(lab.names("dropped")), 1)

    def test_p3_without_a_model_is_refused(self):
        with self.assertRaises(policies.NotAvailable):
            Lab([], [], "P3")


if __name__ == "__main__":
    unittest.main()
