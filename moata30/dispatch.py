"""Choose a curb and taxi from the state observable now. No SUMO dependency.

``RoutePlan`` keeps only the arrays of the routing trees, so the full road graph
need not stay in memory beside SUMO. Road indices are positions in ``keys``.
"""

import math
from pathlib import Path

import numpy as np

from .trip_safety import Links

JAM_MEMORY_S = 180  # longer than one signal cycle, so a red light is not a jam
JAM_SPEED = 2.5  # m/s
CANDIDATES = 8  # nearest usable taxis examined per curb
HEADWAY_S = 2.0  # discharge time of one queued car
DELAY_CAP_S = 300.0  # one halted road must not produce an unbounded ETA
EXIT_CAP_S = 60.0


class RoutePlan:
    ARRAYS = ("length", "travel", "lane", "radius", "wait")

    def __init__(self, keys, curbs, arrays, trees):
        self.keys = keys
        self.index = {key: i for i, key in enumerate(keys)}
        self.curbs = curbs
        self.node = {zone: self.index[c["edge"]] for zone, c in curbs.items()}
        for name in self.ARRAYS:
            setattr(self, name, arrays[name])
        self.cost, self.inbound, self.outbound = trees
        self.links = None  # trip_safety.Links once the background traffic is known

    @classmethod
    def from_router(cls, router, settings):
        """Copy the trees out of plans.Router and mark roads usable for waiting."""
        graph = router.graph
        n = len(graph.roads)
        lo, hi = settings["taxi_range_m"]
        radius = np.full(n, np.nan, "f4")
        wait = np.zeros(n, bool)
        curb_nodes = set(router.nodes.values())
        for i in graph.active:
            road = graph.roads[i]
            # UTM scale differs from the ellipsoid by far less than this margin.
            if math.dist(road.shape[0], graph.center) > hi * 1.02:
                continue
            radius[i] = graph.radius(road.shape[0])
            wait[i] = (
                road.street and road.length >= 30 and i not in curb_nodes and lo <= radius[i] <= hi
            )
        arrays = dict(
            length=np.array([r.length for r in graph.roads], "f4"),
            travel=np.array([r.travel for r in graph.roads], "f4"),
            lane=np.array([int(r.lane.rsplit("_", 1)[1]) for r in graph.roads], "i2"),
            radius=radius,
            wait=wait,
        )
        trees = (
            {z: np.asarray(v, "f4") for z, v in router.cost.items()},
            {z: np.asarray(v, "i4") for z, v in router.inbound.items()},
            {z: np.asarray(v, "i4") for z, v in router.outbound.items()},
        )
        return cls([r.key for r in graph.roads], router.curbs, arrays, trees)

    def save(self, folder):
        folder = Path(folder)
        (folder / "edges.txt").write_text("\n".join(self.keys), encoding="utf-8")
        data = {name: getattr(self, name) for name in self.ARRAYS}
        for zone in self.curbs:
            data["cost_" + zone] = self.cost[zone]
            data["in_" + zone] = self.inbound[zone]
            data["out_" + zone] = self.outbound[zone]
        if self.links is not None:
            data.update(self.links.arrays())
        np.savez(folder / "routes.npz", **data)

    @classmethod
    def load(cls, folder, curbs):
        folder = Path(folder)
        keys = (folder / "edges.txt").read_text(encoding="utf-8").split("\n")
        with np.load(folder / "routes.npz", allow_pickle=False) as data:
            arrays = {name: data[name] for name in cls.ARRAYS}
            trees = tuple({z: data[kind + z] for z in curbs} for kind in ("cost_", "in_", "out_"))
            links = Links.read(data)
        plan = cls(keys, curbs, arrays, trees)
        plan.links = links
        return plan

    @staticmethod
    def _follow(tree, start, end):
        path = [int(start)]
        while path[-1] != end:
            following = int(tree[path[-1]])
            if following < 0 or len(path) > len(tree):
                return None
            path.append(following)
        return path

    def to_curb(self, i, zone):
        return self._follow(self.inbound[zone], i, self.node[zone])

    def from_curb(self, zone, destination):
        path = self._follow(self.outbound[zone], destination, self.node[zone])
        return path and path[::-1]

    def names(self, path):
        return [self.keys[i] for i in path]

    def speed(self, i):
        return float(self.length[i] / self.travel[i])

    def base_cost(self, i, pos, zone):
        """Free-flow seconds to the berth, or infinity if it is already behind the car."""
        curb, node = self.curbs[zone], self.node[zone]
        middle = (curb["start"] + curb["end"]) / 2
        if i == node:
            # Leave room to brake. Beyond this point the car would need a loop.
            return (middle - pos) / self.speed(i) if pos <= curb["start"] - 50 else math.inf
        done = min(1.0, max(0.0, pos / float(self.length[i])))
        return float(self.cost[zone][i] - self.travel[i] * done) + middle / self.speed(node)

    def eta(self, i, pos, zone, traffic):
        """Seconds to the berth with observed delay on the actual route."""
        base = self.base_cost(i, pos, zone)
        path = self.to_curb(i, zone) if math.isfinite(base) else None
        if path is None:
            return None
        node = self.node[zone]
        extra = traffic.curb_delay(zone)
        if i == node:
            extra *= 1 - pos / self.curbs[zone]["end"]
        for j, following in zip(path, path[1:]):
            share = 1 - min(1.0, max(0.0, pos / float(self.length[j]))) if j == i else 1
            # A slow road already shows the wait at its end, so take the larger.
            wait = self.links.expected_wait(j, following) if self.links else 0.0
            extra += max(traffic.delay(j) * share, wait)
        return dict(eta_s=base + extra, delay_s=extra, path=path)

    def resting_place(self, i, home_radius, taxi_id):
        """A legal parking road on the way back towards the nearest curb.

        Returns (path, position), a one-road path if the car can wait where it is,
        or None if no road on either route lies in the waiting ring.
        """
        if self.wait[i]:
            return [int(i)], None
        for zone in sorted(self.curbs, key=lambda z: float(self.cost[z][i])):
            path = self.to_curb(i, zone) or []
            places = [k for k, j in enumerate(path) if k and self.wait[j]]
            if places:
                k = min(places, key=lambda k: abs(float(self.radius[path[k]]) - home_radius))
                length = float(self.length[path[k]])
                spread = sum(map(ord, taxi_id)) * 37 % 101 / 100
                return path[: k + 1], round(10 + (length - 20) * spread, 1)
        return None


