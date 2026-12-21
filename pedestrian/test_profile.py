import json
import unittest

if __package__:
    from .build_profile import CSV, META, PROFILE, fit, read_counts, sha256
else:
    from build_profile import CSV, META, PROFILE, fit, read_counts, sha256


class ProfileTest(unittest.TestCase):
    def test_stored_data_and_counts(self):
        profile = json.loads(PROFILE.read_bytes())
        self.assertEqual(sha256(CSV.read_bytes()), profile["input_sha256"])
        metadata = json.loads(META.read_bytes())
        self.assertEqual(profile["input_sha256"], metadata["csv_sha256"])
        self.assertEqual(len(metadata["response_sha256"]), 24)
        counts = read_counts(CSV.read_bytes())
        self.assertEqual(len(counts), 24)
        # October 2024 fixed sample from the two station rows of OA-12252.
        self.assertEqual(counts["202410"], [47760+10683, 11048+5740, 2308+2774])
        model = fit(counts)
        self.assertEqual(model["validation"]["wape_pct"], 38.83)
        self.assertEqual(len(model["weights"]), 12)
        self.assertAlmostEqual(sum(model["weights"]), 1)
        self.assertTrue(all(w >= 0 for w in model["weights"]))
        self.assertEqual(model["status"], "proxy")

    def test_validation_does_not_affect_estimation(self):
        counts = read_counts(CSV.read_bytes())
        model = fit(counts)
        counts["202509"][2] *= 2
        changed = fit(counts)
        self.assertEqual(changed["weights"], model["weights"])
        self.assertNotEqual(changed["validation"], model["validation"])

    def test_missing_duplicate_or_negative_data_fails(self):
        lines = CSV.read_bytes().splitlines(keepends=True)
        for data in (lines[:-1], lines + [lines[1]], [lines[0], lines[1].replace(b"12072", b"-1")] + lines[2:]):
            with self.assertRaises(ValueError):
                read_counts(b"".join(data))


if __name__ == "__main__":
    unittest.main()
