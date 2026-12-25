import gzip
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from .forecast_lab import collisions, dataset, quality, registry, session
from .test_forecast_quality import small_run

LINES = {"A-IN-1": [[(0, 0), (100, 0)]], "B-IN-1": [[(5000, 0), (5100, 0)]]}
META = dict(mismatches=0, balance_errors=0, end_s=6000, planned_end_s=6000)


def event(kind, t, a, b, taxi=False):
    return dict(event_type=kind, sim_s=t, vehicles=[a, b], taxi=taxi, entity_id=a)


def xml(*rows, speeds=""):
    body = "".join(
        f'<collision time="{t}.00" type="collision" lane="x_0" pos="3.0" collider="{a}" victim="{b}" colliderFront="{x},{y}" {speeds}/>'
        for t, a, b, x, y in rows
    )
    return f"<collisions>{body}</collisions>"


def hit(begin, end, near=("B-IN-1",), taxi=0):
    return dict(dict.fromkeys(collisions.COLUMNS), begin_s=begin, end_s=end, near=list(near), taxi=taxi)


class ReadTest(unittest.TestCase):
    def rows(self, text, events, settled=()):
        with tempfile.TemporaryDirectory() as keep:
            path = Path(keep) / "collisions.xml"
            path.write_text(text, encoding="utf-8")
            return collisions.read(path, LINES, events, 6000, settled)

    def test_place_duration_and_nearby_entrance(self):
        events = [event("collision", 100, "a", "b"), event("collision_ended", 130, "a", "b"), event("collision", 200, "c", "d")]
        got = self.rows(xml((99, "b", "a", 50, 300), (200, "c", "d", 2500, 0)), events)
        self.assertEqual([(r["begin_s"], r["end_s"], r["near"]) for r in got], [(100, 130, ["A-IN-1"]), (200, 6000, [])])
        self.assertEqual(got[0]["distance_m"], 300)

    def test_a_collision_without_a_place_is_near_everything(self):
        for row in ((50, "a", "b", 2500, 0), (100, "a", "b", "nan", "nan"), (100, "a", "b", "", "")):
            got = self.rows(xml(row), [event("collision", 100, "a", "b")])
            self.assertEqual(got[0]["near"], ["A-IN-1", "B-IN-1"])

    def test_one_place_is_never_used_for_two_collisions(self):
        events = [event("collision", 100, "a", "b"), event("collision_ended", 101, "a", "b"), event("collision", 102, "a", "b")]
        got = self.rows(xml((100, "a", "b", 2500, 0)), events)
        self.assertEqual([r["near"] for r in got], [[], ["A-IN-1", "B-IN-1"]])

    def test_only_a_slow_short_contact_that_cleared_is_light(self):
        def light(speeds="4.9 0.0", end=110, settled=(("a", "b", 110),), taxi=False):
            events = [event("collision", 100, "a", "b", taxi), event("collision_ended", end, "a", "b", taxi)]
            v, w = speeds.split()
            text = xml((100, "a", "b", 50, 0), speeds=f'colliderSpeed="{v}" victimSpeed="{w}"')
            return self.rows(text, events, settled)[0]["light"]

        self.assertEqual(light(), 1)
        self.assertEqual(light(speeds="0.0 5.1"), 0)
        self.assertEqual((light(speeds="nan 0.0"), light(speeds="0.0 nan")), (0, 0))
        self.assertEqual(light(end=111, settled=(("a", "b", 111),)), 0)
        self.assertEqual(light(settled=()), 0)
        self.assertEqual(light(taxi=True), 0)

    def test_a_light_contact_hides_nothing(self):
        self.assertFalse(collisions.touches([dict(hit(1100, 1101), light=1)], None, 1100, 1400))

    def test_recovery_ends_before_the_first_free_input_window(self):
        rows = [hit(1100, 1200)]
        self.assertTrue(collisions.touches(rows, None, 1799, 2400))
        self.assertFalse(collisions.touches(rows, None, 1800, 2400))

    def test_the_registered_net_has_every_entrance(self):
        self.assertEqual(set(collisions.shapes(registry.NET)), set(registry.ENTRANCES))


class JudgeTest(unittest.TestCase):
    def verdict(self, hits, extra=(), cars=3000):
        events = [event("collision", h["begin_s"], "a", "b") for h in hits] + list(extra)
        got = quality.judge(META, events, hits, cars)
        return got["physical_ok"], got["train_ok"], got["policy_ok"], got["train_issues"]

    def test_verdicts_are_separate(self):
        self.assertEqual(self.verdict([]), (True, True, True, []))
        self.assertEqual(self.verdict([hit(1, 2, ())]), (False, True, True, []))
        self.assertEqual(self.verdict([hit(1, 2)]), (False, True, False, []))
        self.assertEqual(self.verdict([hit(1, 2, (), 1)]), (False, False, False, ["TAXI_COLLISION"]))
        self.assertEqual(self.verdict([dict(hit(1, 2), light=1)]), (False, True, True, []))
        many = [hit(i, i, ()) for i in range(4)]
        self.assertEqual(self.verdict(many[:3])[1:], (True, True, []))
        self.assertEqual(self.verdict(many)[1:], (False, False, ["COLLISION_LIMIT"]))
        self.assertEqual(self.verdict(many[:1], cars=0)[1:], (False, False, ["COLLISION_LIMIT"]))
        self.assertEqual(self.verdict([], [event("teleport", 1, "a", "b")]), (False, False, False, ["TELEPORT"]))


