import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from micro.replay import network, trajectories
from micro.run import ROAD


class ReplayTest(unittest.TestCase):
    def test_directed_route_includes_internal_lane(self):
        data = network(ROAD)
        lanes = data["lanes"]
        first = next(l for l in lanes if l["id"] == "fromE_1")
        internal = lanes[first["next"][0]]
        self.assertEqual("internal", internal["type"])
        self.assertEqual("toW_1", lanes[internal["next"][0]]["id"])
        self.assertEqual("crossing", lanes[data["crossing"]]["type"])

    def test_do_not_draw_a_passenger_as_a_walker_on_a_car(self):
        with TemporaryDirectory() as d:
            source = Path(d) / "poses.xml"
            source.write_text("""<fcd-export><timestep time="1.0">
                <vehicle id="cab" lane="fromE_1" type="taxi" x="12" y="2" pos="4.4" speed="0"/>
                <person id="in" x="12" y="2" speed="0" edge="fromE"/>
                <person id="out" x="12" y="5" speed="1" edge="toW"/>
                </timestep></fcd-export>""")
            data = trajectories(source, network(ROAD)["lanes"])
            self.assertEqual([p["id"] for p in data["persons"]], ["out"])
            self.assertEqual(data["vehicles"][0]["track"][0][2], 4.4)
