"""Person, bay and road accounting of the forecast lab. No SUMO."""

import copy
import json
import os
from pathlib import Path
import unittest

from .forecast_lab import adapters, contract, detectors, ledger, minutes, registry, targets

AB = Path(os.environ.get("MOATA_ROOT", Path.home() / "Documents/모아타")) / "배차시스템/moata-ab-v0.1"
CLOCK = contract.Clock("2026-12-24T12:30:00Z")
BAYS = {"A": ("A-1", "A-2"), "B": ("B-1", "B-2"), "C": ("C-1", "C-2")}
META = dict(scenario_id="S", run_id="R", show_id="SHOW")


def book(**kw):
    return ledger.Ledger("R", "E", "SHOW", CLOCK, BAYS, **kw)


def call(b, t, name, people=1, zone="B"):
    b.add(t, "requested", name, headcount=people, preferred_zone_id=zone, wait_limit_s=t + 900)


def rows(b, end):
    index = minutes.build(b.events, CLOCK, BAYS, end, dict(META, notices=[(0, "2026-12-24T13:00:00Z", 100)]))
    return {(r["zone_id"], CLOCK.sim(r["bucket_at"])): r for r in index}


class BoundaryTest(unittest.TestCase):
    def test_each_event_is_counted_in_exactly_one_minute(self):
        b = book()
        for i, t in enumerate((1, 59, 60, 61)):
            call(b, t, f"C{i}")
        got = rows(b, 120)
        self.assertEqual([got["B", 60]["new_people"], got["B", 120]["new_people"]], [3, 1])
        self.assertEqual(got["B", 60]["waiting_people"], 3)
        self.assertNotIn(("B", 0), got)

    def test_boarding_at_600_belongs_to_the_minute_ending_at_600(self):
        b = book()
        call(b, 303, "C5", zone="A")
        b.add(305, "assigned", "C5", zone_id="A", trip_id="T")
        b.add(600, "boarded", "C5", trip_id="T")
        got = rows(b, 660)
        self.assertEqual([got["A", 600]["boarded_people"], got["A", 660]["boarded_people"]], [1, 0])
        self.assertEqual(got["A", 600]["waiting_people"], 0)

    def test_new_target_uses_left_open_right_closed_windows(self):
        b = book()
        for i, t in enumerate((900, 901, 1200, 1201)):
            call(b, t, f"C{i}")
        table = minutes.build(b.events, CLOCK, BAYS, 1560, dict(META, notices=[(0, "2026-12-24T13:00:00Z", None)]))
        got = targets.zone_target(table, "B", CLOCK.at(900))
        self.assertEqual([got["y_new_people_5m"], got["y_new_people_10m"]], [2, 3])

    def test_travel_cohort_includes_u_and_excludes_u_plus_60(self):
        def trip(at, seconds, name):
            return dict(entrance_id="B-IN-1", vehicle_id=name, entered_at=CLOCK.at(at), exited_at=CLOCK.at(at + seconds))

        table = [trip(1200, 70, "a"), trip(1259, 80, "b"), trip(1260, 500, "c"), trip(1199, 500, "d")]
        self.assertEqual(targets.travel_label(table, "B-IN-1", CLOCK.at(1200))["value"], 75)