def can_turn(plan, i, pos, speed, planned_next, new_next):
    """Near a junction the car is committed to its current turn."""
    remaining = float(plan.length[i]) - pos
    return remaining >= max(25.0, 4 * speed) or planned_next == new_next


class Traffic:
    """Smoothed delay on observed approach and exit roads, plus the curb queue."""

    def __init__(self, plan, exits, memory_s=30):
        self.plan = plan
        self.exits = {zone: [plan.index[e] for e in edges] for zone, edges in exits.items()}
        self.gain = 1 / memory_s
        self.slow_gain = 1 / max(memory_s, JAM_MEMORY_S)
        self.mean = {}
        self.steady = {}
        self.queue = {zone: 0 for zone in plan.curbs}
        self.egress = {zone: 0.0 for zone in plan.curbs}

    def observe(self, edges, queues):
        """edges: {id: (mean speed, vehicles)}, queues: {zone: halted cars not bound for it}."""
        for key, (speed, count) in edges.items():
            i = self.plan.index[key]
            free = self.plan.speed(i)
            now = min(free, speed) if count and speed >= 0 else free
            old = self.mean.get(i, free)
            self.mean[i] = old + (now - old) * self.gain
            old = self.steady.get(i, free)
            self.steady[i] = old + (now - old) * self.slow_gain
        self.queue.update(queues)

    def jammed(self, i):
        """A queue that outlasts signal cycles. Roads without observations are not jammed."""
        speed = self.steady.get(i)
        return speed is not None and speed < min(JAM_SPEED, 0.5 * self.plan.speed(i))

    def left_berth(self, zone, seconds):
        self.egress[zone] += 0.3 * (max(0.0, seconds) - self.egress[zone])

    def delay(self, i):
        if i not in self.mean:
            return 0.0
        slow = float(self.plan.length[i]) / max(0.3, self.mean[i])
        return min(DELAY_CAP_S, max(0.0, slow - float(self.plan.travel[i])))

    def curb_delay(self, zone):
        # The halted cars already slow this road, so take the larger, never the sum.
        node, curb = self.plan.node[zone], self.plan.curbs[zone]
        share = min(1.0, curb["end"] / float(self.plan.length[node]))
        return max(self.delay(node) * share, self.queue[zone] * HEADWAY_S)

    def exit_delay(self, zone):
        # Measured egress already contains any spill-back from the common exit.
        ahead = sum(self.delay(i) for i in self.exits.get(zone, ()))
        return min(EXIT_CAP_S, max(ahead, self.egress[zone]))


