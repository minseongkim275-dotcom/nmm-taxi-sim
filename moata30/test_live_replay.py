import contextlib
import gzip
import io
import json
from pathlib import Path
import tempfile
import unittest

from .build_map import fingerprint
from . import live_replay as replay

LAT, LON = 37.515889, 127.07275
PROJ = f"+proj=tmerc +lat_0={LAT} +lon_0={LON} +k=1 +x_0=0 +y_0=0 +ellps=WGS84 +units=m"

# Lane A (two lanes) turns through :J into B. C is parallel to A and not connected.
NET = f"""<net version="1.20">
<location netOffset="1000.00,1000.00" projParameter="{PROJ}"/>
<edge id=":J_0" function="internal"><lane id=":J_0_0" index="0" speed="10" length="10" shape="1100,1000 1107,1003 1110,1010"/></edge>
<edge id="A" from="I" to="J" type="highway.primary" name="올림픽로">
<lane id="A_0" index="0" speed="14" length="100" shape="1000,1000 1100,1000"/>
<lane id="A_1" index="1" speed="14" length="100" shape="1000,1003.2 1100,1003.2"/></edge>
<edge id="B" from="J" to="K" type="highway.residential"><lane id="B_0" index="0" speed="14" length="100" shape="1110,1010 1110,1110"/></edge>
<edge id="C" from="I" to="J" type="highway.residential"><lane id="C_0" index="0" speed="14" length="100" shape="1000,1050 1100,1050"/></edge>
<edge id="far" from="X" to="Y" type="highway.residential"><lane id="far_0" index="0" speed="14" length="100" shape="9000,9000 9100,9000"/></edge>
<junction id="J" type="priority" x="1105" y="1005" shape="1100,998 1112,998 1112,1010"/>
<connection from="A" to="B" fromLane="0" toLane="0" via=":J_0_0" dir="l"/>
<connection from=":J_0" to="B" fromLane="0" toLane="0" dir="l"/>
</net>"""


def car(name, lane, pos, speed, x, y, kind="background"):
    return (
        f'<vehicle id="{name}" type="{kind}" lane="{lane}" pos="{pos}" speed="{speed}" '
        f'x="{x}" y="{y}" angle="90"/>'
    )


def fcd(steps):
    rows = [f'<timestep time="{t:.2f}">{"".join(cars)}</timestep>' for t, cars in steps]
    return "<fcd-export>" + "\n".join(rows) + "</fcd-export>"


def default_steps():
    """0-3 s: turn; from 4 s: standstill. The jumper leaps onto an unlinked road."""
    steps = []
    for t in range(0, 21):
        cars = []
        if t < 4:
            pos = 85 + 10 * t
            if pos < 100:
                cars.append(car("turn", "A_1" if t == 0 else "A_0", pos, 10, 1000 + pos, 1000))
            else:
                cars.append(car("turn", "B_0", pos - 104, 10, 1110, 1010 + pos - 104))
        else:
            cars.append(car("turn", "B_0", 25, 0, 1110, 1035))
        cars.append(car("jump", "A_0", 10, 5, 1010, 1000) if t < 5 else car("jump", "C_0", 12, 5, 1012, 1050))
        if t != 8:
            cars.append(car("cab", "A_0", 40, 0, 1040, 996, "taxi"))
        steps.append((100 + t, cars))
    return steps


class LiveReplayTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.net = self.root / "net.xml.gz"
        self.net.write_bytes(gzip.compress(NET.encode()))
        self.run_folder = self.root / "run"
        self.run_folder.mkdir()
        self.output = self.root / "live"
        self.write("run.json", self.run_info())
        curb = dict(name="시험", edge="A", lane="A_0", start=30, end=50, x=1040, y=1000, slots=2)
        self.write("curb_edges.json", {"A": curb})
        self.write("metrics.json", dict(collisions=0, bad=float("nan"), traffic=dict(sites=[1], available=False)))
        events = [
            dict(t=90, event="requested", taxi_id=None, request_id="r1", trip_no=None, zone=None),
            dict(t=95, event="assigned", taxi_id="cab", request_id="r1", trip_no=1, zone="A", candidates=[
                dict(zone="A", taxi_id="x", walk_s=120, board_s=140, eta_s=9, rejected=None),
                dict(zone="A", taxi_id="cab", walk_s=120, board_s=130, eta_s=5, rejected=None),
                dict(zone="B", taxi_id="cab", walk_s=300, rejected="turning"),
            ]),
            dict(t=130, event="boarded", taxi_id="cab", request_id="r1", trip_no=1, zone="A"),
            dict(t=300, event="dropped", taxi_id="cab", request_id="r1", trip_no=1, zone="A"),
            dict(t=310, event="requested", taxi_id=None, request_id="r2", trip_no=None, zone=None),
            dict(t=350, event="boarded", taxi_id="cab", request_id="r2", trip_no=2, zone="A"),
        ]
        (self.run_folder / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
        (self.run_folder / "vehicles.add.xml").write_text('<additional><vType id="taxi" length="4.6"/></additional>')
        self.write_fcd(default_steps())

    def run_info(self, **changes):
        settings = dict(center=dict(lon=LON, lat=LAT), radius_m=5000, end_s=10800)
        return dict(
            dict(run_id="r-live", policy="live", seed=11, stage="completed", end_s=10800,
                 background_count=9, settings=settings, network=dict(net_sha256=fingerprint(self.net))),
            **changes,
        )

    def write(self, name, data):
        (self.run_folder / name).write_text(json.dumps(data))

    def write_fcd(self, steps):
        (self.run_folder / "fcd.xml.gz").write_bytes(gzip.compress(fcd(steps).encode()))

    def export(self, **options):
        with contextlib.redirect_stdout(io.StringIO()):
            return replay.export_replay(self.run_folder, self.net, self.output, **options)

    def part(self, name):
        return json.loads(gzip.decompress((self.output / name).read_bytes()))

    def segments(self, chunk, name):
        return next(v[2] for v in self.part(chunk["file"])["vehicles"] if v[0] == name)

    def test_manifest_and_every_part_share_one_run_and_network(self):
        manifest = self.export(chunk_s=10)
        self.assertEqual(json.loads((self.output / "manifest.json").read_text()), manifest)
        self.assertEqual(manifest["window"], dict(start=100, end=120, step=1, gaps=[]))
        self.assertEqual((manifest["counts"]["taxi"], manifest["counts"]["background"]), (1, 2))
        self.assertEqual(manifest["vehicles"]["taxi"]["length"], 4.6)
        self.assertEqual(manifest["metrics"], dict(collisions=0, bad=None))
        for name in [*manifest["files"].values(), *(c["file"] for c in manifest["chunks"])]:
            self.assertEqual(self.part(name)["net_sha256"], fingerprint(self.net))
        roads = self.part(manifest["files"]["roads"])
        self.assertEqual(sorted(r[0] for r in roads["roads"]), [1, 3, 3])
        self.assertEqual(roads["center"], [1000, 1000])

    def test_turn_uses_the_internal_lane_and_unlinked_roads_stay_apart(self):
        manifest = self.export()
        lanes = self.part(manifest["files"]["lanes"])
        turn = next(s for s in lanes["links"] if len(s) == 3)
        self.assertEqual([lanes["lanes"][i][1] for i in turn], [0, 1, 0])
        self.assertEqual(lanes["lanes"][turn[1]][4], [1100, 1000, 1107, 1003, 1110, 1010])
        chunk = manifest["chunks"][0]
        self.assertEqual(len(self.segments(chunk, "turn")), 1)
        self.assertEqual(len(self.segments(chunk, "jump")), 2)
        self.assertEqual(manifest["counts"]["breaks"]["disconnected"], 1)
        self.assertEqual(len(self.segments(chunk, "cab")), 2)
        self.assertEqual(manifest["counts"]["breaks"]["gap"], 1)

    def test_standstill_keeps_both_ends_and_the_roadside_offset(self):
        manifest = self.export()
        chunk = manifest["chunks"][0]
        ticks, lane, pos, speed, side = self.segments(chunk, "cab")[0]
        self.assertEqual((ticks, pos, speed), ([0, 700], [4000, 4000], [0, 0]))
        self.assertEqual(side, [4, 4])

    def test_chunks_are_independently_seekable_across_their_boundary(self):
        manifest = self.export(chunk_s=10)
        first, second = manifest["chunks"]
        self.assertEqual([(c["start"], c["end"]) for c in (first, second)], [(100, 110), (110, 120)])
        ticks = self.segments(first, "turn")[0][0]
        self.assertEqual(sum(ticks), 1100)
        ticks = self.segments(second, "turn")[0][0]
        self.assertEqual((ticks[0], sum(ticks)), (-200, 1000))
        # A break inside the shared margin is counted once.
        self.assertEqual(manifest["counts"]["breaks"]["gap"], 1)

    def test_clip_limits_the_window_without_changing_whole_run_results(self):
        manifest = self.export(start=105, end=112)
        self.assertEqual((manifest["window"]["start"], manifest["window"]["end"]), (105, 112))
        summary = manifest["summary"]
        self.assertEqual((summary["requests"], summary["boarded"], summary["dropped"]), (2, 2, 1))
        self.assertEqual((summary["reused_taxis"], summary["wait_median_s"]), (1, 40))

    def test_candidates_are_condensed_per_curb(self):
        manifest = self.export()
        assigned = self.part(manifest["files"]["events"])["events"][1]
        a, b = assigned[6]
        self.assertEqual((a["taxi_id"], a["usable"], a["board_s"]), ("cab", 2, 130))
        self.assertEqual((b["usable"], b["rejected"]), (0, {"turning": 1}))

    def test_failures_leave_the_published_recording_untouched(self):
        self.export()
        before = (self.output / "manifest.json").read_bytes()
        files = sorted(p.name for p in self.output.iterdir())
        info = self.run_info()
        bad = [
            dict(info, network=dict(net_sha256="0" * 64)),
            dict(info, stage="running"),
            dict(info, policy="spread"),
        ]
        for run in bad:
            self.write("run.json", run)
            with self.assertRaises(ValueError):
                self.export()
        self.write("run.json", info)
        path = self.run_folder / "fcd.xml.gz"
        path.write_bytes(gzip.compress(fcd(default_steps()).encode()[:-60]))
        with self.assertRaisesRegex(ValueError, "끊겼거나"):
            self.export()
        shifted = [(t, [car("turn", "A_0", 10, 0, 5000, 5000)]) for t in (100, 101)]
        self.write_fcd(shifted)
        with self.assertRaisesRegex(ValueError, "좌표"):
            self.export()
        self.assertEqual((self.output / "manifest.json").read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.output.iterdir()), files)

    def test_missing_position_is_a_gap_not_a_zero(self):
        steps = default_steps()
        steps[10] = (110, ['<vehicle id="turn" type="background" lane="" speed="0" x="0" y="0" angle="0"/>'])
        self.write_fcd(steps)
        manifest = self.export()
        self.assertEqual(manifest["counts"]["missing_samples"], 1)
        self.assertEqual(len(self.segments(manifest["chunks"][0], "turn")), 2)


if __name__ == "__main__":
    unittest.main()
