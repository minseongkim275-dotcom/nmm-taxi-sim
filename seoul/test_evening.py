"""Synthetic TOPIS records only. The autumn holdout is never loaded."""

import unittest
from . import evening


class EveningTest(unittest.TestCase):
    def setUp(self):
        self.header = dict(AC="21시", AD="22시", AE="23시")
        self.metadata = {
            "D-44": {"name": "지점", "directions": {"inbound": "A->B", "outbound": "B->A"}}
        }

    def row(self, day="20250705", **more):
        return {
            **dict(A=day, D="지점", E="D-44", F="유입", G="A->B", AC="0", AD="8", AE=None),
            **more,
        }

    def test_weekends_only_observed_zeros_and_sparse_values(self):
        rows = [
            self.header,
            self.row("20250704"),
            self.row(),
            self.row("20250706", AD="2"),
            self.row("20250706", F="유출", G="B->A", AC=None, AD="10", AE="2"),
            self.row("20250906", AC="1000"),
        ]
        result = evening.read_rows(iter(rows), self.metadata, "202507")
        self.assertEqual(result["D-44", "inbound", "21"], [0, 0])
        self.assertEqual(result["D-44", "inbound", "22"], [8, 2])
        self.assertEqual(result["D-44", "inbound", "23"], [])
        self.assertEqual(result["D-44", "outbound", "23"], [2])

    def test_missing_counts_are_not_silent_zero_traffic(self):
        self.assertEqual(
            evening.summary([]), dict(days=0, mean=None, sd=None, p10=None, p50=None, p90=None)
        )
        self.assertEqual(
            evening.summary([12]), dict(days=1, mean=12, sd=None, p10=12, p50=12, p90=12)
        )

    def test_inclusive_quantiles_and_sample_standard_deviation(self):
        result = evening.summary([30, 10, 20])
        self.assertEqual(result, dict(mean=20, p10=12, p50=20, p90=28, days=3, sd=10))

    def test_duplicates_mislabelled_direction_and_negative_count(self):
        for rows in ([self.row(), self.row()], [self.row(G="B->A")], [self.row(AC="-1")]):
            with self.assertRaises(ValueError):
                evening.read_rows(iter([self.header, *rows]), self.metadata, "202507")

    def test_bounding_box_includes_corner_counter_but_excludes_outside_point(self):
        row = dict(
            A="D-39",
            B="지점",
            C="검지기",
            D="37.495912",
            E="127.090903",
            H="[남부순환로]A->B",
            I="[남부순환로]B->A",
        )
        points = evening.points([row, dict(row, A="other", E="127.12")])
        self.assertEqual(list(points), ["D-39"])
        self.assertGreater(points["D-39"]["distance_m"], 2500)
        self.assertEqual(points["D-39"]["directions"]["inbound"], "A->B")
