"""Turn-aware passenger routing. Derive six reusable trees instead of routing per call."""
import gc
import heapq
import math
from collections import defaultdict
from typing import NamedTuple


class _Edge(NamedTuple):
    lane: str
    length: float
    speed: float
    start: tuple  # x, y, WGS84 distance from the stadium
    end: tuple
    midpoint: tuple
    highway: bool


def _read(net_path, cfg):
    from pyproj import Geod, Proj
    from sumolib import geomhelper, net as sumonet

    net = sumonet.readNet(str(net_path), withInternal=False, withFoes=False)
    lat, lon = cfg["center"]
    if "local_xy_origin" in cfg:  # geographic anchor for artificial netgenerate grids
        proj = Proj(proj="aeqd", lat_0=lat, lon_0=lon, ellps="WGS84", units="m")
        ox, oy = cfg["local_xy_origin"]
    else:
        proj = net.getGeoProj()
        ox, oy = net.getLocationOffset()
    geod = Geod(ellps="WGS84")

    def xy(latitude, longitude):
        x, y = proj(longitude, latitude)
        return x + ox, y + oy

    def point(pos):
        x, y = pos[:2]
        lng, phi = proj(x - ox, y - oy, inverse=True)
        return x, y, geod.inv(lon, lat, lng, phi)[2]

    # Junction centers can lie beyond a trimmed lane's first/last point.
    outside = {n.getID() for n in net.getNodes() if point(n.getCoord())[2] > cfg["radius_m"]}
    edges = {}
    for edge in net.getEdges():
        if edge.getFromNode().getID() in outside or edge.getToNode().getID() in outside:
            continue
        # Rightmost passenger lane on right-hand traffic roads.
        lane = next((item for item in edge.getLanes()
                     if item.allows("passenger") and item.getSpeed() > 0), None)
        if lane is None:
            continue
        shape = lane.getShape()
        if len(shape) < 2 or lane.getLength() <= 0:
            continue
        start, end = point(shape[0]), point(shape[-1])
        if max(start[2], end[2]) > cfg["radius_m"]:
            continue
        length = geomhelper.polyLength(shape)
        if not length:
            continue
        mid = geomhelper.positionAtShapeOffset(shape, length / 2)
        highway = any(t in edge.getType() for t in ("motorway", "trunk"))
        edges[edge.getID()] = _Edge(lane.getID(), lane.getLength(), lane.getSpeed(),
                                    start, end, mid, highway)
    # sumolib checks the vClass of both lanes AND the connection itself.
    links = {e: sorted(dest.getID() for dest in net.getEdge(e).getAllowedOutgoing("passenger")
                       if dest.getID() in edges) for e in edges}
    return edges, links, xy


def _largest_component(links):
    """Iterative Kosaraju: keep mutually reachable roads, not just a weak component."""
    reverse = {e: [] for e in links}
    for e, neighbors in links.items():
        for other in neighbors:
            reverse[other].append(e)
    seen, order = set(), []
    for start in links:
        if start in seen:
            continue
        stack = [(start, False)]
        while stack:
            edge, done = stack.pop()
            if done:
                order.append(edge)
            elif edge not in seen:
                seen.add(edge)
                stack.append((edge, True))
                stack.extend((e, False) for e in links[edge] if e not in seen)
    largest = set()
    for start in reversed(order):
        if start not in seen:
            continue
        component, stack = set(), [start]
        while stack:
            edge = stack.pop()
            if edge in seen:
                seen.remove(edge)
                component.add(edge)
                stack.extend(reverse[edge])
        if len(component) > len(largest):
            largest = component
    return largest, reverse


def _tree(root, links, seconds):
    distance, predecessor, heap = {root: 0}, {}, [(0, root)]
    while heap:
        cost, edge = heapq.heappop(heap)
        if cost > distance[edge]:
            continue
        for neighbor in links[edge]:
            candidate = cost + seconds[neighbor]
            if candidate < distance.get(neighbor, math.inf):
                distance[neighbor] = candidate
                predecessor[neighbor] = edge
                heapq.heappush(heap, (candidate, neighbor))
    return predecessor


