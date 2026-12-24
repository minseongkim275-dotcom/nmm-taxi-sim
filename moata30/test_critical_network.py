"""C1: small networks for each layout that left cars standing across other lanes."""

import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
from xml.etree import ElementTree as ET

from . import live_junctions as fix
from . import live_network as live

LOCATION = (
    '<location netOffset="-500000,0" convBoundary="0,0,1,1" origBoundary="0,0,1,1"'
    ' projParameter="+proj=utm +zone=52 +datum=WGS84 +units=m"/>'
)


def edge(name, a, b, *lanes, length=100, extra=""):
    """Lane shapes run from the kerb to the median."""
    body = "".join(
        f'<lane id="{name}_{i}" index="{i}" speed="10" length="{length}" shape="{shape}"/>'
        for i, shape in enumerate(lanes)
    )
    return f'<edge id="{name}" from="{a}" to="{b}" {extra}>{body}</edge>'


def link(a, b, i, j, turn="s", state="M", via="", extra=""):
    return (
        f'<connection from="{a}" to="{b}" fromLane="{i}" toLane="{j}" dir="{turn}"'
        f' state="{state}" via="{via}" {extra}/>'
    )


def junction(name, x, y, incoming, kind="priority", foes=()):
    rows = "".join(f'<request index="{i}" foes="{v}"/>' for i, v in enumerate(foes))
    return (
        f'<junction id="{name}" type="{kind}" x="{x}" y="{y}" incLanes="{incoming}">{rows}</junction>'
    )


def net(*parts):
    return ET.fromstring(f"<net>{LOCATION}{''.join(parts)}</net>")


def program(name, *phases):
    rows = "".join(f'<phase duration="{d}" state="{s}"/>' for d, s in phases)
    return f'<tlLogic id="{name}" type="static" programID="0" offset="0">{rows}</tlLogic>'


def ringed(kind="priority", signalled=True, west=5, side="traffic_light"):
    """Two one-way roads crossing at x. Stop lines w and s sit just before it, n after."""

    def stop(name):
        return f'tl="{name}" linkIndex="0"' if signalled else ""

    def clear(index):
        return "" if signalled else f'tl="x" linkIndex="{index}"'

    return net(
        edge("w0", "far", "w", "-100,0 -11,0"),
        edge("w1", "w", "x", "-9,0 -4,0", length=west),
        edge("e", "x", "east", "4,0 90,0"),
        edge("s0", "south", "s", "0,-100 0,-11"),
        edge("s1", "s", "x", "0,-9 0,-4", length=5),
        edge("n1", "x", "n", "0,4 0,9", length=5),
        edge("n2", "n", "north", "0,11 0,100"),
        junction("x", 0, 0, "w1_0 s1_0", kind),
        junction("w", -10, 0, "w0_0", side if signalled else "priority"),
        junction("s", 0, -10, "s0_0", "traffic_light" if signalled else "priority"),
        junction("n", 0, 10, "n1_0", "traffic_light" if signalled else "priority"),
        link("w0", "w1", 0, 0, extra=stop("w") if side == "traffic_light" else ""),
        link("s0", "s1", 0, 0, extra=stop("s")),
        link("n1", "n2", 0, 0, extra=stop("n")),
        link("w1", "e", 0, 0, state="m", extra=clear(0)),
        link("s1", "n1", 0, 0, extra=clear(1)),
    )


def ramp(onward=True):
    """A ramp r beside main road m, both heading east into o. North road t leaves left."""
    back = link("o", "t", 0, 0, "l") if onward else ""
    return net(
        edge("m", "a", "x", "-90,0 -9,0", "-90,3 -9,3", "-90,6 -9,6"),
        edge("r", "b", "x", "-90,-4 -9,-4"),
        edge("o", "x", "c", "9,0 90,0", "9,3 90,3"),
        edge("t", "x", "d", "0,12 0,90"),
        junction("x", 0, 0, "r_0 m_0 m_1 m_2"),
        link("r", "o", 0, 0, state="m"),
        link("r", "t", 0, 0, "l", "m", ":x_1_0"),
        link("m", "o", 0, 0),
        link("m", "o", 1, 1),
        link("m", "t", 2, 0, "l", "M", ":x_4_0"),
        back,
    )


