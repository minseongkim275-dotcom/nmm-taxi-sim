"""Synthetic district trips constrained by passenger permissions and existing screenlines."""

from bisect import bisect_right
from collections import defaultdict
import gzip
from heapq import heappop, heappush
from itertools import accumulate
import json
import math
from pathlib import Path
from random import Random
from xml.etree import ElementTree as ET

from .flows import END_S, OSM, _original_ways
from .network import BBOX


def settings(values=None):
    if values is None:
        values = json.loads(Path(__file__).with_name("traffic.json").read_bytes())
    if set(values) != {"through", "inbound", "outbound", "local"} or any(
        type(v) is not int or v < 0 for v in values.values()
    ):
        raise ValueError("교통량은 통행 종류별 시간당 0 이상의 정수여야 합니다.")
    return values


def accessible(tags):
    return (
        tags.get("service")
        not in {"parking_aisle", "emergency_access", "driving_learning", "driveway"}
        and tags.get("highway")
        not in {
            "construction",
            "proposed",
            "pedestrian",
            "cycleway",
            "footway",
            "steps",
            "path",
            "service",
        }
        and all(
            tags.get(key, "yes") in {"yes", "permissive", "designated", "public"}
            for key in ("access", "vehicle", "motor_vehicle", "motorcar")
        )
    )


def excluded_ways():
    with gzip.open(OSM) as source:
        return {
            way.get("id")
            for way in ET.parse(source).findall("way")
            if not accessible({t.get("k"): t.get("v") for t in way.findall("tag")})
        }


def boundary_role(a, b, bounds):
    """Classify directed perimeter crossings, including clipped roads just inside the edge."""
    west, south, east, north = bounds

    def distances(p):
        x, y = p
        return (x - west, y - south, east - x, north - y)

    def enters(p, q):
        near, far = min(distances(p)), min(distances(q))
        return -1000 <= near <= 165 and far > max(0, near + 8)

    return enters(a, b), enters(b, a)


SIGNAL_WAIT = 12


class PickupPool:
    def __init__(self, entries):
        pairs = [(i, w) for i, w in entries if w > 0]
        if not pairs:
            raise ValueError("No eligible roads for trip endpoints")
        self.ids, weights = zip(*pairs)
        self.cdf = list(accumulate(weights))

    def sample(self, rng):
        return self.ids[bisect_right(self.cdf, rng.random() * self.cdf[-1])]


def route_between(forward, reverse, origin, destination):
    """Bidirectional Dijkstra on directed edges. Each arc is a SUMO-approved turn."""
    if origin == destination:
        return None
    queues = ([(0, origin)], [(0, destination)])
    distances = ({origin: 0}, {destination: 0})
    parent = ({}, {})
    best, meeting = math.inf, None
    while queues[0] and queues[1]:
        a, b = queues[0][0][0], queues[1][0][0]
        if a + b >= best:
            break
        side = int(a > b)
        cost, u = heappop(queues[side])
        if cost > distances[side][u]:
            continue
        for v, step in (reverse if side else forward)[u]:
            new = cost + step
            if new >= distances[side].get(v, math.inf):
                continue
            distances[side][v] = new
            parent[side][v] = u
            heappush(queues[side], (new, v))
            candidate = new + distances[1 - side].get(v, math.inf)
            if candidate < best:
                best, meeting = candidate, v
    if meeting is None:
        return None
    road = [meeting]
    while road[-1] != origin:
        road.append(parent[0][road[-1]])
    road.reverse()
    while road[-1] != destination:
        road.append(parent[1][road[-1]])
    return tuple(road)


class CounterBudget:
    """A proposed trip crossing a counter must take an existing matching slot, never add one."""

    def __init__(self, base, markers, rng):
        self.markers = markers
        self.available = defaultdict(list)
        for car in base:
            signature = self.signature(car.find("route").get("edges").split())
            if signature:
                self.available[signature].append(car)
        for row in self.available.values():
            rng.shuffle(row)

    def signature(self, route):
        return tuple(edge for edge in route if edge in self.markers)

    def replace(self, route, speed):
        candidates = self.available.get(self.signature(route))
        if not candidates:
            return False
        car = candidates.pop()
        car.find("route").set("edges", " ".join(route))
        car.set("departSpeed", speed)
        return True


def edge_set(vehicles, lanes):
    """Union of recorded FCD road IDs, excluding SUMO's internal junctions."""
    base, extra, taxi = set(), set(), set()
    for v in vehicles:
        target = taxi if v["kind"] == "taxi" else extra if v["id"].startswith("d") else base
        for sample in v["track"]:
            edge = lanes[sample[1]]["edge"]
            if not edge.startswith(":"):
                target.add(edge)
    return base, extra, taxi


def restricted_ids(net):
    blocked = excluded_ways()
    return {
        e.getID()
        for e in net.getEdges()
        if e.allows("passenger") and blocked.intersection(_original_ways(e))
    }


