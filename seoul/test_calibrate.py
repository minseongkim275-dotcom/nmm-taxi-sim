from datetime import date
from hashlib import sha256
from pathlib import Path
import json
import unittest

from seoul.calibrate import calibrate, parse

HERE = Path(__file__).resolve().parent


class CalibrationTest(unittest.TestCase):
    def setUp(self):
        self.source = (HERE / "d44.csv").read_text(encoding="utf-8")
        self.meta = json.loads((HERE / "d44.meta.json").read_bytes())

    def test_holdout_never_feeds_the_flow_model(self):
        counts = parse(self.source)
        fit = calibrate(counts, self.meta)
        self.assertEqual((fit["training_days"], fit["holdout_days"]), (18, 8))
        self.assertAlmostEqual(fit["targets"]["inbound"][22], 15227 / 18)
        self.assertEqual(fit["targets"]["outbound"][22], 521)
        self.assertEqual(fit["errors_22"]["inbound"]["holdout"]["mae"], 72.5)
        counts[date(2025, 9, 6), "inbound"][22] += 80
        changed = calibrate(counts, self.meta)
        self.assertEqual(fit["targets"], changed["targets"])
        self.assertEqual(changed["holdout"]["inbound"][22], 879)

    def test_duplicate_missing_and_negative_counts_are_rejected(self):
        header, row, rest = self.source.split("\n", 2)
        for modified in ("", row + "\n" + row, row.rsplit(",", 1)[0] + ",-1"):
            with self.assertRaises(ValueError):
                parse(header + "\n" + modified + "\n" + rest)

    def test_targets_reference_the_exact_source_and_output(self):
        provenance = json.loads((HERE / "targets.meta.json").read_bytes())
        self.assertEqual(provenance["input_sha256"], sha256(self.source.encode()).hexdigest())
        self.assertEqual(provenance["output_sha256"], sha256((HERE / "targets.json").read_bytes()).hexdigest())