class PeopleTest(unittest.TestCase):
    def setUp(self):
        self.b = book()
        call(self.b, 10, "C-1042", 2)
        call(self.b, 20, "C-1043", 1)

    def row(self, t, zone="B"):
        return rows(self.b, t)[zone, t]

    def pick(self, row):
        return [row[k] for k in ("new_people", "unassigned_people", "provisional_people",
                                 "assigned_not_boarded_people", "waiting_people", "boarded_people")]  # fmt: skip

    def test_three_people_stay_three_through_hold_confirmation_and_boarding(self):
        b = self.b
        self.assertEqual(self.pick(self.row(60)), [3, 3, 0, 0, 3, 0])
        for name in ("C-1042", "C-1043"):
            b.add(70, "held", name, hold_id="H")
        self.assertEqual(self.pick(self.row(120)), [0, 3, 3, 0, 3, 0])
        for name in ("C-1042", "C-1043"):
            b.add(130, "assigned", name, zone_id="B", trip_id="T")
        self.assertEqual(self.pick(self.row(180)), [0, 0, 0, 3, 3, 0])
        b.add(200, "boarded", "C-1042", trip_id="T")
        self.assertEqual(self.pick(self.row(240)), [0, 0, 0, 1, 1, 2])
        b.add(250, "boarded", "C-1043", trip_id="T")
        self.assertEqual(self.pick(self.row(300)), [0, 0, 0, 0, 0, 1])

    def test_assignment_to_another_zone_moves_people_and_release_returns_them(self):
        b = self.b
        for name in ("C-1042", "C-1043"):
            b.add(70, "assigned", name, zone_id="A", trip_id="T")
        self.assertEqual([self.row(120, z)["waiting_people"] for z in "AB"], [3, 0])
        b.add(130, "assignment_released", "C-1043", reason="VEHICLE_FAILURE")
        self.assertEqual([self.row(180, z)["waiting_people"] for z in "AB"], [2, 1])
        self.assertEqual(sum(self.row(180, z)["new_people"] for z in "ABC"), 0)

    def test_every_ending_has_its_own_reason_and_happens_once(self):
        b = self.b
        call(b, 30, "C3")
        call(b, 31, "C4")
        b.add(40, "canceled", "C-1042")
        b.add(41, "expired", "C-1043")
        b.add(42, "assigned", "C3", zone_id="B", trip_id="T")
        b.add(43, "no_show", "C3")
        b.add(44, "held", "C4", hold_id="H")
        b.add(45, "hold_released", "C4", reason="DRIVER_REJECTED")
        got = self.row(60)
        self.assertEqual([got["canceled_people"], got["expired_people"], got["waiting_people"]], [2, 1, 1])
        with self.assertRaises(ledger.LedgerError):
            b.add(46, "canceled", "C-1042")
        with self.assertRaises(ledger.LedgerError):
            b.add(47, "boarded", "C-1043", trip_id="T")
        self.assertEqual(b.accounts.endings["no_show"], 1)

    def test_a_rejected_event_leaves_no_trace(self):
        before = len(self.b.events)
        with self.assertRaises(ledger.LedgerError):
            self.b.add(50, "boarded", "C-1042", trip_id="T")
        self.assertEqual(len(self.b.events), before)
        with self.assertRaises(ledger.LedgerError):
            self.b.add(19, "canceled", "C-1042")  # 시간 역행

    def test_balance_holds_every_minute(self):
        b = self.b
        b.add(70, "assigned", "C-1042", zone_id="A", trip_id="T")
        b.add(130, "assignment_released", "C-1042", reason="X")
        b.add(140, "canceled", "C-1042")
        self.assertEqual(minutes.balance_errors(b.events, CLOCK, BAYS, 300), [])

    def test_events_known_later_do_not_change_earlier_input(self):
        b = self.b
        b.add(70, "requested", "LATE", headcount=1, preferred_zone_id="B", wait_limit_s=900, available_s=130)
        meta = dict(META, notices=[(0, "2026-12-24T13:00:00Z", 100)])
        known = minutes.build(b.events, CLOCK, BAYS, 180, meta, known=True)
        fact = minutes.build(b.events, CLOCK, BAYS, 180, meta)
        pick = lambda table, k: [r[k] for r in table if r["zone_id"] == "B"]
        self.assertEqual(pick(fact, "new_people"), [3, 1, 0])
        # 늦게 안 접수는 다음 분의 신규로 옮기지 않고, 안 뒤의 미탑승에만 들어간다.
        self.assertEqual(pick(known, "new_people"), [3, 0, 0])
        self.assertEqual(pick(known, "waiting_people"), [3, 3, 4])


