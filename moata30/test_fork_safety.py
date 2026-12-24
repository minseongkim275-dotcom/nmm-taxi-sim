"""C1/W6: lane changes inside a fork that end on top of a car on a sibling path.

Coordinates are copied from map version 4 (b3e11166cf1b).
"""

import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET

from . import live_forks as forks
from . import live_junctions
from . import live_network as live
from .test_critical_network import edge, junction, link, net

# (road after the fork, from lane, to lane, internal lane, path)
YEONGDONG = [  # 596500205: 22 side collisions, 6 emergency brakings
    ("ramp", 0, 0, "0_0", "29467.16,31888.26 29461.12,31877.94 29453.94,31868.14 29442.84,31855.62"),
    ("main", 1, 2, "1_0", "29470.04,31886.86 29452.85,31850.48"),
    ("main", 1, 3, "1_1", "29470.04,31886.86 29466.20,31877.87 29460.52,31860.94 29455.78,31849.18"),
    ("main", 2, 4, "1_2", "29472.92,31885.46 29469.08,31876.48 29463.43,31859.61 29458.71,31847.89"),
    ("main", 2, 5, "1_3", "29472.92,31885.46 29469.54,31876.30 29465.93,31858.58 29461.63,31846.59"),
]
NAMBU = [  # 436830738: cars left lane 1 at 12 m/s beside a standing exit queue
    ("ramp", 0, 0, "0_0", "32038.38,28790.33 31980.06,28816.27"),
    ("main", 0, 0, "1_0", "32038.38,28790.33 31978.68,28813.01"),
    ("main", 1, 1, "1_1", "32037.06,28787.41 31977.55,28810.02"),
]
BAEKJE = [  # 9593148739: both collisions with taxis
    ("ramp", 0, 0, "0_0", "31522.13,30366.48 31522.45,30358.25 31521.17,30349.42 31516.98,30336.48"),
    ("main", 0, 0, "1_0", "31522.13,30366.48 31522.81,30359.71 31522.43,30345.83 31522.95,30336.08"),
    ("main", 0, 1, "1_1", "31522.13,30366.48 31526.10,30336.67"),
    ("main", 0, 2, "1_2", "31522.13,30366.48 31529.26,30337.27"),
    ("main", 1, 3, "1_3", "31525.28,30367.06 31532.41,30337.86"),
    ("main", 1, 4, "1_4", "31525.28,30367.06 31527.44,30360.57 31533.56,30347.92 31535.56,30338.46"),
]

SONGPA = [  # 732440366: 7 emergency brakings, eight lanes 24 m before a stop line
    ("ramp", 0, 0, "0_0", "33368.14,30556.72 33378.99,30533.57 33394.03,30499.72 33412.19,30452.54"),
    ("main", 0, 0, "1_0", "33368.14,30556.72 33388.37,30511.52 33402.44,30482.16 33418.13,30454.52"),
    ("main", 0, 1, "1_1", "33368.14,30556.72 33389.72,30512.39 33404.71,30483.62 33420.82,30456.25"),
    ("main", 1, 2, "1_2", "33371.01,30558.15 33392.49,30513.97 33407.43,30485.31 33423.51,30457.98"),
    ("main", 1, 3, "1_3", "33371.01,30558.15 33393.84,30514.84 33409.70,30486.77 33426.20,30459.71"),
    ("main", 2, 4, "1_4", "33373.87,30559.58 33396.61,30516.42 33412.42,30488.45 33428.89,30461.45"),
    ("main", 2, 5, "1_5", "33373.87,30559.58 33397.96,30517.28 33414.69,30489.91 33431.58,30463.18"),
    ("main", 3, 6, "1_6", "33376.73,30561.01 33400.74,30518.87 33417.40,30491.60 33434.27,30464.91"),
    ("main", 3, 7, "1_7", "33376.73,30561.01 33402.08,30519.73 33419.67,30493.06 33436.96,30466.64"),
]


