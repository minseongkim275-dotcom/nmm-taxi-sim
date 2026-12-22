"""Memory-bounded SUMO reader and directed, passenger-only routing graph."""

from array import array
import gzip
import math
from xml.parsers import expat

import numpy as np
import pyproj
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components

from .demand import distance_m


def passenger(attrs):
    if "allow" in attrs:
        return not {"passenger", "all"}.isdisjoint(attrs["allow"].split())
    return {"passenger", "all"}.isdisjoint(attrs.get("disallow", "").split())


def project_on_lane(points, length, target):
    """Map the nearest point on a bent lane to SUMO's logical distance."""
    along = 0
    best = (math.inf, 0, 0, 0)
    for (x, y), (u, v) in zip(points, points[1:]):
        dx, dy = u - x, v - y
        segment = math.hypot(dx, dy)
        if segment == 0:
            continue
        f = min(1, max(0, ((target[0] - x) * dx + (target[1] - y) * dy) / (segment**2)))
        px, py = x + f * dx, y + f * dy
        best = min(best, (math.dist((px, py), target), along + segment * f, px, py))
        along += segment
    if not along:
        raise ValueError("Zero-length lane")
    return best[1] * length / along, best[2], best[3]


def point_at(road, offset):
    points = road.shape
    pairs = list(zip(points, points[1:]))
    remain = sum(math.dist(p, q) for p, q in pairs) * offset / road.length
    for p, q in pairs:
        d = math.dist(p, q)
        if d > 0 and remain <= d:
            return tuple(a + (b - a) * remain / d for a, b in zip(p, q))
        remain -= d
    return points[-1]


def route_steps(predecessors, start, end):
    """Follow the tree towards its root. Never fill a missing turn by proximity."""
    result = [int(start)]
    while result[-1] != end:
        before = int(predecessors[result[-1]])
        if before < 0 or len(result) > len(predecessors):
            raise ValueError("Unreachable vehicle route")
        result.append(before)
    return result


def resolve_turn(via, lanes, continuations):
    """A SUMO turn may span several internal lanes at a give-way line."""
    if via is None:
        return 0.0, ""
    if via not in continuations:
        return lanes.get(via)
    seconds = 0.0
    seen = set()
    path = []
    while via is not None:
        if via in seen or via not in lanes:
            return None
        seen.add(via)
        duration, shape = lanes[via]
        seconds += duration
        if shape:
            path.append(shape)
        via = continuations.get(via)
    return seconds, " ".join(path)


class Road:
    __slots__ = (
        "key",
        "name",
        "kind",
        "speed",
        "length",
        "lane",
        "shape",
        "lanes",
        "usable",
        "travel",
    )

    def __init__(self, edge, lane):
        self.key = edge["id"]
        self.name = edge.get("name", "")
        self.kind = edge.get("type", "").removeprefix("highway.")
        self.speed = float(lane["speed"])
        self.length = float(lane["length"])
        self.lane = lane["id"]
        self.shape = [tuple(map(float, p.split(",")[:2])) for p in lane["shape"].split()]
        self.lanes = 0
        self.usable = False
        self.travel = self.length / self.speed

    @property
    def rank(self):
        family = self.kind.removesuffix("_link")
        if family in ("motorway", "trunk", "primary", "secondary"):
            return 1
        return 2 if family in ("tertiary", "unclassified") else 3

    @property
    def street(self):
        return self.kind not in ("motorway", "trunk") and not self.kind.endswith("_link")