def joined(root):
    """Give every turn the straight path between its two lane ends."""
    roads = fix.Roads(root)
    for c in roads.links:
        if roads.ends(c):
            c.set("path", " ".join(f"{x},{y}" for x, y in roads.ends(c)))
    return root


def exit_fork(gone=(), main=132, ramp_start="29542.59,31649.78", main_start="29539.04,31649.01"):
    """Junction 596500111 of the 30 km map: three lanes, the outer one also feeds a ramp."""
    turns = [("ramp", 0, 0, "R"), ("main", 0, 0, "s"), ("main", 1, 1, "s"), ("main", 2, 2, "s")]
    return joined(net(
        edge("i", "a", "x", "29591.91,31520.88 29553.26,31615.53",
             "29588.90,31519.79 29550.30,31614.31", "29585.90,31518.69 29547.34,31613.10"),
        edge("ramp", "x", "r", f"{ramp_start} 29533.92,31678.76", length=30),
        edge("main", "x", "m", f"{main_start} 29519.86,31694.64",
             "29536.09,31647.77 29517.01,31693.16", "29533.14,31646.53 29514.16,31691.68",
             length=main),
        junction("x", 29555.92, 31600.61, "i_0 i_1 i_2"),
        *(link("i", b, i, j, d) for b, i, j, d in turns if (b, i) not in gone),
    ))  # fmt: skip


def wide_fork(count, main, turns):
    """A road north with count lanes that splits into a ramp east and a wider main road."""
    wide = max(j for b, _, j in turns if b == "main") + 1
    return joined(net(
        edge("i", "a", "x", *(f"{-3.2 * i},-90 {-3.2 * i},-20" for i in range(count))),
        edge("ramp", "x", "r", "12,40 30,90", length=80),
        edge("main", "x", "m", *(f"{4 - 3.2 * j},40 {4 - 3.2 * j},90" for j in range(wide)),
             length=main),
        junction("x", 0, 0, " ".join(f"i_{i}" for i in range(count))),
        *(link("i", b, i, j) for b, i, j in turns),
    ))  # fmt: skip


class CoreTest(unittest.TestCase):
    def test_signals_around_an_open_crossing_move_to_the_crossing(self):
        nodes, plan = fix.plan(ringed(), ET.Element("connections"))
        self.assertEqual(plan["cores"], {"x": ["n", "s", "w"]})
        kinds = {n.get("id"): n.get("type") for n in nodes}
        self.assertEqual(kinds, dict(x="traffic_light", n="priority", s="priority", w="priority"))

    def test_other_crossings_keep_their_control(self):
        # Already signalled, or stop lines on one road only: no evidence of a crossing signal.
        for root in (ringed("traffic_light"), ringed(west=40), ringed(side="priority")):
            self.assertEqual(fix.signal_cores(fix.Roads(root)), {})

    def test_a_crossing_with_unsurveyed_roads_is_left_alone(self):
        root = ringed()
        root.find("junction[@id='x']").set("incLanes", "w1_0 s1_0 unseen_0")
        self.assertEqual(fix.signal_cores(fix.Roads(root)), {})

    def test_report_reflects_the_written_network(self):
        plan = fix.plan(ringed(), ET.Element("connections"))[1]
        self.assertFalse(fix.confirm(ringed(), plan)["signal_cores"][0]["applied"])
        built = ringed("traffic_light", signalled=False)
        self.assertTrue(fix.confirm(built, plan)["signal_cores"][0]["applied"])