def fork(rows, before=250, after=300, kind="priority", bans=(), extra=""):
    """One road i that splits at x. bans holds (from lane, to lane, side) of the road main."""
    shapes = {}
    for to, i, j, _, path in rows:
        (ax, ay), *_, (bx, by) = (tuple(map(float, p.split(","))) for p in path.split())
        dx, dy = (bx - ax) / 2, (by - ay) / 2  # The roads run on in the same direction.
        shapes["i", i] = f"{ax - dx},{ay - dy} {ax},{ay}"
        shapes[to, j] = f"{bx},{by} {bx + dx},{by + dy}"

    def road(name, a, b, length):
        lanes = {i: s for (n, i), s in shapes.items() if n == name}
        spare = next(iter(lanes.values()))
        size = range(max(lanes) + 1)
        return edge(name, a, b, *(lanes.get(i, spare) for i in size), length=length)

    def turn(to, i, j, via, path):
        sides = [s for a, b, s in bans if to == "main" and (a, b) == (i, j)]
        marks = " ".join(f'{s}="authority"' for s in sides)
        return link("i", to, i, j, via=f":x_{via}", extra=f'path="{path}" {marks}')

    count = 1 + max(r[1] for r in rows)
    x, y = rows[0][4].split()[0].split(",")
    return net(
        road("i", "a", "x", before),
        road("ramp", "x", "r", 200),
        road("main", "x", "m", after),
        junction("x", x, y," ".join(f"i_{i}" for i in range(count)), kind),
        *(turn(*r) for r in rows),
        extra,
    )


def planned(root, actions=None):
    actions = ET.Element("connections") if actions is None else actions
    plan = forks.plan(root, actions)
    bans = {
        (int(a.get("fromLane")), int(a.get("toLane")), side)
        for a in actions
        for side in forks.SIDES
        if a.get(side)
    }
    return bans, plan, actions