class Roads:
    def __init__(self, net_path, cfg):
        edges, links, self._xy = _read(net_path, cfg)
        gc.collect()  # release sumolib's cyclic network before building route trees
        self._prepare(edges, links, cfg)

    def _prepare(self, edges, links, cfg):
        self._cfg = cfg
        component, reverse = _largest_component(links)
        if len(component) < 2:
            raise ValueError("No mutually accessible passenger network inside the radius")
        self._edges = {e: edges[e] for e in sorted(component)}
        self._next = {e: sorted(component.intersection(links[e])) for e in self._edges}
        prev = {e: sorted(component.intersection(reverse[e])) for e in self._edges}
        self._seconds = {e: road.length / road.speed for e, road in self._edges.items()}
        self.curbs = self._select_curbs()
        self._in, self._out = {}, {}
        for zone in self.curbs.values():
            root = zone["edge"]
            self._in[root] = _tree(root, prev, self._seconds)
            self._out[root] = _tree(root, self._next, self._seconds)
        self._points = {"taxi": defaultdict(list), "dest": defaultdict(list)}
        self._origins = []
        for edge, road in self._edges.items():
            if road.length < 10 or edge in self._in:
                continue
            self._origins.append(edge)
            for kind, (x, y, distance) in (("taxi", road.start), ("dest", road.end)):
                self._points[kind][x // 1000, y // 1000].append((x, y, distance, edge))
        radius = cfg.get("local_radius_m", 3000)
        self._local = [e for e in self._origins if self._edges[e].start[2] <= radius]

    def _select_curbs(self):
        cfg = self._cfg
        overrides = cfg.get("curb_edge_overrides", {})
        if set(overrides) - set(cfg["zones"]) or len(set(overrides.values())) != len(overrides):
            raise ValueError("Invalid zone or duplicate edge in curb_edge_overrides")
        selected, reserved = {}, set(overrides.values())
        for zone, spec in cfg["zones"].items():
            target = self._xy(spec["lat"], spec["lon"])
            length = max(20, 10 * spec["slots"])
            options = []
            for edge, road in self._edges.items():
                if edge in reserved and overrides.get(zone) != edge:
                    continue
                if zone in overrides and overrides[zone] != edge:
                    continue
                if road.highway or road.speed > cfg.get("curb_max_speed_mps", 19.5):
                    continue
                if road.length < length + 40:
                    continue
                distance = math.dist(target, road.midpoint)
                if distance <= cfg.get("curb_search_m", 500):
                    options.append((distance, edge))
            if not options:
                raise ValueError(f"No eligible connected road near zone {zone}. "
                                 "Check curb_edge_overrides and curb_search_m")
            distance, edge = min(options)
            road = self._edges[edge]
            selected[zone] = {"edge": edge, "lane": road.lane, "slots": spec["slots"],
                              "start": round((road.length - length) / 2, 2),
                              "end": round((road.length + length) / 2, 2),
                              "offset_m": round(distance, 1)}
            reserved.add(edge)
        return selected

    def match(self, lat, lon, low_m, high_m, kind):
        """Nearest start (taxi) or end (destination) in the specified annulus."""
        grid = self._points[kind]
        x, y = self._xy(lat, lon)
        i, j = x // 1000, y // 1000
        best = (math.inf, "")
        # Scan in 1 km rings. Every unvisited point is >= ring km away.
        for ring in range(math.ceil(self._cfg["radius_m"] / 1000 * 2.1) + 3):
            for a in range(-ring, ring + 1):
                cols = range(-ring, ring + 1) if abs(a) == ring else (-ring, ring)
                for b in cols:
                    for u, v, distance, e in grid.get((i + a, j + b), ()):
                        if low_m <= distance <= high_m:
                            best = min(best, (math.hypot(x - u, y - v), e))
            if best[0] <= ring * 1000:
                return best[1]
        raise ValueError(f"No connected {kind} edge between {low_m} and {high_m} metres")

    def leg(self, start_edge, end_edge):
        """Inclusive route and free-flow ETA (parking area's center, no TLS delay)."""
        if end_edge in self._in:
            tree, path, reverse, curb = self._in[end_edge], [start_edge], False, end_edge
        elif start_edge in self._out:
            tree, path, reverse, curb = self._out[start_edge], [end_edge], True, start_edge
        else:
            raise ValueError("A pickup edge must be one end of a leg")
        while path[-1] != curb:
            path.append(tree[path[-1]])
        if reverse:
            path.reverse()
        return path, sum(self._seconds[e] for e in path) - self._seconds[curb] / 2

    def background(self, rng, local):
        choices = self._local if local else self._origins
        if not choices:
            raise ValueError("No background origins in the selected region")
        target = rng.uniform(*self._cfg.get("background_length_m", [1000, 5000]))
        route = [rng.choice(choices)]
        used, length = set(route), self._edges[route[0]].length
        while len(route) < 2 or length < target:
            options = [e for e in self._next[route[-1]] if e not in used]
            if not options:
                break
            nxt = rng.choice(options)
            route.append(nxt)
            used.add(nxt)
            length += self._edges[nxt].length
        return route