class RoadGraph:
    def __init__(self, path, settings, *, geometry=False):
        self.turn_shapes = {} if geometry else None
        self.settings = settings
        self.roads = []
        self.index = {}
        self.summary = dict(signals=0, restricted_turns=0, outside=0)
        self._read(path)
        self._connect()

    def xy(self, lon, lat):
        x, y = self.projection(lon, lat)
        return x + self.dx, y + self.dy

    def lonlat(self, x, y):
        return self.projection(x - self.dx, y - self.dy, inverse=True)

    def radius(self, p):
        return distance_m(self.settings, *self.lonlat(*p))

    def _read(self, path):
        # Streaming callbacks avoid materialising a multi-hundred-MB XML tree.
        internal = {}
        continuations = {}
        connections = []
        endpoints = []
        in_range = set()
        successors = []
        edge = road = None
        limit = self.settings["radius_m"]

        def handle(name, a):
            nonlocal edge, road
            if name == "location":
                self.projection = pyproj.Proj(a["projParameter"])
                self.dx, self.dy = map(float, a["netOffset"].split(","))
                self.center = self.xy(**self.settings["center"])
            elif name == "edge":
                edge = a
                road = None
            elif name == "lane" and edge is not None:
                if not passenger(a) or float(a["speed"]) <= 0:
                    return
                if edge.get("function") == "internal":
                    internal[a["id"]] = (
                        float(a["length"]) / float(a["speed"]),
                        a["shape"] if self.turn_shapes is not None else None,
                    )
                elif not edge.get("function"):
                    if road is None:
                        road = Road(edge, a)
                        endpoints.append((edge.get("from"), edge.get("to")))
                        self.index[road.key] = len(self.roads)
                        self.roads.append(road)
                        successors.append({})
                    road.lanes |= 1 << int(a["index"])
            elif name == "junction" and a.get("type") != "internal":
                if self.radius((float(a["x"]), float(a["y"]))) <= limit:
                    in_range.add(a["id"])
            elif name == "tlLogic":
                self.summary["signals"] += 1
            elif name == "connection":
                if a["from"].startswith(":"):
                    lane = a["from"] + "_" + a["fromLane"]
                    if not passenger(a):
                        internal.pop(lane, None)
                    elif "via" in a:
                        continuations[lane] = a["via"]
                    return
                i, j = self.index.get(a["from"]), self.index.get(a["to"])
                if i is None or j is None:
                    return
                first, last = self.roads[i], self.roads[j]
                if (
                    not passenger(a)
                    or not first.lanes & (1 << int(a["fromLane"]))
                    or not last.lanes & (1 << int(a["toLane"]))
                ):
                    self.summary["restricted_turns"] += 1
                    return
                connections.append((i, j, a.get("via")))

        reader = expat.ParserCreate()
        reader.StartElementHandler = handle
        with gzip.open(path, "rb") as source:
            reader.ParseFile(source)
        n = len(self.roads)
        for i, j, via in connections:
            turn = resolve_turn(via, internal, continuations)
            if turn is None:
                self.summary["restricted_turns"] += 1
                continue
            seconds, shape = turn
            cost = self.roads[i].travel + seconds
            if cost < successors[i].get(j, math.inf):
                successors[i][j] = cost
                if self.turn_shapes is not None:
                    self.turn_shapes[i * n + j] = shape
        del connections
        internal.clear()
        continuations.clear()
        self.successors = successors
        for i, (r, nodes) in enumerate(zip(self.roads, endpoints)):
            if not all(n is None or n in in_range for n in nodes) or any(
                self.radius(p) > limit for p in (r.shape[0], r.shape[-1])
            ):
                self.summary["outside"] += 1
                self.index.pop(r.key)
                successors[i].clear()

    def _connect(self):
        n = len(self.roads)
        if not n:
            raise ValueError("No passenger-accessible roads in map")
        offsets = array("i", [0])
        dest = array("i")
        weights = array("d")
        for targets in self.successors:
            for j, seconds in sorted(targets.items()):
                if self.roads[j].key in self.index:
                    dest.append(j)
                    weights.append(seconds)
            offsets.append(len(dest))
        del self.successors
        self.matrix = csr_matrix((weights, dest, offsets), shape=(n, n))
        _, labels = connected_components(self.matrix, directed=True, connection="strong")
        core = int(np.argmax(np.bincount(labels)))
        self.active = []
        for i, r in enumerate(self.roads):
            if labels[i] == core and r.key in self.index:
                r.usable = True
                self.active.append(i)
        if len(self.active) < 2:
            raise ValueError("No mutually reachable roads in study area")
        self.summary.update(
            passenger_edges=n, connected_edges=len(self.active), turns=int(self.matrix.nnz)
        )

    def curbs(self, settings):
        chosen = {}
        used = set()
        rules = settings.get("curb_rules", {})
        max_snap = rules.get("max_distance_m", 450)
        for zone, target in settings["curbs"].items():
            fixed = settings.get("curb_edge_overrides", {}).get(zone)
            aim = self.xy(target["lon"], target["lat"])
            width = 10 * target["slots"]
            best = None
            for i in self.active:
                r = self.roads[i]
                if fixed is not None and fixed != r.key:
                    continue
                if (
                    not r.street
                    or r.key in used
                    or r.length < max(width + 20, rules.get("min_length_m", 50))
                    or r.speed * 3.6 > rules.get("max_speed_kmh", 60) + 0.1
                ):
                    continue
                if math.dist(aim, r.shape[0]) > max_snap + 2 * r.length:
                    continue
                s, _, _ = project_on_lane(r.shape, r.length, aim)
                s = max(width / 2 + 10, min(s, r.length - width / 2 - 10))
                x, y = point_at(r, s)
                distance = math.dist((x, y), aim)
                if distance <= max_snap and (best is None or (distance, r.key) < best[:2]):
                    best = (distance, r.key, r, s, x, y)
            if best is None:
                raise ValueError(
                    f"{zone} 승차장에 연결 가능한 도로가 없습니다. 목표 좌표와 고정 도로 {fixed} 확인 필요"
                )
            distance, _, r, s, x, y = best
            used.add(r.key)
            lon, lat = self.lonlat(x, y)
            chosen[zone] = dict(
                name=target["name"],
                edge=r.key,
                lane=r.lane,
                street=r.name,
                length=r.length,
                start=round(s - width / 2, 2),
                end=round(s + width / 2, 2),
                x=round(x, 2),
                y=round(y, 2),
                lon=lon,
                lat=lat,
                offset_m=round(distance, 2),
                speed_kmh=round(r.speed * 3.6, 1),
                slots=target["slots"],
                hypothetical=True,
            )
        return chosen
