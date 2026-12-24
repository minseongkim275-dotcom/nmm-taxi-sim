"""Fixed-stand testbed. Unit checks use small in-memory observations only."""
import unittest
from types import SimpleNamespace

from .live_control import Motion, Observation
from .live_session import sumo_command


class ExperimentTest(unittest.TestCase):
    def test_strict_and_control_change_only_the_wait_limit(self):
        def args(value):
            c = sumo_command("net", 11, 1, 300, 5, {"teleport_s": value})
            return dict(zip(c[1::2], c[2::2]))
        strict, control = args(-1), args(300)
        self.assertEqual(strict.pop("--time-to-teleport"), "-1")
        self.assertEqual(control.pop("--time-to-teleport"), "300")
        self.assertEqual(strict, control)
        self.assertEqual(strict["--collision.action"], "warn")
        with self.assertRaises(ValueError):
            args(0)

    def test_planned_stops_and_missing_frames_break_a_stall(self):
        from .lab_monitor import TaxiStalls
        m = TaxiStalls(3)
        taxi = SimpleNamespace(request="r", zone="C", state="approach")
        def step(t, speed=0, parked=False, missing=False):
            v = Motion("road", "road_1", 10, speed, 20, parked, parked)
            m.observe(Observation(t, {} if missing else {"t":v}), {"t":taxi})
        step(1)
        step(2, parked=True)
        step(3)
        step(4, missing=True)
        step(5)
        step(6, speed=2)
        step(7)
        step(8)
        self.assertEqual(m.episodes, [])
        step(9)
        step(10)
        self.assertEqual(len(m.episodes), 1)
        self.assertEqual(m.episodes[0]["duration_s"], 4)
        self.assertEqual(m.episodes[0]["zone"], "C")
