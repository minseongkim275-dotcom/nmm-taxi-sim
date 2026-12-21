import unittest
from unittest.mock import Mock

from jamsil.access import gates


def edge(key, west=False, road="", length=100, permissions=(("pedestrian",),)):
    result = Mock()
    result.getID.return_value = key
    result.getFunction.return_value = ""
    result.getName.return_value = road
    result.getLength.return_value = length
    result.allows.side_effect = lambda mode: any(mode in allowed for allowed in permissions)
    lanes = []
    for index, allowed in enumerate(permissions):
        lane = Mock()
        lane.getEdge.return_value = result
        lane.getID.return_value = f"{key}_{index}"
        lane.getIndex.return_value = index
        lane.getLength.return_value = length
        lane.allows.side_effect = allowed.__contains__
        line = [(0, index), (length, index)]
        lane.getShape.return_value = line[::-1] if west else line
        lane.getClosestLanePosAndDist.side_effect = lambda point, y=index: (
            length - point[0] if west else point[0],
            abs(point[1] - y),
        )
        lanes.append(lane)
    result.getShape.return_value = lanes[0].getShape()
    result.getLanes.return_value = lanes
    return result


def example():
    net = Mock()
    modes = (("pedestrian",), ("bus",), ("taxi",), ("taxi",))
    west = edge("W", True, "올림픽로", permissions=modes)
    east = edge("E", False, "올림픽로", permissions=modes)
    near = edge("private")
    access = edge("access")
    short = edge("tiny", True, "올림픽로", length=29, permissions=modes)
    other = edge("other", True, "올림픽대로", permissions=modes)
    internal = edge("internal", True, "올림픽로", permissions=modes)
    internal.getFunction.return_value = "internal"
    net.getEdges.return_value = [short, other, internal, near, access, east, west]
    net.getReachable.return_value = {west, east, access}
    # All other gate nodes are outside the local network.
    points = {
        (127.07656, 37.51179): (6, 3),
        (127.07472, 37.51092): (46, 3),
        (127.0734626, 37.5118784): (32, 4),
    }
    net.convertLonLat2XY.side_effect = lambda x, y: points.get((x, y), (1000, 1000))
    return net


class GateTest(unittest.TestCase):
    def test_directions_rightmost_taxi_lane_and_reachable_origins(self):
        origins, stops = gates(example())
        self.assertEqual(set(stops), {"S-17", "S-50"})
        self.assertEqual(stops["S-17"]["edge"], "W")
        self.assertEqual(stops["S-17"]["lane"], "W_2")
        self.assertEqual(stops["S-17"]["pos"], 85)
        self.assertEqual(stops["S-50"]["edge"], "E")
        self.assertEqual(stops["S-50"]["pos"], 46)
        self.assertEqual(stops["S-50"]["lane"], "E_2")
        self.assertEqual(len(origins), 1)
        self.assertEqual(origins[0]["name"], "남문")
        self.assertEqual(origins[0]["edge"], "access")
        self.assertEqual(origins[0]["pos"], 32)

    def test_disconnected_gates_are_not_routable(self):
        net = example()
        net.getReachable.return_value = set()
        with self.assertRaises(ValueError):
            gates(net)

    def test_never_substitutes_an_unrelated_or_wrong_direction_edge(self):
        net = example()
        net.getEdges.return_value = net.getEdges.return_value[:-1]
        with self.assertRaisesRegex(ValueError, "S-17"):
            gates(net)