class BayTest(unittest.TestCase):
    def free(self, b, t, zone="B"):
        return rows(b, t)[zone, t]["free_bays"]

    def test_union_of_occupied_and_reserved_is_subtracted_once(self):
        b = book()
        b.add(10, "bay_reserved", "B-1", trip_id="T1", from_s=10, until_s=100)
        b.add(20, "bay_occupied", "B-1", trip_id="T1")
        b.add(30, "bay_reserved", "B-1", trip_id="T2", from_s=40, until_s=200)
        self.assertEqual(self.free(b, 60), 1)

    def test_future_reservations_do_not_use_the_bay_yet(self):
        b = book()
        b.add(10, "bay_reserved", "B-1", trip_id="T1", from_s=61, until_s=100)
        self.assertEqual(self.free(b, 60), 2)

    def test_release_happens_once_and_after_departure_the_bay_is_free(self):
        b = book()
        b.add(10, "bay_reserved", "B-1", trip_id="T1", from_s=10, until_s=100)
        b.add(20, "bay_occupied", "B-1", trip_id="T1")
        b.add(50, "bay_left", "B-1", trip_id="T1")
        self.assertEqual(self.free(b, 60), 2)
        with self.assertRaises(ledger.LedgerError):
            b.add(61, "bay_released", "B-1", trip_id="T1", reason="AGAIN")

    def test_closure_leaves_no_free_bay_but_keeps_the_parked_car(self):
        b = book()
        b.add(20, "bay_occupied", "B-1", trip_id="T1")
        b.add(30, "zone_closed", "B")
        got = rows(b, 60)["B", 60]
        self.assertEqual([got["free_bays"], got["occupied_bays"], got["is_closed"]], [0, 1, 1])

    def test_vehicle_counts_use_confirmed_states_only(self):
        b = book()
        b.add(5, "vehicle", "V1", state="AVAILABLE", zone_id="B")
        b.add(6, "vehicle", "V2", state="INBOUND", zone_id="B")
        b.add(7, "vehicle", "V3", state="RETURNING", zone_id=None)
        got = rows(b, 60)["B", 60]
        self.assertEqual([got["available_vehicles"], got["inbound_vehicles"]], [1, 1])
        b.add(61, "vehicle", "V2", state="AT_BAY", zone_id="B")
        self.assertEqual(rows(b, 120)["B", 120]["inbound_vehicles"], 0)


class PassageTest(unittest.TestCase):
    def setUp(self):
        self.p = detectors.PassageBook(
            {"B-IN-1": dict(zone_id="B", allowed_edges=["up", "curb"])}
        )

    def rows(self):
        return self.p.table(CLOCK)

    def test_a_car_leaving_one_second_later_is_still_inside(self):
        self.p.hit("B-IN-1", "in", "v", 590.2)
        self.p.hit("B-IN-1", "out", "v", 600.4)
        now = targets.road_inputs(self.rows(), "B-IN-1", CLOCK.at(600))
        self.assertEqual([now["entering_vehicle_count"], now["observed_travel_seconds"]], [1, None])
        self.assertEqual(targets.road_inputs(self.rows(), "B-IN-1", CLOCK.at(660))["observed_travel_seconds"], 10)

    def test_repeated_reports_and_lane_changes_open_one_passage(self):
        self.p.hit("B-IN-1", "in", "v", 100.5)
        self.p.hit("B-IN-1", "in", "v", 100.5)
        self.p.hit("B-IN-1", "in", "v", 101.2)  # 옆 차로 검지선
        self.p.hit("B-IN-1", "out", "v", 150.0)
        self.p.hit("B-IN-1", "out", "v", 150.3)
        self.p.hit("B-IN-1", "in", "v", 900.0)  # 정상 재진입
        table = self.rows()
        self.assertEqual([r["traversal_no"] for r in table], [1, 2])
        self.assertEqual([r["outcome"] for r in table], ["COMPLETED", "RIGHT_CENSORED"])

    def test_reasons_are_distinguished(self):
        for name in "abc":
            self.p.hit("B-IN-1", "in", name, 1200)
        self.p.seen("a", "side", 1210)
        self.p.gone("b", 1220, "TELEPORT")
        self.p.hit("B-IN-1", "out", "c", 1270)
        self.p.hit("B-IN-1", "out", "x", 1271)
        table = self.rows()
        self.assertEqual([r["outcome"] for r in table], ["DIVERTED", "TELEPORT", "COMPLETED"])
        self.assertEqual(self.p.exit_only, {"B-IN-1": 1})
        self.assertEqual(targets.road_inputs(table, "B-IN-1", CLOCK.at(1215))["entering_vehicle_count"], 2)
        label = targets.travel_label(table, "B-IN-1", CLOCK.at(1200))
        self.assertEqual([label["value"], label["reason"], label["n_entered"], label["n_completed"]], [None, "DIVERTED", 3, 1])
        self.assertEqual(targets.travel_label(table, "B-IN-1", CLOCK.at(1500))["reason"], "NO_ENTRANTS")
        self.assertEqual(targets.travel_label(table, "B-IN-1", CLOCK.at(1200), sensor=False)["reason"], "SENSOR_GAP")

    def test_one_incomplete_car_blanks_the_whole_target(self):
        self.p.hit("B-IN-1", "in", "a", 1200)
        self.p.hit("B-IN-1", "in", "b", 1201)
        self.p.hit("B-IN-1", "out", "a", 1270)
        self.assertEqual(targets.travel_label(self.rows(), "B-IN-1", CLOCK.at(1200))["reason"], "RIGHT_CENSORED")
        self.p.hit("B-IN-1", "out", "b", 1281)
        self.assertEqual(targets.travel_label(self.rows(), "B-IN-1", CLOCK.at(1200))["value"], 75)