class TurnTest(unittest.TestCase):
    def test_ramp_cannot_turn_left_across_the_main_road(self):
        actions = ET.Element("connections")
        _, plan = fix.plan(ramp(), actions)
        self.assertEqual([(a.tag, a.get("from"), a.get("to")) for a in actions], [("delete", "r", "t")])
        self.assertEqual(plan["weaving"][0]["link"], ["r", "t", "0", "0"])

    def test_ramp_turn_stays_when_it_is_the_only_way(self):
        self.assertEqual(fix.weaving_turns(fix.Roads(ramp(onward=False))), [])

    def test_side_road_right_turn_uses_only_lanes_it_does_not_share(self):
        def side(count, length=60):
            return net(
                edge("m", "a", "x", "-90,0 -9,0"),
                edge("s", "b", "x", "0,-90 0,-9"),
                edge("o", "x", "c", "9,0 90,0", "9,3 90,3", length=length),
                junction("x", 0, 0, "m_0 s_0"),
                link("m", "o", 0, 1),
                *(link("s", "o", 0, 1 - j, "r", "m") for j in range(count)),
            )

        rows = fix.shared_lanes(fix.Roads(side(2)))
        self.assertEqual([(c.get("from"), c.get("toLane")) for c in rows], [("s", "1")])
        # The only path, or no room to change lanes afterwards.
        self.assertEqual(fix.shared_lanes(fix.Roads(side(1))), [])
        self.assertEqual(fix.shared_lanes(fix.Roads(side(2, 20))), [])

    def test_u_turns_wait_at_the_stop_line_but_planned_edits_win(self):
        root = net(
            edge("i", "a", "x", "0,-90 0,-9", "-3,-90 -3,-9"),
            edge("o", "x", "a", "-9,-9 -9,-90"),
            link("i", "o", 0, 0, "t", "m", ":x_0_0"),
            link("i", "o", 1, 0, "t", "m", ":x_1_0"),
        )
        actions = ET.fromstring(
            '<connections><delete from="i" to="o" fromLane="1" toLane="0"/></connections>'
        )
        self.assertEqual(fix.stop_turnarounds(fix.Roads(root), actions), 1)
        self.assertEqual((actions[1].get("fromLane"), actions[1].get("contPos")), ("0", "0"))


