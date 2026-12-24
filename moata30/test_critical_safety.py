import contextlib
import gzip
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from . import live, live_safety as safety, live_traffic
from . import test_live_replay as fixture

STATISTICS = """<statistics>
<vehicles loaded="9" inserted="8"/>
<teleports total="{teleports}" jam="{teleports}" yield="0" wrongLane="0"/>
<safety collisions="{collisions}" emergencyStops="{stops}" emergencyBraking="{braking}"/>
</statistics>"""


def collision(t, a, b, kind="junction"):
    types = ["taxi" if v.startswith("taxi") else "background" for v in (a, b)]
    return (
        f'<collision time="{t:.2f}" type="{kind}" lane=":J_0_0" collider="{a}" victim="{b}" '
        f'colliderType="{types[0]}" victimType="{types[1]}"/>'
    )


def event(t, name, taxi=None, request=None, **extra):
    return dict(
        dict(t=t, event=name, taxi_id=taxi, request_id=request, trip_no=None, zone=None), **extra
    )


def contact(t, a, b):
    taxi = next((v for v in (a, b) if v.startswith("taxi")), None)
    return event(t, "collision", taxi, vehicles=[a, b])


def teleport(t, vehicle, request=None):
    taxi = vehicle if vehicle.startswith("taxi") else None
    return event(t, "teleport", taxi, request, vehicles=[vehicle])


# r1 clean. r2 forced before boarding. r3 forced on the trip. r4 forced, never boarded.
# r5 forced in the very second it boards (the engine logs the forced move first), not dropped.
# r6 waits without any taxi incident.
TRIPS = [
    event(0, "requested", request="r1"),
    event(0, "requested", request="r2"),
    event(0, "requested", request="r3"),
    event(0, "requested", request="r4"),
    event(0, "requested", request="r5"),
    event(0, "requested", request="r6"),
    event(50, "boarded", "taxi_1", "r1"),
    teleport(60, "taxi_2", "r2"),
    teleport(70, "taxi_2", "r2"),
    event(80, "boarded", "taxi_3", "r3"),
    teleport(90, "taxi_3", "r3"),
    teleport(100, "taxi_4", "r4"),
    event(110, "dropped", "taxi_1", "r1"),
    teleport(115, "taxi_1"),
    teleport(120, "bg_1"),
    teleport(300, "taxi_5", "r5"),
    event(300, "boarded", "taxi_5", "r5"),
    event(400, "boarded", "taxi_2", "r2"),
    event(480, "dropped", "taxi_3", "r3"),
    event(500, "dropped", "taxi_2", "r2"),
]


