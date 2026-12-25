"""Frozen map products and exogenous inputs. Uses the real network, not SUMO itself."""

import gzip
import inspect
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from .forecast_lab import config, mapping, registry, session, world
from . import live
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

    def test_no_car_may_run_a_red_light(self):
        path = self.root / "types.xml"
        live.write_vehicle_types(path)
        world._add_rerouting(path, 0.82)
        for kind in ET.parse(path).getroot():
            names = {*kind.attrib, *(p.get("key") for p in kind)}
            self.assertFalse([n for n in names if n.startswith(("jmDrive", "jmIgnore"))], kind.get("id"))
        source = "".join((Path(live.__file__).parent / n).read_text(encoding="utf-8") for n in ("live_session.py", "forecast_lab/session.py"))
        self.assertNotIn("setSpeedMode", source)

    def test_only_background_cars_look_for_another_way(self):
        path = self.root / "types.xml"
        live.write_vehicle_types(path)
        before = {k.get("id"): dict(k.attrib) for k in ET.parse(path).getroot()}
        world._add_rerouting(path, 0.82)
        kinds = {k.get("id"): k for k in ET.parse(path).getroot()}
        self.assertEqual({n: dict(k.attrib) for n, k in kinds.items()}, before)
        self.assertEqual([dict(p.attrib) for p in kinds["background"]], [dict(key="device.rerouting.probability", value="0.82")])
        self.assertEqual(len(kinds["taxi"]), 0)

    def test_pickup_spots_are_past_the_exit_line_and_the_bays(self):
        self.assertEqual({z: world.pickup_spot(z) for z in "AB"}, dict(A=("218899419#2_0", 141.18), B=("59097444#1_0", 101.29)))
        found = {}
        with gzip.open(registry.NET, "rb") as source:
            for _, lane in ET.iterparse(source):
                if lane.tag == "lane":
                    found[lane.get("id")] = float(lane.get("length"))
        for zone, z in registry.ZONES.items():
            lane, pos = world.pickup_spot(zone)
            line = max(p for e in registry.ENTRANCES.values() for n, p in e["downstream"] if n == lane)
            self.assertTrue(line < z["end"] < pos - 5 < pos < found[lane] - 5, zone)

    def test_event_cars_follow_the_show_and_stops_change_nothing_else(self):
        def cars(name, **change):
            c = config.scenario(attendance=2000, **change)
            made = world.prepare(self.root / name, c, self.map)
            with gzip.open(self.root / name / "routes.rou.xml.gz", "rt", encoding="utf-8") as source:
                rows = [ET.fromstring(line) for line in source if line.startswith('<vehicle id="pk_') or line.startswith('<vehicle id="ev_')]
            return made["counts"], {r.get("id"): (r.get("depart"), r[0].get("edges")) for r in rows}, {r.get("id"): r.find("stop").attrib for r in rows if r.find("stop") is not None}, {
                r.get("id") for r in rows if [p.attrib for p in r.iter("param")] == [dict(key="has.rerouting.device", value="false")]
            }

        none, every = {z: 0.0 for z in config.ZONES}, {z: 1.0 for z in config.ZONES}
        a, b = cars("low", traffic_scale=0.05, pickup_stop_share=none), cars("high", traffic_scale=0.1, pickup_stop_share=every)
        self.assertEqual(a[1], b[1])
        self.assertEqual((a[0]["pickup_stops"], a[2]), (0, {}))
        picked = {n for n in b[1] if n.startswith("pk_")}
        self.assertTrue(0 < len(picked) < len(b[1]))
        self.assertEqual((a[3], b[3]), (picked, picked))
        self.assertEqual((set(b[2]), b[0]["pickup_stops"]), (picked, len(picked)))
        spots = {world.pickup_spot(z)[0]: world.pickup_spot(z)[1] for z in config.ZONES}
        for name, stop in b[2].items():
            self.assertEqual((float(stop["endPos"]), stop["duration"], stop["parking"]), (spots[stop["lane"]], "20", "false"))
            self.assertIn(stop["lane"].rsplit("_", 1)[0], b[1][name][1].split())

    def test_a_car_that_leaves_too_late_takes_no_other_car_with_it(self):
        gates = {"A": dict(start_s=0, passed=[1] * 100)}
        folk = dict(seeds=dict(event_cars=5), gates=gates, show=dict(attended=5000))
        roads = dict(drops=dict(mid=[dict(edge="e")], far=[]), crowd=["e"], waits=[])
        plan = SimpleNamespace(index=dict(e=0), names=lambda route: route)
        paths = SimpleNamespace(between=lambda a, b: [0])
        c = dict(config.scenario(private_share=0.5, pickup_share=0.0), end_s=4000)
        with patch.object(world, "drivable", lambda plan, route: True):
            some = world.event_cars(c, folk, roads, plan, paths)
            every = world.event_cars(dict(c, end_s=99999), folk, roads, plan, paths)
        self.assertEqual(len(every), 1000)
        self.assertEqual([r["id"] for r in some], [r["id"] for r in every if r["depart"] < 4000])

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
        self.assertEqual(line[line.index("--ignore-junction-blocker") + 1], "-1")
        self.assertEqual(line[line.index("--device.rerouting.period") + 1], "300")
        line = session.command("n", "r", 1, 7200, 1, blocker_s=15)
        self.assertEqual(line[line.index("--ignore-junction-blocker") + 1], "15")


if __name__ == "__main__":
    unittest.main()