class PlanTest(unittest.TestCase):
    def test_no_car_enters_a_path_shared_with_another_approach_lane(self):
        # 1_2 -> 1_1 put cars exactly beside those queueing on 1_0 (pos 5.50 each).
        bans, _, _ = planned(fork(YEONGDONG))
        self.assertEqual(bans, {(2, 4, "changeRight"), (1, 3, "changeLeft")})

    def test_leaving_the_lane_next_to_an_exit_queue_stays_possible(self):
        bans, _, _ = planned(fork(NAMBU))
        self.assertEqual(bans, {(1, 1, "changeRight")})

    def test_changes_away_from_a_followed_sibling_stay_possible(self):
        bans, _, _ = planned(fork(BAEKJE))
        # 1_1 -> 1_2 moves away from 0_0 and 1_0, which the car already follows.
        self.assertNotIn((0, 1, "changeLeft"), bans)
        # The last pair only has each other. Neither change meets a third path.
        self.assertFalse({(1, 3, "changeLeft"), (1, 4, "changeRight")} & bans)
        self.assertLessEqual(
            {(0, 2, "changeLeft"), (1, 3, "changeRight"), (0, 2, "changeRight")}, bans
        )

    def test_long_widening_keeps_changes_between_lanes_of_one_approach_lane(self):
        bans, _, _ = planned(fork(SONGPA, before=183.77, after=24.06))
        # Pairs (0,1) (2,3) (4,5) (6,7) each come from one approach lane.
        between = {(j // 2, j, "changeLeft") for j in (1, 3, 5)}
        between |= {(j // 2, j, "changeRight") for j in (2, 4, 6)}
        # 1_1 -> 1_0 would close in on the exit path 0_0. 1_0 -> 1_1 leaves it.
        self.assertEqual(bans, between | {(0, 1, "changeRight")})

    def test_parallel_lanes_without_a_shared_path_are_not_touched(self):
        rows = [("ramp", 0, 0, *NAMBU[0][3:]), ("main", 1, 1, *NAMBU[2][3:])]
        bans, plan, actions = planned(fork(rows))
        self.assertEqual((bans, plan, len(actions)), (set(), {}, 0))

    def test_removed_turns_no_longer_justify_a_ban(self):
        actions = ET.Element("connections")
        ET.SubElement(actions, "delete", {"from": "i", "to": "main", "fromLane": "0", "toLane": "0"})
        self.assertEqual(planned(fork(NAMBU), actions)[0], set())

    def test_existing_edits_of_a_turn_are_extended_and_not_duplicated(self):
        actions = ET.Element("connections")
        keys = {"from": "i", "to": "main", "fromLane": "1", "toLane": "1"}
        ET.SubElement(actions, "connection", keys, contPos="0")
        bans, _, _ = planned(fork(NAMBU), actions)
        self.assertEqual(bans, {(1, 1, "changeRight")})
        self.assertEqual([a.attrib for a in actions],
                         [dict(keys, contPos="0", changeRight="authority")])  # fmt: skip

    def test_change_is_kept_where_the_roads_offer_no_other_place_for_it(self):
        bans, plan, _ = planned(fork(NAMBU, before=30, after=20))
        self.assertEqual(bans, set())
        _, held = forks.confirm(fork(NAMBU, before=30, after=20), plan)
        self.assertEqual((held[0]["junction"], held[0]["open_changes"]), ("x", 1))
        self.assertTrue(held[0]["reason"])
        # Room on either side of the fork is enough.
        self.assertTrue(planned(fork(NAMBU, before=30, after=60))[0])
        self.assertTrue(planned(fork(NAMBU, before=60, after=3))[0])

    def test_signals_merges_and_incomplete_junctions_are_left_alone(self):
        side = edge("j", "b", "x", "31990,28700 32030,28780")
        cut = fork(NAMBU)
        cut.find("junction").set("incLanes", "i_0 i_1 unknown_0")
        for root in (fork(NAMBU, kind="traffic_light"), fork(NAMBU, extra=side), cut):
            self.assertEqual(planned(root)[:2], (set(), {}))

    def test_approach_with_added_turns_is_reported_and_not_guessed(self):
        actions = ET.Element("connections")
        ET.SubElement(actions, "connection", {"from": "i", "to": "ramp", "fromLane": "1", "toLane": "0"})
        bans, plan, _ = planned(fork(NAMBU), actions)
        self.assertEqual(bans, set())
        self.assertTrue(forks.confirm(fork(NAMBU), plan)[1][0]["reason"])


class ReadbackTest(unittest.TestCase):
    def test_only_bans_written_to_the_network_count(self):
        bans, plan, _ = planned(fork(YEONGDONG))
        done, held = forks.confirm(fork(YEONGDONG, bans=bans), plan)
        self.assertEqual((held, len(done)), ([], 1))
        self.assertTrue(done[0]["applied"])
        self.assertEqual((done[0]["open_before"], done[0]["open_after"]), (2, 0))
        row = forks.confirm(fork(YEONGDONG, bans=list(bans)[:1]), plan)[0][0]
        self.assertEqual((row["applied"], row["open_after"]), (False, 1))

    def test_lost_turn_or_junction_is_a_failure(self):
        bans, plan, _ = planned(fork(NAMBU))
        self.assertFalse(forks.confirm(fork([NAMBU[0], NAMBU[2]], bans=bans), plan)[0][0]["applied"])
        self.assertFalse(forks.confirm(net(), plan)[0][0]["applied"])

    def test_a_value_that_still_lets_cars_change_is_not_a_ban(self):
        _, plan, _ = planned(fork(NAMBU))
        for value in ("all", "authority passenger"):
            root = fork(NAMBU)
            root.findall("connection")[2].set("changeRight", value)
            self.assertFalse(forks.confirm(root, plan)[0][0]["applied"])

    def test_survey_reads_the_ban_from_the_internal_lane(self):
        root = net(
            '<edge id=":x_1" function="internal"><lane id=":x_1_1" shape="-15,0 15,0"'
            ' changeRight="authority"/></edge>',
            edge("i", "a", "x", "-90,0 -15,0"),
            edge("main", "x", "m", "15,0 90,0"),
            link("i", "main", 0, 0, via=":x_1_1"),
        )
        with TemporaryDirectory() as folder:
            path = Path(folder) / "n.net.xml.gz"
            with gzip.open(path, "wb") as f:
                f.write(ET.tostring(root))
            found = live.survey(path, (129, 0), 3000).find("connection")
        self.assertEqual(found.get("path"), "-15,0 15,0")
        self.assertEqual(found.get("changeRight"), "authority")
        self.assertIsNone(found.get("changeLeft"))


class BuildTest(unittest.TestCase):
    def test_lane_assignment_and_bans_work_on_the_same_plan(self):
        # Version 4 keeps all turns here, so the ban is what separates the cars.
        root, actions = fork(NAMBU), ET.Element("connections")
        _, plan = live_junctions.plan(root, actions)
        self.assertEqual([a.tag for a in actions], [])
        self.assertTrue(plan["forks"]["x"]["reason"])
        self.assertEqual(planned(root, actions)[0], {(1, 1, "changeRight")})

    def test_older_networks_are_not_reused(self):
        self.assertGreaterEqual(live.VERSION, 5)
        self.assertIn(Path(forks.__file__), live.INPUTS)


if __name__ == "__main__":
    unittest.main()
