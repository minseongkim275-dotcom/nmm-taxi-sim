"""A concert run is published only with the inputs, seed and network it was driven with."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import concert, concert_replay as replay
from .build_map import fingerprint

INPUTS = (
    "curb_edges.json", "edges.txt", "fleet.json", "radius5km.geojson", "requests.csv",
    "routes.npz", "routes.rou.xml", "taxis.csv", "traffic.add.xml", "traffic_plan.json",
    "vehicles.add.xml", "zones.add.xml",
)  # fmt: skip
CORE = ("fleet.json", "routes.npz", "edges.txt", "routes.rou.xml", "traffic.add.xml")


class InputHashTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        for name in INPUTS:
            (self.folder / name).write_text(name, encoding="utf-8")
        # The real digest, so that both modules must agree on the combined hash.
        self.run_ = dict(
            scenario="concert5",
            files={name: fingerprint(self.folder / name) for name in CORE},
            inputs=concert.digest(self.folder),
        )
        for name in ("run.json", "events.jsonl", "metrics.json", "fcd.xml.gz"):
            (self.folder / name).write_text("{}", encoding="utf-8")

    def rejected(self, message):
        with self.assertRaisesRegex(ValueError, message):
            replay.input_files(self.folder, self.run_)

    def test_all_prepared_files_are_accepted_and_returned_once(self):
        paths = replay.input_files(self.folder, self.run_)
        names = [p.name for p in paths]
        self.assertLessEqual(set(INPUTS), set(names))
        self.assertEqual(len(names), len(set(names)))

    def test_every_changed_or_missing_input_is_rejected(self):
        for name in INPUTS:
            path = self.folder / name
            with self.subTest(name):
                path.write_text("changed", encoding="utf-8")
                self.rejected("바뀌었습니다")
                path.unlink()
                self.rejected("없습니다")
            path.write_text(name, encoding="utf-8")
        replay.input_files(self.folder, self.run_)

    def test_edited_hash_record_is_rejected(self):
        path = self.folder / "zones.add.xml"
        path.write_text("changed", encoding="utf-8")
        self.run_["inputs"]["files"]["zones.add.xml"] = fingerprint(path)
        self.rejected("통합 해시")

    def test_overlapping_hashes_must_agree(self):
        self.run_["files"]["edges.txt"] = "0" * 64
        self.rejected("서로 다릅니다")

    def test_concert_run_needs_the_full_record_but_an_older_run_does_not(self):
        del self.run_["inputs"]
        self.rejected("전체 입력 해시")
        del self.run_["scenario"]
        replay.input_files(self.folder, self.run_)
        (self.folder / "edges.txt").write_text("changed", encoding="utf-8")
        self.rejected("바뀌었습니다")

    def test_malformed_records_are_rejected(self):
        for value in ({}, [], dict(files={}), dict(files={"../fleet.json": "0"})):
            with self.subTest(value):
                self.run_["inputs"] = value
                with self.assertRaises(ValueError):
                    replay.input_files(self.folder, self.run_)


class RunRecordTest(unittest.TestCase):
    def run_record(self, settings_seed=11, **changes):
        settings = concert.concert_settings(settings_seed)
        run = dict(
            policy="live",
            stage="completed",
            simulated=True,
            partial=False,
            seed=settings_seed,
            settings=settings,
            end_s=settings["end_s"],
            experiment=dict(teleport_s=-1),
            network=dict(key=dict(radius_m=5000)),
        )
        return dict(run, **changes)

    def test_any_seed_is_accepted_if_the_settings_agree(self):
        for seed in (0, 11, 22):
            replay.check_run(self.run_record(seed))
        for seed in (0, 22):
            with self.assertRaisesRegex(ValueError, "시드"):
                replay.check_run(self.run_record(11, seed=seed))

    def test_network_of_another_radius_is_rejected(self):
        for key in (dict(radius_m=30000), {}):
            with self.assertRaisesRegex(ValueError, "도로망"):
                replay.check_run(self.run_record(network=dict(key=key)))

    def test_older_metadata_without_seed_or_network_key_is_accepted(self):
        run = self.run_record(network=dict(net_sha256="x"))
        del run["seed"]
        replay.check_run(run)


if __name__ == "__main__":
    unittest.main()