class Folder(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.meta = dict(settings=dict(step_s=1), fcd=dict(begin_s=100, end_s=120))

    def raw(self, rows=(), *, collisions=None, teleports=0, stops=0, braking=0):
        total = len(rows) if collisions is None else collisions
        (self.folder / "statistics.xml").write_text(
            STATISTICS.format(collisions=total, teleports=teleports, stops=stops, braking=braking)
        )
        (self.folder / "collisions.xml").write_text(f"<collisions>{''.join(rows)}</collisions>")

    def events(self, rows):
        (self.folder / "events.jsonl").write_text("\n".join(map(json.dumps, rows)))

    def analyse(self, metrics=None, **options):
        return safety.analyse(self.folder, self.meta, metrics or {}, **options)


class AccountTest(Folder):
    def test_intermittent_pair_is_one_raw_collision_and_many_contacts(self):
        self.raw([collision(99, "taxi_1", "bg_1"), collision(50, "bg_1", "bg_2", "side")])
        self.events([contact(t, "bg_1", "taxi_1") for t in (100, 105, 110)] + [contact(51, "bg_1", "bg_2")])
        got = self.analyse(dict(collisions=4, taxi_collisions=3))
        self.assertEqual(got["status"], "ok")
        self.assertEqual((got["collisions"], got["taxi_collisions"]), (2, 1))
        self.assertEqual(got["collisions_by_type"], dict(junction=1, side=1))
        self.assertEqual(
            {k: got["contacts"][k] for k in ("total", "taxi", "pairs", "repeated")},
            dict(total=4, taxi=3, pairs=2, repeated=2),
        )
        self.assertEqual(got["notes"], [])

    def test_braking_and_stops_are_separate(self):
        self.raw(stops=2, braking=18)
        self.events([event(5, "emergency_stop"), event(6, "emergency_stop")])
        got = self.analyse(dict(emergency_stops=2))
        self.assertEqual((got["emergency_braking"], got["emergency_stops"]), (18, 2))
        self.assertEqual(got["notes"], [])

    def test_window_aligns_the_sumo_step_with_the_recorded_clock(self):
        # SUMO step t is observed by the controller and the FCD at t + step.
        self.raw([collision(t, "bg_1", "bg_2") for t in (98, 99, 119, 120)])
        self.events([contact(t, "bg_1", "bg_2") for t in (99, 100, 120, 121)])
        window = self.analyse()["window"]
        self.assertEqual((window["start"], window["end"]), (100, 120))
        self.assertEqual((window["collisions"], window["contacts"]), (2, 2))
        self.assertEqual(self.analyse(window=(99, 100))["window"]["collisions"], 2)

    def test_unknown_step_leaves_the_window_count_unknown(self):
        self.raw([collision(110, "bg_1", "bg_2")])
        self.events([])
        self.meta["settings"] = {}
        got = self.analyse()
        self.assertEqual(got["collisions"], 1)
        self.assertIsNone(got["window"]["collisions"])

    def test_missing_files_are_unknown_not_zero(self):
        got = self.analyse(dict(collisions=7, taxi_collisions=1, teleports=3))
        self.assertEqual(got["status"], "unavailable")
        for key in ("collisions", "taxi_collisions", "emergency_braking", "emergency_stops", "teleports"):
            self.assertIsNone(got[key], key)
        self.assertEqual((got["contacts"]["total"], got["contacts"]["pairs"]), (7, None))
        self.assertIsNone(got["trips"])
        self.assertIsNone(got["window"]["collisions"])
        self.assertTrue(got["notes"])

    def test_saved_statistics_are_a_labelled_fallback(self):
        saved = dict(safety=dict(collisions="5", emergencyStops="0"), teleports=dict(total="0"))
        got = self.analyse(dict(sumo=saved))
        self.assertEqual((got["collisions"], got["status"]), (5, "partial"))
        self.assertIsNone(got["emergency_braking"])
        self.assertIsNone(got["taxi_collisions"])
        self.assertEqual(got["sources"]["collisions"], "metrics.json")

    def test_collision_file_alone_supplies_only_collisions(self):
        self.raw([collision(110, "bg_1", "taxi_2")])
        (self.folder / "statistics.xml").unlink()
        got = self.analyse()
        self.assertEqual((got["collisions"], got["taxi_collisions"]), (1, 1))
        self.assertEqual(got["sources"]["collisions"], "collisions.xml")
        self.assertIsNone(got["emergency_braking"])

    def test_mismatch_and_damaged_file_are_reported(self):
        self.raw([collision(110, "bg_1", "bg_2")], collisions=3)
        got = self.analyse()
        self.assertEqual((got["collisions"], got["status"]), (3, "partial"))
        self.assertTrue(any("3건" in n and "1건" in n for n in got["notes"]))
        (self.folder / "collisions.xml").write_text("<collisions>" + collision(110, "bg_1", "bg_2"))
        got = self.analyse()
        self.assertEqual(got["collisions"], 3)
        self.assertIsNone(got["taxi_collisions"])

    def test_overlay_is_authoritative_and_repeatable(self):
        self.raw([collision(110, "bg_1", "taxi_2")], braking=18)
        self.events([])
        old = dict(boarded=1, collisions=9, taxi_collisions=8, teleports=0, emergency_stops=0)
        first = safety.overlay(old, self.analyse(old))
        self.assertEqual((first["collisions"], first["taxi_collisions"], first["emergency_braking"]), (1, 1, 18))
        self.assertEqual(first["controller_incidents"]["collisions"], 9)
        self.assertEqual(old["collisions"], 9)
        self.assertEqual(safety.overlay(first, self.analyse(first)), first)


class TripTest(Folder):
    def trips(self, total=7, rows=TRIPS):
        self.raw(teleports=total)
        self.events(rows)
        return self.analyse()["trips"]

    def test_groups_keep_every_request(self):
        got = self.trips()
        self.assertEqual((got["requests"], got["affected_any"]), (6, 4))
        before = got["before_boarding"]
        self.assertEqual((before["denominator"], before["affected"], before["ratio"]), (6, 3, 0.5))
        self.assertEqual(before["with_teleport"], dict(total=3, completed=2, unfinished=1, median_s=350, p95_s=400))
        self.assertEqual(before["without_teleport"], dict(total=3, completed=2, unfinished=1, median_s=65, p95_s=80))
        riding = got["on_trip"]
        self.assertEqual((riding["denominator"], riding["affected"], riding["ratio"]), (4, 1, 0.25))
        self.assertEqual(riding["with_teleport"], dict(total=1, completed=1, unfinished=0, median_s=400, p95_s=400))
        self.assertEqual(riding["without_teleport"], dict(total=3, completed=2, unfinished=1, median_s=80, p95_s=100))
        self.assertEqual(got["empty_taxi_teleports"], 1)

    def test_each_affected_request_is_listed(self):
        rows = {r["request_id"]: r for r in self.trips()["affected"]}
        self.assertEqual(set(rows), {"r2", "r3", "r4", "r5"})
        self.assertEqual((rows["r2"]["before_boarding"], rows["r2"]["on_trip"]), (2, 0))
        self.assertEqual((rows["r5"]["before_boarding"], rows["r5"]["ride_s"]), (1, None))
        self.assertIsNone(rows["r4"]["wait_s"])

    def test_empty_groups_have_no_ratio_or_times(self):
        riding = self.trips(0, [event(0, "requested", request="r1")])["on_trip"]
        self.assertEqual((riding["denominator"], riding["ratio"]), (0, None))
        self.assertIsNone(riding["with_teleport"]["median_s"])

    def test_unrecorded_teleports_do_not_make_trips_clean(self):
        rows = [r for r in TRIPS if r["event"] != "teleport"]
        self.assertIsNone(self.trips(7, rows))
        partial = self.trips(9)
        self.assertFalse(partial["complete"])
        self.assertTrue(self.trips(7)["complete"])
        # No SUMO total and no recorded forced move leaves the question open.
        (self.folder / "statistics.xml").unlink()
        self.events(rows)
        self.assertIsNone(self.analyse()["trips"])
        self.assertIsNotNone(self.analyse(dict(teleports=0))["trips"])


class FinishTest(Folder):
    def test_finish_writes_and_prints_the_raw_values(self):
        self.raw([collision(110, "bg_1", "taxi_2")], teleports=7, braking=18)
        self.events(TRIPS)
        (self.folder / "sumo.log").write_text("Warning: x\n")
        wait = dict(median=1, p95=2)
        metrics = dict(
            boarded=4, released=6, dropped=3, reused_trips=1, partial=False, pickup_wait_s=wait,
            collisions=40, taxi_collisions=30, teleports=7, taxi_teleports=6, emergency_stops=0,
        )
        (self.folder / "metrics.json").write_text(json.dumps(metrics))
        (self.folder / "run.json").write_text(json.dumps(dict(self.meta, simulated=True)))
        out = io.StringIO()
        with mock.patch.object(live_traffic, "traffic_summary", return_value={}):
            with contextlib.redirect_stdout(out):
                live.finish(self.folder)
        got = json.loads((self.folder / "metrics.json").read_text())
        self.assertEqual((got["collisions"], got["emergency_braking"], got["emergency_stops"]), (1, 18, 0))
        self.assertEqual(got["controller_incidents"]["collisions"], 40)
        self.assertEqual(got["sumo"]["safety"]["collisions"], "1")
        self.assertEqual(got["safety"]["trips"]["before_boarding"]["affected"], 3)
        for text in ("SUMO 충돌 1건", "급제동 18건", "비상 정지 0건", "접촉 감지 40회"):
            self.assertIn(text, out.getvalue())


class ExportTest(unittest.TestCase):
    setUp = fixture.LiveReplayTest.setUp
    run_info = fixture.LiveReplayTest.run_info
    write = fixture.LiveReplayTest.write
    write_fcd = fixture.LiveReplayTest.write_fcd
    export = fixture.LiveReplayTest.export

    def test_old_run_is_reinterpreted_without_changing_its_folder(self):
        info = self.run_info()
        info["settings"]["step_s"] = 1
        self.write("run.json", info)
        self.write("metrics.json", dict(collisions=40, emergency_stops=0, teleports=0))
        rows = "".join(collision(t, "bg_1", "taxi_2") for t in (99, 110, 120))
        (self.run_folder / "collisions.xml").write_text(f"<collisions>{rows}</collisions>")
        (self.run_folder / "statistics.xml").write_text(
            STATISTICS.format(collisions=3, teleports=0, stops=0, braking=18)
        )
        before = {p.name: p.read_bytes() for p in self.run_folder.iterdir()}
        manifest = self.export()
        self.assertEqual({p.name: p.read_bytes() for p in self.run_folder.iterdir()}, before)
        self.assertEqual((manifest["metrics"]["collisions"], manifest["metrics"]["emergency_braking"]), (3, 18))
        self.assertEqual(manifest["safety"]["window"]["collisions"], 2)
        self.assertEqual(manifest["safety"]["contacts"]["total"], 40)
        self.assertNotIn("affected", manifest["safety"]["trips"])
        part = json.loads(gzip.decompress((self.output / manifest["files"]["metrics"]).read_bytes()))
        self.assertEqual(part["metrics"]["safety"]["trips"]["affected"], [])
        self.assertEqual(part["metrics"]["controller_incidents"]["collisions"], 40)

    def test_run_without_raw_files_says_unavailable(self):
        manifest = self.export()
        self.assertEqual(manifest["safety"]["status"], "unavailable")
        self.assertIsNone(manifest["safety"]["collisions"])
        self.assertEqual(manifest["safety"]["contacts"]["total"], 0)


if __name__ == "__main__":
    unittest.main()
