"""Conversion of a tiny concert run: parked positions, gaps, verdict and safe publication."""

import contextlib
import gzip
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from . import concert_replay as concert
from .build_map import fingerprint
from .test_live_replay import LAT, LON, NET, fcd

END = 20
MISSING = 12


def cab(pos, speed, x, y, parked):
    return (
        f'<vehicle id="cab" type="taxi" lane="A_0" pos="{pos}" speed="{speed}" x="{x}" y="{y}" '
        f'angle="90.00" state="service" trip="1"{parked}/>'
    )


def steps():
    """Parked until 15 s, 2.5 m further along than its lane position, except one lost second."""
    rows = []
    for t in range(1, END + 1):
        if t == MISSING:
            cars = []
        elif t <= 15:
            cars = [cab(40, 0, 1042.5, 996.8, ' parked="1"')]
        else:
            pos = 40 + 5 * (t - 15)
            cars = [cab(pos, 5, 1000 + pos, 1000, "")]
        rows.append((t, cars))
    return rows


class ConcertReplayTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.folder, self.output = self.root / "strict", self.root / "web"
        self.folder.mkdir()
        net = self.root / "net.xml.gz"
        net.write_bytes(gzip.compress(NET.encode()))
        gates = ["A", "A", "A", "A", "B"]
        self.write(
            "fleet.json",
            dict(
                taxis=[dict(taxi_id="cab")],
                requests=[dict(request_id=f"r{i}", request_s=2, gate=g) for i, g in enumerate(gates)],
            ),
        )
        places = dict(A=("A_0", 1040, 1000), B=("B_0", 1110, 1050), C=("C_0", 1050, 1050))
        self.write(
            "curb_edges.json",
            {
                z: dict(name=z, edge=z, lane=lane, start=30, end=50, x=x, y=y, slots=2)
                for z, (lane, x, y) in places.items()
            },
        )
        self.write(
            "metrics.json",
            dict(requests=5, released=5, boarded=1, dropped=1, end_s=END, seed=11),
        )
        trip = dict(taxi_id="cab", request_id="r0", trip_no=1, zone="A")
        none = dict(taxi_id=None, trip_no=None, zone=None)
        events = [
            dict(none, t=2, event="requested", request_id=f"r{i}", gate=g) for i, g in enumerate(gates)
        ]
        for t, name in (
            (2, "assigned"), (3, "approaching"), (4, "passenger_arrived"), (5, "at_curb"),
            (5, "boarded"), (15, "departed"), (19, "dropped"),
        ):  # fmt: skip
            events.append(dict(trip, t=t, event=name))
        (self.folder / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
        (self.folder / "fcd.xml.gz").write_bytes(gzip.compress(fcd(steps()).encode()))
        self.run_info = dict(
            run_id="concert5_x_strict", policy="live", stage="completed", simulated=True, partial=False,
            seed=11, end_s=END, experiment=dict(teleport_s=-1),
            settings=dict(
                center=dict(lon=LON, lat=LAT), radius_m=5000, step_s=1, warmup_s=2, end_s=END
            ),
            files={"fleet.json": fingerprint(self.folder / "fleet.json")},
            network=dict(net_sha256=fingerprint(net)), network_path=str(net),
            fcd=dict(off_network_samples=1),
        )  # fmt: skip
        self.write("run.json", self.run_info)

    def write(self, name, value):
        (self.folder / name).write_text(json.dumps(value))

    def summary(self, **changes):
        values = dict(
            run_id="concert5_x_strict", seed=11, end_s=END, status="abnormal",
            issues=[dict(code="not_boarded", count=4, text="탑승하지 못한 호출 4건")], warnings=[],
            safety=dict(teleports=0), missed_curbs=dict(count=1, rows=[]),
            stands=dict(A=dict(complete=True), B=dict(complete=False), C=dict(complete=False)),
            stalls=dict(taxi_confirmed=0, taxi_suspected=2, background_confirmed=None),
        )  # fmt: skip
        self.write("summary.json", dict(values, **changes))

    def publish(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return concert.publish(self.folder, self.output)

    def part(self, manifest, key):
        return json.loads(gzip.decompress((self.output / manifest["files"][key]).read_bytes()))

    def test_parked_runs_hold_the_recorded_place_and_stop_at_a_missing_second(self):
        manifest = self.publish()
        events = self.part(manifest, "events")
        pose = [1042.5, 996.8, 90, 0]
        self.assertEqual(
            events["parked"], dict(step=1, runs=dict(cab=[[1, 11, *pose], [13, 15, *pose]]))
        )
        self.assertEqual(events["net_sha256"], manifest["net_sha256"])
        records = manifest["concert"]["records"]
        self.assertEqual(
            records,
            dict(off_network_samples=1, gap_taxi_seconds=1, parked_samples=14, parked_runs=2),
        )
        self.assertEqual(manifest["counts"]["breaks"]["gap"], 1)

    def test_a_gap_across_a_chunk_boundary_is_counted_once(self):
        rows = [(t, [] if 8 <= t <= 13 else cars) for t, cars in steps()]
        (self.folder / "fcd.xml.gz").write_bytes(gzip.compress(fcd(rows).encode()))
        export, shared = concert.replay.export_replay, []

        def short_chunks(*args):
            manifest = export(*args, chunk_s=5)
            shared.append(manifest["counts"]["breaks"]["gap"])
            return manifest

        with mock.patch.object(concert.replay, "export_replay", short_chunks):
            manifest = self.publish()
        self.assertEqual(shared, [0])  # the shared converter does not see this one
        self.assertEqual(manifest["counts"]["breaks"]["gap"], 1)
        self.assertEqual(manifest["concert"]["records"]["gap_taxi_seconds"], 6)
        saved = json.loads((self.output / "manifest.json").read_text())
        self.assertEqual(saved["counts"]["breaks"]["gap"], 1)

    def test_log_shows_only_the_final_counts_and_keeps_the_safety_lines(self):
        self.write("run.json", dict(self.run_info, background_count=7))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            manifest = concert.publish(self.folder, self.output)
        breaks = manifest["counts"]["breaks"]
        lines = [line for line in out.getvalue().splitlines() if "끊긴 이동" in line]
        self.assertEqual(lines, [concert.counts_line(manifest)])
        self.assertIn(f"끊긴 이동 {sum(breaks.values())}건(그중 위치 공백 {breaks['gap']}건)", lines[0])
        self.assertIn("택시 1대", lines[0])
        self.assertIn("일반차 7대", lines[0])
        self.assertIn("[변환 4/4]", out.getvalue())
        self.assertIn("[안전]", out.getvalue())

    def test_a_failed_conversion_keeps_its_log_and_error(self):
        def broken(*args):
            print("[변환 1/4] 시작")
            raise ValueError("원래 오류")

        out = io.StringIO()
        with mock.patch.object(concert.replay, "export_replay", broken):
            with contextlib.redirect_stdout(out), self.assertRaisesRegex(ValueError, "원래 오류"):
                concert.publish(self.folder, self.output)
        self.assertIn("[변환 1/4] 시작", out.getvalue())
        self.assertEqual(list(self.output.iterdir()), [])

    def test_gaps_belong_to_each_taxi_whether_parked_or_driving(self):
        parked = concert.Parked()
        seen = dict(a=(1, 2, 5, 6, 9), b=(3, 4, 5), c=(1, 9))
        for t in range(1, 10):
            parked.step(t)
            for name, times in seen.items():
                if t in times:
                    parked.vehicle(dict(id=name, lane="l"))
                else:
                    parked.vehicle(dict(id=name, lane=""))  # not a recorded position
        # Before the first and after the last sample nothing is missing.
        self.assertEqual((parked.gaps, parked.gap_seconds), (3, 2 + 2 + 7))
        self.assertEqual(parked.runs, {})

    def test_manifest_has_exits_scenes_and_no_invented_verdict(self):
        manifest = self.publish()
        self.assertEqual(json.loads((self.output / "manifest.json").read_text()), manifest)
        info = manifest["concert"]
        self.assertEqual(info["exit_totals"], dict(A=4, B=1, C=0))
        self.assertEqual((info["scenes"]["peak"]["t"], info["scenes"]["peak"]["zone"]), (5, "A"))
        self.assertEqual(info["scenes"]["calls"], dict(t=2, calls=5))
        self.assertIsNone(info["quality"])

    def test_verdict_comes_from_the_summary_of_the_same_run(self):
        self.summary()
        quality = self.publish()["concert"]["quality"]
        self.assertEqual((quality["status"], quality["teleports"]), ("abnormal", 0))
        self.assertEqual((quality["missed_curbs"], quality["incomplete_stands"]), (1, ["B", "C"]))
        self.assertEqual((quality["taxi_stalls"], quality["background_deadlocks"]), (2, None))
        self.assertEqual(quality["issues"][0]["count"], 4)

    def test_wrong_sources_leave_the_published_recording_untouched(self):
        self.publish()
        before = (self.output / "manifest.json").read_bytes()
        names = sorted(p.name for p in self.output.iterdir())

        def refused():
            with self.assertRaises(ValueError):
                self.publish()
            self.assertEqual((self.output / "manifest.json").read_bytes(), before)
            self.assertEqual(sorted(p.name for p in self.output.iterdir()), names)

        for changes in (dict(run_id="other"), dict(status="failed")):
            self.summary(**changes)
            refused()
        (self.folder / "summary.json").unlink()
        settings = dict(self.run_info["settings"], radius_m=30000)
        for changes in (dict(stage="failed"), dict(partial=True), dict(settings=settings)):
            self.write("run.json", dict(self.run_info, **changes))
            refused()
        self.write("run.json", self.run_info)
        rows = steps()[:-1]  # the last second is missing
        (self.folder / "fcd.xml.gz").write_bytes(gzip.compress(fcd(rows).encode()))
        refused()

    def test_a_changed_pose_or_speed_starts_a_new_run(self):
        parked = concert.Parked()
        for t, x, speed in ((1, 5.0, 0), (2, 5.0, 0), (3, 6.0, 0), (4, 6.0, 0.08), (5, 6.0, 0.08)):
            parked.step(t)
            parked.vehicle(
                dict(id="a", lane="l", parked="1", x=str(x), y="0", angle="0", speed=str(speed))
            )
            parked.vehicle(dict(id="b", lane="l", x="1", y="1", angle="0", speed="3"))
        self.assertEqual(
            parked.runs,
            dict(a=[[1, 2, 5, 0, 0, 0], [3, 3, 6, 0, 0, 0], [4, 5, 6, 0, 0, 0.08]]),
        )
        self.assertEqual((parked.samples, parked.gaps), (5, 0))


if __name__ == "__main__":
    unittest.main()