class FakeSim:
    def __init__(self, touching, stood):
        self.t, self.touching, self.stood = 0, touching, stood
        self.simulation = SimpleNamespace(getCollisions=self.now)
        self.vehicle = SimpleNamespace(getWaitingTime=self.wait, getIDList=lambda: list(self.stood))

    def now(self):
        return [SimpleNamespace(collider="b", victim="a")] if self.t in self.touching else []

    def wait(self, name):
        if name not in self.stood:
            raise KeyError(name)
        return self.stood[name]


class ContactTest(unittest.TestCase):
    def drive(self, stood, last=300):
        sim = FakeSim(range(100, 116), stood)
        lab = session.LabSession.__new__(session.LabSession)
        lab.sim, lab.error, lab.names = sim, KeyError, {"taxi"}
        lab.touching, lab.waiting, lab.settled = set(), [], []
        seen = []
        for t in range(1, last):
            sim.t = t
            obs = SimpleNamespace(time=t, collisions=[("b", "a")] if t == 100 else ())
            if lab._contacts(obs).collisions:
                seen.append(t)
        return seen, lab

    def test_sumo_reports_a_contact_once_but_it_is_followed_to_its_end(self):
        seen, lab = self.drive({"a": 3, "b": 119})
        self.assertEqual((seen[0], seen[-1]), (100, 115))
        self.assertEqual(lab.settled, [["a", "b", 116]])

    def test_a_car_that_never_moved_again_or_was_not_watched_is_not_settled(self):
        self.assertEqual(self.drive({"a": 3, "b": 120})[1].settled, [])
        self.assertEqual(self.drive({"a": 3, "b": 3}, last=236)[1].settled, [])
        self.assertEqual(self.drive({"a": 3})[1].settled, [["a", "b", 116]])

    def test_standing_cars_exclude_taxis(self):
        self.assertEqual(self.drive({"a": 601, "b": 600, "taxi": 900})[1].standing(), 1)


class BackgroundTest(unittest.TestCase):
    def test_taxis_and_finished_cars_are_not_stuck(self):
        rows = [("background", 0, 50, 900), ("background", 0, -1, 601), ("background", 0, -1, 600), ("taxi", 0, -1, 900),
                ("background", -1, -1, 0), ("background", 0, 9, 0)]  # fmt: skip
        text = "\n".join(f'<tripinfo id="x" depart="{d}" arrival="{a}" waitingTime="{w}" vType="{k}"/>' for k, d, a, w in rows)
        with tempfile.TemporaryDirectory() as keep:
            path = Path(keep) / "trips.xml.gz"
            path.write_bytes(gzip.compress(text.encode()))
            got = quality.background(path)
        self.assertEqual(got, dict(cars=4, unfinished=2, long_stop=1, long_stop_rate=0.25))


class LabelTest(unittest.TestCase):
    def test_only_touched_labels_are_blank_and_inputs_stay(self):
        clean, hurt, far = small_run(), small_run(), small_run()
        hurt.collisions, far.collisions = [hit(2000, 2030)], [hit(2000, 2030, ())]
        a, b = dataset.build(clean), dataset.build(hurt)
        self.assertEqual(a, dataset.build(far))
        for name in dataset.INPUTS:
            self.assertEqual(a[name], b[name])
        changed = {
            (r["target"], r["horizon_min"], r["bucket_at"], r["zone_id"]): new["reason"]
            for r, new in zip(a["label_quality.csv"], b["label_quality.csv"]) if r != new
        }  # fmt: skip
        self.assertEqual(set(changed.values()), {"COLLISION"})
        self.assertEqual({k[0] for k in changed}, {"waiting_people", "travel_seconds"})
        from .test_forecast_ledger import CLOCK

        times = sorted({CLOCK.sim(k[2]) for k in changed if k[0] == "waiting_people" and k[1] == 5})
        self.assertEqual([times[0], times[-1]], [1740, 2880])
        for old, new in zip(a["labels/zone.csv"], b["labels/zone.csv"]):
            self.assertEqual(old["y_new_people_5m"], new["y_new_people_5m"])
        blank = [r for r in b["labels/zone.csv"] if r["y_waiting_people_5m"] is None]
        self.assertEqual(blank and [r["y_waiting_people_5m"] for r in b["zone_targets.csv"] if r["bucket_at"] == blank[0]["bucket_at"]], [None] * 3)


if __name__ == "__main__":
    unittest.main()