def build_graph(net, activity, seed, restricted):
    west, south, east, north = map(float, BBOX.split(","))
    bounds = (*net.convertLonLat2XY(west, south), *net.convertLonLat2XY(east, north))
    roads = {
        e.getID(): e
        for e in net.getEdges()
        if not e.getFunction()
        and e.allows("passenger")
        and e.getSpeed() > 0
        and e.getID() not in restricted
    }
    forward = {i: [] for i in roads}
    reverse = {i: [] for i in roads}
    # Drivers have different preferences for signal delay, turns and slow local roads.
    profiles = [(forward, reverse)]
    for _ in range(2):
        profiles.append(({i: [] for i in roads}, {i: [] for i in roads}))
    rng = Random(f"street-cost-{seed}")
    for i, e in roads.items():
        signal = e.getToNode().getType().startswith("traffic_light")
        for neighbor, links in e.getAllowedOutgoing("passenger").items():
            j = neighbor.getID()
            if j not in roads or e.getFromNode() == neighbor.getToNode():
                continue
            directions = {link.getDirection() for link in links} - {"t", "T"}
            if not directions:
                continue
            turn = 0 if "s" in directions else 2 if directions.intersection({"r", "R"}) else 5
            free = neighbor.getLength() / neighbor.getSpeed()
            local = neighbor.getType() in {"highway.residential", "highway.living_street"}
            for (out, back), (wait, penalty) in zip(
                profiles, ((SIGNAL_WAIT, 1.3), (7, 1.6), (16, 1.1))
            ):
                cost = (free * (penalty if local else 1) + turn + wait * signal) * rng.uniform(
                    0.92, 1.08
                )
                out[i].append((j, cost))
                back[j].append((i, cost))
    pools = defaultdict(list)
    for i, e in roads.items():
        length = e.getLength()
        if length < 13:
            continue
        a, b = e.getShape()[0], e.getShape()[-1]
        kind = e.getType().removeprefix("highway.")
        if kind in {
            "trunk",
            "primary",
            "secondary",
            "tertiary",
            "trunk_link",
            "primary_link",
            "secondary_link",
        }:
            inbound, outbound = boundary_role(a, b, bounds)
            weight = sum(l.allows("passenger") for l in e.getLanes()) * min(e.getSpeed(), 22)
            if inbound and forward[i]:
                pools["in"].append((i, weight))
            if outbound and reverse[i]:
                pools["out"].append((i, weight))
        if kind not in {"residential", "living_street", "tertiary", "unclassified"}:
            continue
        start, end = activity((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        weight = min(135, length)
        if forward[i]:
            pools["start"].append((i, weight * start))
        if reverse[i]:
            pools["end"].append((i, weight * end))
    return roads, profiles, {k: PickupPool(pools[k]) for k in ("start", "end", "in", "out")}


def lead_time(car, net, markers):
    total = 0
    for i in car.find("route").get("edges").split():
        if i in markers:
            return total
        edge = net.getEdge(i)
        signal = edge.getToNode().getType().startswith("traffic_light")
        total += edge.getLength() / edge.getSpeed() + SIGNAL_WAIT * signal
    return None


def advance(planned, net, markers):
    count = 0
    for car, before in planned.items():
        if before is None:
            continue
        extra = lead_time(car, net, markers) - before
        if extra > 0:
            car.set("depart", f"{max(0, float(car.get('depart')) - extra):.2f}")
            count += 1
    return count


# From pool, to pool, minimum and maximum straight-line separation (metres).
TRIPS = {
    "through": ("in", "out", 2400, 7900),
    "inbound": ("in", "end", 650, 4900),
    "outbound": ("start", "out", 650, 4900),
    "local": ("start", "end", 360, 2400),
}


def disperse(net, records, rows, seed, restricted):
    from .activity import load
    from .volume import bridge_cores, regulate

    rates = settings()
    roads, profiles, pools = build_graph(net, load(net), seed, restricted)
    rng = Random(f"jamsil-district-{seed}")
    cores = bridge_cores(records, rows)
    markers = {r["edge"] for r in rows}
    budget = CounterBudget(records, markers, rng)
    planned = {car: lead_time(car, net, markers) for car in records}
    counts = dict(base=len(records), extra=0)
    summary = {"generated": counts, "rates_vph": rates, "types": {}}
    lengths = {i: e.getLength() for i, e in roads.items()}
    for category, (src, dst, lo, hi) in TRIPS.items():
        target = round(rates[category] * END_S / 3600)
        stats = summary["types"][category] = dict(requested=target, extra=0, replaced=0)
        for _ in range(target):
            # Bounded sampling: never join an unreachable pair with a straight line.
            for attempt in range(8):
                for _ in range(24):
                    i, j = pools[src].sample(rng), pools[dst].sample(rng)
                    straight = math.dist(roads[i].getShape()[0], roads[j].getShape()[-1])
                    if lo <= straight <= hi:
                        break
                else:
                    continue
                route = route_between(*rng.choice(profiles), i, j)
                if (
                    not route
                    or len(route) < 3
                    or sum(lengths[k] for k in route) > straight * 1.95 + 300
                ):
                    continue
                speed = "max" if src == "in" else "0"
                if budget.signature(route):
                    if not budget.replace(route, speed):
                        continue
                    stats["replaced"] += 1
                else:
                    car = ET.Element(
                        "vehicle",
                        id=f"d{category}_{stats['extra']}",
                        type="car",
                        depart=f"{rng.randrange(END_S * 100) / 100:.2f}",
                        departLane="best",
                        departSpeed=speed,
                    )
                    ET.SubElement(car, "route", edges=" ".join(route))
                    records.append(car)
                    stats["extra"] += 1
                    counts["extra"] += 1
                break
        stats["unrouted"] = target - stats["extra"] - stats["replaced"]
    summary["bridges"] = regulate(records, roads, cores, Random(f"merge-{seed}"))
    summary["signal_wait_s"] = SIGNAL_WAIT
    summary["advanced"] = advance(planned, net, markers)
    records.sort(key=lambda v: float(v.get("depart")))
    summary["distinct_routes"] = len({v.find("route").get("edges") for v in records})
    return summary