class RegistryTest(unittest.TestCase):
    def test_bays_that_do_not_exist_are_refused_and_never_replaced(self):
        self.assertEqual(registry.resolve_bay("POINT-01", "B-2"), "B-2")
        with self.assertRaises(registry.UnmappedBay) as caught:
            registry.resolve_bay("POINT-01", "B-3")
        self.assertEqual(caught.exception.code, "UNMAPPED_BAY")

    def test_entrances_lie_on_the_verified_network(self):
        net = registry.NET
        if not net.is_file():
            self.skipTest("5km 도로망 없음")
        found = registry.verify(net)
        self.assertEqual(sorted(found["entrances"]), ["A-IN-1", "B-IN-1", "B-IN-2", "C-IN-1"])
        self.assertTrue(all(e["distance_m"] > 50 for e in found["entrances"].values()))
        self.assertEqual([len(z["bays"]) for z in found["zones"].values()], [2, 2, 2])


@unittest.skipUnless(AB.is_dir(), "01 A↔B 예시가 없는 컴퓨터")
class SelectionTest(unittest.TestCase):
    def case(self, name):
        read = lambda p: json.loads((AB / p).read_text(encoding="utf-8"))
        state = read(f"dispatch/{name}/state.json")
        folder = f"matches/{state['match_case']}"
        return read(f"{folder}/request.json"), read(f"{folder}/result.json"), state

    def test_all_fifteen_cases(self):
        want = {p.parent.name: json.loads(p.read_text()) for p in AB.glob("dispatch/*/selection.json")}
        self.assertEqual(len(want), 15)
        # 02 설계 3.2의 동점 규칙은 J18에서 K8을 고른다. 예시 파일의 K7도 유효한 선택이다.
        want["overlap"]["selected"] = [dict(candidate_id="K8", vehicle_id="V2", bay_id="A-2")]
        for name, answer in want.items():
            with self.subTest(name):
                self.assertEqual(adapters.select(*self.case(name))[0], answer)

    def test_both_points_open_prefers_k7(self):
        request, result, state = self.case("point_1_only")
        for bay in state["bays"]:
            bay["available"] = True
        got = adapters.select(request, result, state)[0]["selected"]
        self.assertEqual(got, [dict(candidate_id="K7", vehicle_id="V1", bay_id="B-3")])

    def test_two_bay_map_refuses_b3_without_changing_demand(self):
        request, result, state = self.case("normal")
        before = copy.deepcopy(result)
        selection, notes = adapters.select(request, result, state, known_bays=registry.bay_ids())
        self.assertEqual(selection["action"], "RESELECT_RESOURCE")
        self.assertIn(dict(bay_id="B-3", reason="UNMAPPED_BAY"), notes)
        self.assertEqual(result, before)

    def test_quote_gate_is_independent_of_forecasts(self):
        quote = dict(valid_until="2026-12-24T13:06:00Z", parties=[
            dict(call_id="C-1042", solo_estimate_krw=24000, pooled_estimate_krw=15000),
            dict(call_id="C-1043", solo_estimate_krw=18000, pooled_estimate_krw=10000),
        ])  # fmt: skip
        self.assertIsNone(adapters.quote_problem(quote, "2026-12-24T13:05:59Z"))
        self.assertEqual(adapters.quote_problem(quote, "2026-12-24T13:06:00Z"), "QUOTE_EXPIRED")
        self.assertEqual(adapters.quote_problem(None, "2026-12-24T13:05:00Z"), "QUOTE_MISSING")
        quote["parties"][1]["pooled_estimate_krw"] = 18000
        self.assertEqual(adapters.quote_problem(quote, "2026-12-24T13:05:00Z"), "NOT_CHEAPER")


if __name__ == "__main__":
    unittest.main()
