"""Frozen map products and exogenous inputs. Uses the real network, not SUMO itself."""

import inspect
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from .forecast_lab import config, mapping, registry, session, world
from .live import read


class MapTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keep = tempfile.TemporaryDirectory()
        cls.root = Path(cls.keep.name)
        cls.map = mapping.ensure(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.keep.cleanup()

    def test_the_map_takes_no_scenario_and_is_rebuilt_identically(self):
        self.assertEqual(list(inspect.signature(mapping.build).parameters), ["folder", "net"])
        again = mapping.ensure(self.root / "again")
        self.assertEqual(read(self.map / "map.json"), read(again / "map.json"))

    def test_two_workers_may_prepare_the_same_map(self):
        build, inner = mapping.build, []

        def while_building(folder, net):
            build(folder, net)
            if not inner:
                inner.append(1)
                mapping.ensure(self.root / "race")

        with patch.object(mapping, "build", while_building):
            folder = mapping.ensure(self.root / "race")
        self.assertEqual([p.name for p in folder.parent.iterdir()], [folder.name])

    def test_a_changed_product_is_refused(self):
        copy = mapping.ensure(self.root / "broken")
        (copy / "edges.txt").write_text("x")
        with self.assertRaises(ValueError):
            mapping.ensure(self.root / "broken")

    def test_later_demand_does_not_touch_routes_or_observed_roads(self):
        few, many = config.scenario(attendance=1000), config.scenario(attendance=15000)
        a = world.prepare(self.root / "few", few, self.map)
        b = world.prepare(self.root / "many", many, self.map)
        self.assertNotEqual(a["counts"]["calls"], b["counts"]["calls"])
        self.assertEqual(a["map_key"], b["map_key"])
        for name in ("few", "many"):
            self.assertFalse(list((self.root / name).glob("routes.npz")))
            self.assertFalse(list((self.root / name).glob("taxi_traffic*")))
        mapping.ensure(self.root)

    def test_same_settings_give_the_same_inputs(self):
        c = config.scenario(attendance=3000)
        a = world.prepare(self.root / "one", c, self.map)
        b = world.prepare(self.root / "two", c, self.map)
        self.assertEqual(a["files"], b["files"])

    def test_a_car_can_always_go_home_from_a_stand(self):
        from .dispatch import RoutePlan

        plan = RoutePlan.load(self.map, read(self.map / "curb_edges.json"))
        paths = mapping.Paths(plan)
        for zone, curb in plan.curbs.items():
            i = plan.index[curb["edge"]]
            self.assertIsNone(plan.resting_place(i, 3000, "V-001"), zone)  # 기존 규칙의 빈틈
            path, pos = paths.resting(i, 3000, "V-001")
            self.assertTrue(plan.wait[path[-1]] and world.drivable(plan, path), zone)
            self.assertTrue(10 <= pos <= plan.length[path[-1]] - 10)

    def test_pair_id_ignores_policy_side_settings_only(self):
        base = world.pair_id(config.scenario(), "m")
        self.assertEqual(world.pair_id(config.scenario(recommend_accept=0.0), "m"), base)
        self.assertNotEqual(world.pair_id(config.scenario(taxis=20), "m"), base)

    def test_each_bay_is_its_own_parking_area(self):
        world._additional(self.root / "x.xml", read(self.map / "map.json"))
        areas = {e.get("id"): e for e in ET.parse(self.root / "x.xml").iter("parkingArea")}
        for zone, bays in registry.BAYS.items():
            for bay in bays:
                self.assertEqual(areas[bay].get("roadsideCapacity"), "1")
            self.assertIn(f"STAGE-{zone}", areas)
        self.assertNotIn("B-3", areas)

    def test_sumo_command_never_teleports_and_writes_no_trajectories(self):
        line = session.command("n", "r", 1, 7200, 1)
        self.assertEqual(line[line.index("--time-to-teleport") + 1], "-1")
        self.assertNotIn("--fcd-output", line)


if __name__ == "__main__":
    unittest.main()
