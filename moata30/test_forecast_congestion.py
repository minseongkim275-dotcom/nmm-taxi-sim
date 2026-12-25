from pathlib import Path
import tempfile
import unittest

from .forecast_lab import congestion

METRES = {"A-IN-1": 100, "B-IN-1": 100}


def rows(seconds, name="A-IN-1", free=8):
    return [
        dict(entrance_id=name, bucket_at=f"{i:03}", free_flow_seconds=free, y_travel_seconds_5m=s) for i, s in enumerate(seconds)
    ]


def check(items, idle=(), name="A-IN-1"):
    marks = [dict(target="travel_seconds", horizon_min=5, reason="NO_ENTRANTS", entrance_id=name, bucket_at=f"{i:03}") for i in idle]
    return congestion.check(items, METRES, marks)


class CongestionTest(unittest.TestCase):
    def test_a_road_with_quiet_and_busy_minutes_passes(self):
        got = check(rows([8] * 15 + [40] * 15 + [20] * 15 + [9] * 15))["A-IN-1"]
        self.assertEqual((got["valid"], got["normal"], got["busy"], got["recovered"], got["ok"]), (1, 0.5, 0.25, True, True))

    def test_topis_limits_belong_to_the_upper_class(self):
        got = congestion.check(rows([14.4, 14.5, 24, 24.1]), METRES)["A-IN-1"]
        self.assertEqual((got["normal"], got["busy"]), (0.25, 0.25))

    def test_always_quiet_always_jammed_or_still_growing_fails(self):
        for seconds in ([8] * 60, [50] * 60, [8] * 45 + [60] * 15, [None] * 60, [8] * 15 + [40] * 15 + [None] * 30):
            self.assertFalse(check(rows(seconds))["A-IN-1"]["ok"])

    def test_minutes_without_cars_do_not_count_against_a_quiet_road(self):
        seconds = [8] * 12 + [40] * 4 + [None] * 40 + [8] * 4
        got = check(rows(seconds), range(16, 56))["A-IN-1"]
        self.assertEqual((got["valid"], got["valid_of_all"], got["no_entrants"], got["longest_no_entrants"]), (1, 0.333, 40, 40))
        self.assertTrue(got["ok"])
        self.assertFalse(check(rows(seconds), range(16, 30))["A-IN-1"]["ok"])

    def test_too_few_minutes_are_never_enough(self):
        few = check(rows([8] * 4 + [40] * 3 + [None] * 46 + [8] * 7), range(7, 53))["A-IN-1"]
        self.assertEqual((few["enough"], few["ok"]), (False, False))
        self.assertFalse(check(rows([8] * 18 + [40] * 2 + [8] * 40))["A-IN-1"]["ok"])
        self.assertFalse(check(rows([8] * 30 + [40] * 15 + [None] * 13 + [8] * 2), range(45, 58))["A-IN-1"]["ok"])

    def test_an_empty_table_gives_a_verdict_instead_of_an_error(self):
        self.assertFalse(check(rows([None] * 60), range(60))["A-IN-1"]["ok"])

    def test_a_small_recovery_is_not_lost_by_rounding(self):
        self.assertTrue(check(rows([8] * 30 + [38.133] * 15 + [38.067] * 15))["A-IN-1"]["recovered"])

    def test_each_entrance_is_judged_alone(self):
        got = check(rows([8] * 30 + [40] * 15 + [8] * 15) + rows([8] * 60, "B-IN-1"))
        self.assertEqual({k: v["ok"] for k, v in got.items()}, {"A-IN-1": True, "B-IN-1": False})


class VolumeTest(unittest.TestCase):
    def counted(self, *cars):
        sites = [dict(basis="TOPIS", label=f"s{i}", rates={"22": 400}, detectors=[f"d{i}_0", f"d{i}_1"]) for i in range(len(cars))]
        sites.append(dict(basis="opposite_assumed", label="x", rates={}, detectors=["x"]))
        lines = [f'<interval begin="{t}" id="d{i}_{k}" nVehEntered="{n // 4}"/>' for i, n in enumerate(cars) for k in (0, 1) for t in (1800, 5100)]
        lines += [f'<interval begin="{t}" id="d0_0" nVehEntered="999"/>' for t in (1500, 5400)]
        with tempfile.TemporaryDirectory() as keep:
            path = Path(keep) / "traffic.xml"
            path.write_text(f"<detector>{''.join(lines)}</detector>")
            return congestion.volumes(path, sites)

    def test_only_the_measured_hour_and_sites_are_compared(self):
        got = self.counted(400, 400, 400, 400, 400, 400, 200)
        self.assertEqual((got["sites"], got["close"], got["ok"]), (7, 6, True))
        self.assertEqual(got["far"], [dict(site="s6", planned=400, counted=200, geh=11.5)])

    def test_too_many_sites_off_or_no_sites_fail(self):
        self.assertFalse(self.counted(400, 400, 400, 400, 200)["ok"])
        self.assertFalse(self.counted()["ok"])


if __name__ == "__main__":
    unittest.main()
