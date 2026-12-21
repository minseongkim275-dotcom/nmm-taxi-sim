"""Match the reviewed Jamsil access points to a projected SUMO network."""

import json
import math
from pathlib import Path


ACCESS = Path(__file__).with_name("access.geojson")
HEADINGS = {"S-17": -1, "S-50": 1}  # West and east along Olympic-ro.
HALF_STOP_M = 15
MAX_SNAP_M = 30


def _match(point, lanes, margin):
    """Keep the whole stop within one lane, measuring distance to its centre."""
    best = None
    for lane in lanes:
        length = lane.getLength()
        if length < 2 * margin:
            continue
        offset, distance = lane.getClosestLanePosAndDist(point)
        if distance > MAX_SNAP_M:
            continue
        pos = min(length - margin, max(margin, offset))
        if pos != offset:
            # Shape length can differ from the lane's reported driving length.
            shape = lane.getShape()
            pairs = list(zip(shape, shape[1:]))
            remaining = pos / length * sum(math.dist(a, b) for a, b in pairs)
            for a, b in pairs:
                segment = math.dist(a, b)
                if segment and remaining <= segment:
                    hit = [s + (t - s) * remaining / segment for s, t in zip(a, b)]
                    distance = math.dist(point, hit)
                    break
                remaining -= segment
        key = (distance, lane.getID())
        if distance <= MAX_SNAP_M and (best is None or key < best[0]):
            best = (key, lane, pos)
    if best is None:
        return None
    (distance, _), lane, pos = best
    return dict(edge=lane.getEdge().getID(), pos=round(pos, 2), distance_m=round(distance, 2))


def _taxi_lanes(edges, heading):
    for edge in edges:
        if (
            edge.getName() != "올림픽로"
            or not edge.allows("taxi")
            or edge.getLength() < 2 * HALF_STOP_M
        ):
            continue
        start, end = edge.getShape()[0], edge.getShape()[-1]
        if heading * (end[0] - start[0]) <= abs(end[1] - start[1]):
            continue
        # SUMO lane index 0 starts at the right edge and may be the sidewalk.
        yield min(
            (lane for lane in edge.getLanes() if lane.allows("taxi")), key=lambda l: l.getIndex()
        )


def gates(net):
    """Return (origins, stops) for readNet(..., withPedestrianConnections=True)."""
    points = json.loads(ACCESS.read_bytes())["features"]
    features = {
        f["properties"]["source_id"]: f for f in points if f["properties"]["kind"] == "taxi"
    }
    edges = [
        edge for edge in net.getEdges() if not edge.getFunction() and edge.allows("pedestrian")
    ]
    stops, reachable = {}, None
    for key, heading in HEADINGS.items():
        feature = features[key]
        point = net.convertLonLat2XY(*feature["geometry"]["coordinates"])
        lanes = {lane.getEdge().getID(): lane for lane in _taxi_lanes(edges, heading)}
        match = _match(point, lanes.values(), HALF_STOP_M)
        if not match:
            raise ValueError(f"No eligible Olympic-ro taxi lane near {key}")
        lane = lanes[match["edge"]]
        stops[key] = dict(id=key, name=feature["properties"]["name"], lane=lane.getID(), **match)
        connected = net.getReachable(lane.getEdge(), vclass="pedestrian")
        reachable = connected if reachable is None else reachable.intersection(connected)

    sidewalks = [
        lane
        for edge in edges
        if edge in reachable and edge.getName() != "올림픽로"
        for lane in edge.getLanes()
        if lane.allows("pedestrian")
    ]
    origins = []
    for feature in points:
        props = feature["properties"]
        if props.get("venue") not in ("complex", "stadium") or props["kind"] != "gate":
            continue
        point = net.convertLonLat2XY(*feature["geometry"]["coordinates"])
        match = _match(point, sidewalks, 1)
        if match:
            origins.append(dict(id=props["source_id"], name=props["name"], **match))
    if not origins:
        raise ValueError("No connected Jamsil gates. Load SUMO withPedestrianConnections=True")
    return origins, stops