class ForkTest(unittest.TestCase):
    def planned(self, root):
        actions = ET.Element("connections")
        nodes, plan = fix.plan(root, actions)
        # The outline of a fork is never edited, whatever the lanes do.
        self.assertEqual(len(nodes), 0)
        self.assertEqual({a.tag for a in actions} - {"delete"}, set())
        return [(a.get("to"), a.get("fromLane"), a.get("toLane")) for a in actions], plan

    def test_exit_lane_is_reserved_so_that_two_roads_do_not_share_a_path(self):
        deleted, plan = self.planned(exit_fork())
        self.assertEqual(deleted, [("main", "0", "0")])
        report = fix.confirm(exit_fork(gone={("main", 0)}), plan)
        row = report["long_forks"][0]
        self.assertTrue(row["applied"])
        self.assertEqual((row["conflicts_before"], row["conflicts_after"]), (1, 0))
        self.assertEqual(report["held_forks"], [])
        # The turn is still there, or the ramp was lost: neither counts as done.
        for gone in ((), {("main", 0), ("ramp", 0)}):
            self.assertFalse(fix.confirm(exit_fork(gone=gone), plan)["long_forks"][0]["applied"])

    def test_roads_crossing_outside_the_junction_are_a_failure(self):
        # Lane ends of the withdrawn map version 3, where ramp and main road cross afterwards.
        plan = self.planned(exit_fork())[1]
        built = exit_fork(gone={("main", 0)}, ramp_start="29555.42,31606.89",
                          main_start="29556.56,31607.36")  # fmt: skip
        row = fix.confirm(built, plan)["long_forks"][0]
        self.assertGreater(row["outside_after"], row["outside_before"])
        self.assertFalse(row["applied"])

    def test_short_receiving_road_keeps_all_lanes_and_the_risk_is_reported(self):
        # Junction 732440366: eight lanes of 24 m before the next stop line.
        turns = [("ramp", 0, 0), *(("main", j // 2, j) for j in range(8))]
        deleted, plan = self.planned(wide_fork(4, 24, turns))
        self.assertEqual(deleted, [])
        report = fix.confirm(wide_fork(4, 24, turns), plan)
        self.assertEqual(report["long_forks"], [])
        held = report["held_forks"][0]
        self.assertEqual((held["junction"], held["conflicts_after"]), ("x", 6))
        self.assertTrue(held["reason"])

    def test_two_lane_road_is_not_reduced_to_one_lane(self):
        turns = [("ramp", 0, 0), ("main", 0, 0), ("main", 1, 1)]
        deleted, plan = self.planned(wide_fork(2, 300, turns))
        self.assertEqual(deleted, [])
        self.assertEqual(plan["forks"]["x"]["conflicts_after"], 1)

    def test_widening_is_separated_even_if_the_exit_has_to_stay_shared(self):
        turns = [("ramp", 0, 0), *(("main", j // 2, j) for j in range(4))]
        deleted, plan = self.planned(wide_fork(2, 200, turns))
        self.assertEqual({(to, i) for to, i, _ in deleted}, {("main", "0"), ("main", "1")})
        row = plan["forks"]["x"]
        self.assertEqual((row["conflicts_before"], row["conflicts_after"]), (4, 1))

    def test_forks_without_verified_paths_or_room_to_change_lanes_stay(self):
        unknown = exit_fork()
        for c in unknown.findall("connection"):
            c.attrib.pop("path")
        short = exit_fork()
        for lane in short.findall("edge[@id='i']/lane"):
            lane.set("length", "30")
        for root in (unknown, short):
            deleted, plan = self.planned(root)
            self.assertEqual(deleted, [])
            self.assertTrue(plan["forks"]["x"]["reason"])

    def test_turns_removed_by_other_rules_are_not_counted_again(self):
        actions = ET.fromstring(
            '<connections><delete from="i" to="main" fromLane="0" toLane="0"/></connections>'
        )
        plan = fix.plan(exit_fork(), actions)[1]
        self.assertEqual((len(actions), plan["forks"]), (1, {}))


def crossing(*phases, foes=("10", "01")):
    return net(
        edge("w", "a", "x", "-90,0 -15,0"),
        edge("e", "x", "b", "15,0 90,0"),
        edge("s", "c", "x", "0,-90 0,-15"),
        edge("n", "x", "d", "0,15 0,90"),
        junction("x", 0, 0, "w_0 s_0", "traffic_light", foes),
        program("x", *phases),
        link("w", "e", 0, 0, via=":x_0_0", extra='tl="x" linkIndex="0"'),
        link("s", "n", 0, 0, via=":x_1_0", extra='tl="x" linkIndex="1"'),
    )


class SignalTest(unittest.TestCase):
    BASE = (42, "Gr"), (3, "yr"), (42, "rG"), (3, "ry")

    def timed(self, root):
        logic = root.find("tlLogic")
        report = fix.add_clearance(root, {"x": logic})
        return [(int(p.get("duration")), p.get("state")) for p in logic], report

    def test_crossing_greens_get_all_red_within_the_same_cycle(self):
        rows, report = self.timed(crossing(*self.BASE))
        # 30 m plus one car at 8 m/s takes 5 s, of which 3 s are yellow.
        self.assertEqual(
            rows, [(40, "Gr"), (3, "yr"), (2, "rr"), (40, "rG"), (3, "ry"), (2, "rr")]
        )
        self.assertEqual(
            report["changed"], [dict(tls="x", all_red_s=4, partial_green_s=0, cycle_s=90)]
        )

    def test_clearance_with_a_running_green_is_not_called_all_red(self):
        phases = (42, "GrG"), (3, "yrG"), (42, "rGG"), (3, "ryG")
        rows, report = self.timed(crossing(*phases, foes=("010", "001", "000")))
        self.assertEqual(rows[2], (2, "rrG"))
        self.assertEqual(
            report["changed"], [dict(tls="x", all_red_s=0, partial_green_s=4, cycle_s=90)]
        )

    def test_no_change_without_conflict_or_with_existing_all_red(self):
        rows, _ = self.timed(crossing(*self.BASE, foes=("00", "00")))
        self.assertEqual(rows, list(self.BASE))
        safe = (42, "Gr"), (3, "yr"), (2, "rr"), (40, "rG"), (3, "ry"), (2, "rr")
        self.assertEqual(self.timed(crossing(*safe))[0], list(safe))

    def test_short_greens_are_held_and_reported(self):
        short = (16, "Gr"), (3, "yr"), (16, "rG"), (3, "ry")
        rows, report = self.timed(crossing(*short))
        self.assertEqual(rows, list(short))
        self.assertEqual(report["held"][0]["tls"], "x")

    def test_new_controller_reaches_a_long_measured_cycle(self):
        phases = (33, "Gr"), (3, "yr"), (6, "Gr"), (3, "yr"), (33, "rG"), (3, "ry"), (6, "rG"), (3, "ry")
        root = crossing(*phases)
        sites, signals = [dict(id="7", lon=127, lat=37)], {"7": dict(cycle_s=170)}
        logic = root.find("tlLogic")
        self.assertIsNone(fix.official.retime(fix.deepcopy(logic.findall("phase")), 170))
        place = fix.official.xy(127, 37)
        with mock.patch.object(fix.official, "controllers", return_value=[(logic, place)]):
            self.assertEqual(fix.prime_cycles(root, set(), sites, signals), {})
            report = fix.prime_cycles(root, {"x"}, sites, signals)
        self.assertEqual(report["x"]["cycle_s"], 170)
        self.assertEqual(fix.official.retime(logic.findall("phase"), 170), report["x"]["via_s"])
        self.assertEqual(sum(int(p.get("duration")) for p in logic), 170)

    def test_programs_report_every_difference_from_the_converted_network(self):
        root = crossing(*self.BASE)
        with TemporaryDirectory() as folder:
            changed, _, _, timing = live.safe_programs(root, Path(folder), set())
        self.assertEqual(set(changed), {"x"})
        self.assertEqual(len(changed["x"].findall("phase")), 6)
        self.assertEqual(timing["clearance"]["changed"][0]["cycle_s"], 90)


# Jayang-ro and Achasan-ro as written in the 30 km map. a, b and c are the crossings
# cluster_11119040799_..., 11125621006 and 3997462819. up, west and down are the
# 0.2 m pockets 1199529105, 1199529102 and 1199529104 between them.
JAYANG_FOES = dict(
    a="1111100001111000 1111111011111000 0000011000000000 1000111000000011 1000111000000011 "
    "1000111000000011 0111111000000011 0111000000000010 0111000000000000 1111000001111110 "
    "1111000001111110 1111000001111011 0000111111000011 0000111111000011 0000111111000011 "
    "0000111000111011",
    b="11110 00001 00001 00001 00001",
    c="11110 00001 00001 00001 00001",
)
JAYANG_TURNS = dict(
    a="E0>W0 E1>S2 N0>O0 N0>up0 N1>up1 N2>up2 N3>W0 N3>S2 D0>S0 D0>O0 D1>O1 D2>up1 "
    "down0>S0 down1>S1 down2>S2 down3>O1",
    b="F0>west0 up0>T0 up1>T1 up2>T2 up2>west0",
    c="west0>V0 M0>down0 M1>down1 M2>down2 M3>down3",
)
JAYANG_ROADS = dict(  # from, to, length, lane ends nearest to the crossings
    E=("e", "a", 50, "74.38,54.53", "68.84,50.92"),
    N=("s", "a", 50, "71.26,36.68", "68.13,36.01", "65.01,35.34", "61.88,34.67"),
    D=("w", "a", 50, "40.66,39.52", "40.69,42.72", "40.72,45.92"),
    F=("f", "b", 50, "70.73,57.99"),
    M=("m", "c", 50, "44.35,62.65", "47.48,63.29", "50.61,63.94", "53.75,64.59"),
    W=("a", "w2", 50, "40.77,51.26"),
    S=("a", "s2", 50, "52.51,32.66", "55.64,33.33", "58.76,34.00"),
    O=("a", "e2", 50, "75.78,42.99", "75.40,46.17"),
    T=("b", "t", 50, "64.38,63.47", "61.21,63.02", "58.04,62.58"),
    V=("c", "v", 50, "39.56,56.88"),
    up=("a", "b", 0.2, "65.46,56.12", "62.31,55.57", "59.15,55.02"),
    west=("b", "c", 0.2, "57.35,57.03"),
    down=("c", "a", 0.2, "46.35,53.15", "49.49,53.77", "52.63,54.39", "55.77,55.01"),
)


def jayang(turns=JAYANG_TURNS):
    kinds, parts = {}, []
    for name, (a, b, length, *ends) in JAYANG_ROADS.items():
        shapes = [f"{p} {p}" for p in ends]
        parts.append(edge(name, a, b, *shapes, length=length))
        kinds[name] = b, [f"{name}_{i}" for i in range(len(ends))]
    for node, (x, y) in dict(a=(58, 47), b=(62, 57), c=(50, 56)).items():
        incoming = " ".join(v for b, rows in kinds.values() if b == node for v in rows)
        parts.append(junction(node, x, y, incoming, "traffic_light", JAYANG_FOES[node].split()))
        rows = turns[node].split()
        for i, row in enumerate(rows):
            (a, m), (b, n) = ((v[:-1], v[-1]) for v in row.split(">"))
            parts.append(link(a, b, m, n, via=f":{node}_{i}_0", extra=f'tl="{node}" linkIndex="{i}"'))
        n = len(rows)
        parts.append(program(node, (42, "G" * n), (3, "y" * n), (42, "G" * n), (3, "y" * n)))
    return joined(net(*parts))


class LinkedCoreTest(unittest.TestCase):
    """Crossings with a pocket shorter than a car between them must act as one."""

    def coordinate(self, root, measured=None):
        logics = {t.get("id"): t for t in root.findall("tlLogic")}
        return fix.coordinate_cores(root, logics, set("abc"), measured or {})

    def seconds(self, programs):
        return {
            name: [p.get("state") for p in logic for _ in range(int(p.get("duration")))]
            for name, logic in programs.items()
        }

    def test_measured_cycle_is_shared_without_crossing_greens(self):
        programs, report = self.coordinate(jayang(), {"a": 170})
        self.assertTrue(report[0]["applied"])
        self.assertEqual((report[0]["cycle_s"], report[0]["stages"]), (170, 4))
        self.assertTrue(report[0]["measured_kept"])
        self.assertEqual({p.get("offset") for p in programs.values()}, {"0"})
        states = self.seconds(programs)
        self.assertEqual({k: len(v) for k, v in states.items()}, dict(a=170, b=170, c=170))
        for name, rows in states.items():
            foes = JAYANG_FOES[name].split()
            for state in rows:
                lit = [i for i, v in enumerate(state) if v in "Ggy"]
                self.assertFalse([(i, j) for i in lit for j in lit if foes[i][-1 - j] == "1"])
            # Nobody waits for a green that never comes.
            self.assertTrue(all(any(row[i] == "G" for row in rows) for i in range(len(foes))))

    def test_no_car_enters_a_pocket_that_it_cannot_leave(self):
        states = self.seconds(self.coordinate(jayang(), {"a": 170})[0])
        index = {(n, t): i for n, rows in JAYANG_TURNS.items() for i, t in enumerate(rows.split())}
        after = {
            ("a", "N0>up0"): [("b", "up0>T0")],
            ("a", "N1>up1"): [("b", "up1>T1")],
            ("a", "N2>up2"): [("b", "up2>T2"), ("b", "up2>west0"), ("c", "west0>V0")],
            ("a", "D2>up1"): [("b", "up1>T1")],
            ("b", "F0>west0"): [("c", "west0>V0")],
            ("b", "up2>west0"): [("c", "west0>V0")],
            **{("c", f"M{i}>down{i}"): [("a", f"down{i}>{t}")]
               for i, t in enumerate(("S0", "S1", "S2", "O1"))},
        }  # fmt: skip
        for (node, turn), onward in after.items():
            for t, state in enumerate(states[node]):
                if state[index[node, turn]] == "r":
                    continue
                for other, way in onward:
                    # Pocket exits stay open while the last car is still on its way. Turns
                    # out of a pocket are themselves only used by cars already counted.
                    # The way from M is 10 m, the others are 13 to 24 m.
                    for later in range(3 if turn[0] == "M" else 4 if turn[0].isupper() else 1):
                        lamp = states[other][(t + later) % 170][index[other, way]]
                        self.assertIn(lamp, "G" if turn[0].isupper() else "Gy", (turn, way, t))

    def test_unmeasured_group_gets_enough_time_for_every_stage(self):
        programs, report = self.coordinate(jayang())
        row = report[0]
        self.assertGreaterEqual(row["cycle_s"], row["lost_s"] + 15 * row["stages"])
        self.assertEqual({len(v) for v in self.seconds(programs).values()}, {row["cycle_s"]})

    def test_pocket_without_an_exit_is_reported_and_left_alone(self):
        turns = dict(JAYANG_TURNS, c="V0>V0 M0>down0 M1>down1 M2>down2 M3>down3")
        programs, report = self.coordinate(jayang(turns))
        self.assertEqual(programs, {})
        self.assertFalse(report[0]["applied"])
        self.assertTrue(report[0]["reason"])

    def test_separate_crossings_are_not_linked(self):
        root = crossing(*SignalTest.BASE)
        self.assertEqual(self.coordinate(root), ({}, []))

    def test_network_programs_use_the_common_plan(self):
        root = jayang()
        with TemporaryDirectory() as folder:
            changed, _, _, timing = live.safe_programs(root, Path(folder), set("abc"))
        self.assertTrue(timing["coordinated_cores"][0]["applied"])
        self.assertEqual(len({len(v) for v in self.seconds(changed).values()}), 1)
        self.assertEqual(set(changed), set("abc"))
        self.assertEqual(timing["clearance"], dict(changed=[], held=[]))


class SurveyTest(unittest.TestCase):
    def test_survey_keeps_conflicts_only_for_signals_and_all_incoming_lanes(self):
        root = crossing(*SignalTest.BASE)
        root.append(ET.fromstring(junction("p", 5, 5, "w_0", foes=("1",))))
        inner = '<edge id=":x_0" function="internal"><lane id=":x_0_0" shape="-15,0 15,0"/></edge>'
        root.append(ET.fromstring(inner))
        # SUMO writes programs, then junctions, then links.
        order = dict(location=0, edge=1, tlLogic=2, junction=3, connection=4)
        root[:] = sorted(root, key=lambda e: order[e.tag])
        with TemporaryDirectory() as folder:
            path = Path(folder) / "n.net.xml.gz"
            with gzip.open(path, "wb") as f:
                f.write(ET.tostring(root))
            local = live.survey(path, (129, 0), 3000)
        kept = {j.get("id"): j for j in local.findall("junction")}
        self.assertEqual([r.get("foes") for r in kept["x"]], ["10", "01"])
        self.assertEqual(len(kept["p"]), 0)
        self.assertEqual(kept["x"].get("incLanes"), "w_0 s_0")
        # Turns carry the path that netconvert drew. Internal edges stay out of the tree.
        paths = [c.get("path") for c in local.findall("connection")]
        self.assertEqual(paths, ["-15,0 15,0", None])
        self.assertIsNone(local.find("edge[@id=':x_0']"))

    def test_cached_networks_without_the_fix_are_not_reused(self):
        """Caches from version 3 (before the C1 fix) and 4 (before its follow-up) stay unused."""

        def build(settings, source, info, key, folder):
            path = folder / "jamsil-live.net.xml.gz"
            path.write_bytes(f"network {key['live_version']}".encode())
            return dict(key=key, net_sha256=live.fingerprint(path))

        with TemporaryDirectory() as folder, mock.patch.multiple(
            live,
            LIVE=Path(folder) / "live",
            executable=mock.Mock(return_value="netconvert"),
            subprocess=mock.Mock(check_output=mock.Mock(return_value="netconvert 1\n")),
            map_key=mock.Mock(return_value=dict(radius_m=30000)),
            source_extract=mock.Mock(return_value=(Path("roads"), dict(osm_sha256="0"))),
            build=mock.Mock(side_effect=build),
        ):
            earlier = []
            for version in (3, 4):
                with mock.patch.object(live, "VERSION", version):
                    earlier.append(live.ensure_live_map({})[0])
                    # The planted cache is valid for its own version.
                    self.assertEqual(live.ensure_live_map({})[0], earlier[-1])
            self.assertEqual(live.build.call_count, 2)

            # Settings, extract and input files are the same. Only the version differs.
            path, data = live.ensure_live_map({})
            self.assertEqual(live.build.call_count, 3)
            self.assertNotIn(path, earlier)
            self.assertEqual(data["key"]["live_version"], live.VERSION)
            self.assertEqual(live.ensure_live_map({}), (path, data))
            self.assertEqual(live.build.call_count, 3)
            self.assertEqual([p.read_bytes() for p in earlier], [b"network 3", b"network 4"])


if __name__ == "__main__":
    unittest.main()