def project_berths(now, slots, jobs, dwell_s, exit_s):
    """When does each berth become free, given real occupancy and later reservations?

    jobs: dicts with key, order, parked, boarded_s, arrive_s, ready_s. Parked cars keep
    their berth until they physically leave. Others take the first free berth in order.
    Returns (sorted free times, {key: (arrive, board)}).
    """
    free = [float(now)] * slots
    planned = {}
    parked = sorted((j for j in jobs if j["parked"]), key=lambda j: j["order"])
    coming = sorted((j for j in jobs if not j["parked"]), key=lambda j: j["order"])
    used = 0
    for job in parked + coming:
        if job["parked"] and used < slots:
            k, used = used, used + 1
        else:
            k = min(range(slots), key=free.__getitem__)
        arrive = now if job["parked"] else max(now, job["arrive_s"], free[k])
        if job["boarded_s"] is not None:
            board = job["boarded_s"]
        else:
            board = max(arrive, job["ready_s"])
        free[k] = max(now, board + dwell_s) + exit_s
        planned[job["key"]] = (arrive, board)
    return sorted(free), planned


def choose(now, request, taxis, berths, settings):
    """Earliest feasible boarding among observed taxis and berths.

    request: an object with walks, zone (already fixed or None) and curb_s.
    taxis: {zone: [(taxi_id, eta dict or None, rejection or None)]}.
    berths: {zone: sorted free times}. Returns (best or None, candidate records).
    """
    records = []
    best = None
    for zone in sorted(berths):
        walk = request.walks[zone]
        if request.zone is not None and request.zone != zone:
            continue
        if not 0 <= walk <= settings["max_walk_s"]:
            records.append(dict(zone=zone, taxi_id=None, rejected="walk_limit", walk_s=walk))
            continue
        ready = now + walk if request.curb_s is None else max(now, request.curb_s)
        if not taxis.get(zone):
            records.append(dict(zone=zone, taxi_id=None, rejected="no_taxi", walk_s=walk))
        for taxi_id, trip, rejected in taxis.get(zone, ()):
            row = dict(zone=zone, taxi_id=taxi_id, walk_s=walk)
            if rejected or trip is None:
                records.append(dict(row, rejected=rejected or "unreachable"))
                continue
            arrival = now + trip["eta_s"]
            score = round(max(ready, arrival, berths[zone][0]), 1)
            row.update(
                eta_s=round(trip["eta_s"], 1),
                delay_s=round(trip["delay_s"], 1),
                berth_free_s=round(berths[zone][0], 1),
                board_s=score,
                rejected=None,
            )
            records.append(row)
            rank = (score, walk, taxi_id, zone)
            if best is None or rank < best[0]:
                best = rank, row
    return (best[1] if best else None), records
