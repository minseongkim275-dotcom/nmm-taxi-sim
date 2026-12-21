import copy
import json
import unittest
from hashlib import sha256

from seoul import jamsil


class JamsilTest(unittest.TestCase):
    def setUp(self):
        self.raw = jamsil.OBSERVATIONS.read_bytes()
        self.sites = json.loads(self.raw)
        self.report = jamsil.calibrate(self.sites)

    def test_all_six_sites_are_local_and_reproduce_the_existing_d44_series(self):
        sites = self.report["stations"]
        self.assertEqual(set(sites), {"C-16", "C-17", "C-18", "D-42", "D-44", "F-07"})
        for station in sites.values():
            self.assertLessEqual(station["distance_m"], 2500)
            self.assertEqual(set(station["directions"]), {"inbound", "outbound"})
        self.assertEqual(sites["C-18"]["directions"]["inbound"], "잠실대교남단->잠실대교북단")
        d44 = json.loads((jamsil.BASE / "targets.json").read_bytes())
        for direction in ("inbound", "outbound"):
            for period in ("targets", "holdout"):
                self.assertEqual(sites["D-44"][period][direction], d44[period][direction][22])
            self.assertEqual(sites["D-44"]["errors"][direction], d44["errors_22"][direction])

    def test_calendar_weekdays_and_holdout_are_independent_of_weekend_targets(self):
        c18 = self.sites["C-18"]["counts"]
        c18["2025-09-06"]["inbound"] += 80
        c18["2025-07-01"]["outbound"] += 200
        updated = jamsil.calibrate(self.sites)["stations"]["C-18"]
        original = self.report["stations"]["C-18"]
        self.assertEqual(original["targets"], updated["targets"])
        self.assertEqual(updated["holdout"]["inbound"], original["holdout"]["inbound"] + 10)
        self.assertNotEqual(original["weekdays"]["targets"], updated["weekdays"]["targets"])

    def test_missing_cells_do_not_become_zero_or_discard_other_direction(self):
        stations = self.report["stations"]
        c16 = stations["C-16"]
        self.assertEqual(c16["training_days"], {"inbound": 18, "outbound": 14})
        self.assertEqual(c16["holdout_days"], {"inbound": 8, "outbound": 8})
        self.assertAlmostEqual(c16["targets"]["outbound"], 25940 / 14)
        d42 = stations["D-42"]
        self.assertEqual(d42["training_days"], {"inbound": 6, "outbound": 6})
        self.assertEqual(d42["holdout_days"], {"inbound": 6, "outbound": 6})
        self.assertEqual(d42["targets"]["outbound"], 1487.5)

    def test_reject_missing_dates_invalid_counts_and_remote_sites(self):
        for change in (
            lambda s: s["counts"].pop("2025-07-01"),
            lambda s: s["counts"]["2025-09-06"].update(outbound=-1),
            lambda s: s["counts"]["2025-07-05"].update(inbound=0.5),
            lambda s: s.update(lon=126.0),
        ):
            sites = copy.deepcopy(self.sites)
            change(sites["C-17"])
            with self.assertRaises(ValueError):
                jamsil.calibrate(sites)

    def test_published_targets_and_provenance_match_pinned_inputs(self):
        expected = json.loads(jamsil.TARGETS.read_bytes())
        self.assertEqual(self.report, expected)
        self.assertEqual(expected["observations_sha256"], sha256(self.raw).hexdigest())
        self.assertEqual(
            expected["source_manifest_sha256"], sha256(jamsil.MANIFEST.read_bytes()).hexdigest()
        )
