"""Lane, signal and right-of-way limits of the actual map, used to plan drivable routes.

RoadGraph knows that a turn exists, not whether a car can reach its lane in time or how
many cars the turn can pass. Without this, planned routes crossed four lanes within 65 m,
sent far more cars through one left-turn lane than its green time allows, and led taxis
through median gaps shorter than a car. SUMO then resolved the jams by teleporting.

Everything is read from the network file of the run, so a changed signal plan changes
the limits as well. Saturation flows and gaps below are modelling assumptions, not
measurements. They only choose between routes. They never remove a car.
"""

from array import array
from collections import defaultdict, namedtuple
import gzip
import json
import math
from pathlib import Path
from xml.parsers import expat

import numpy as np
from scipy.sparse.csgraph import dijkstra

from .roads import passenger
from .trip_safety import CHANGE_M, Links, follow_lanes

SATURATION = 1800  # vehicles per hour of green and lane
PERMISSIVE = 0.3  # share of green left for a turn that must yield within it
UNSIGNALLED = {"M": 1800, "=": 600, "m": 500}  # by connection state, per lane
STOP_LINE = 300  # any other unsignalled state, e.g. a stop sign
STORAGE_M = 7.1  # vehicle length plus standstill gap, see live.VEHICLE
FULL = 0.9  # planned share of capacity above which another route is preferred
BIN_S = 900
CROSS_GAP_S, MERGE_GAP_S = 6.0, 4.5  # gap needed to cross, or to join one lane
WAIT_CAP_S = 300
TRAP_S = 120  # stopping there also blocks the road behind
WEAVE_S = 60
SIDE_S = 60  # per road class below the stream a side street must yield to
CYCLE_S = 150  # turn pockets of a short road fill once per signal cycle
SPILL_M = 150  # a queue on a shorter road reaches back within one cycle
NEAR_M = 1500  # merges this close to a curb are observed even off the planned routes
MAX_MERGES = 1200

Turn = namedtuple("Turn", "key pairs lanes capacity minor right trap")


class Turns:
    """Compact lane-level turns of the usable roads, in RoadGraph indices."""

    def __init__(self, path, graph):
        self.roads = graph.roads
        self.size = len(graph.roads)
        self._read(Path(path), graph.index)
        self._memo = {}
        self._release = {}
        self.width = [bin(r.lanes).count("1") for r in graph.roads]
        # The same turns ordered by entered road.
        self.by_target = np.argsort(self.keys % self.size, kind="stable")
        self.targets = (self.keys % self.size)[self.by_target]

    def _read(self, path, index):
        keys, first, last = array("q"), array("B"), array("B")
        capacity, flags = array("f"), array("B")
        self.junction = array("i", bytes(4 * self.size))
        names, signals = {}, {}
        program = None
        roads, n = self.roads, self.size

        def handle(name, a):
            nonlocal program
            if name == "connection":
                i, j = index.get(a["from"]), index.get(a["to"])
                if i is None or j is None or not passenger(a):
                    return
                f, t = int(a["fromLane"]), int(a["toLane"])
                if not roads[i].lanes >> f & 1 or not roads[j].lanes >> t & 1:
                    return
                state = a.get("state", "M")
                if "tl" in a:
                    greens, cycle = signals.get(a["tl"], ((), 0))
                    link = int(a["linkIndex"])
                    share = greens[link] / cycle if cycle and link < len(greens) else 0.5
                    flow = SATURATION * share
                else:
                    flow = UNSIGNALLED.get(state, STOP_LINE)
                keys.append(i * n + j)
                first.append(f)
                last.append(t)
                capacity.append(flow)
                minor = "tl" not in a and state != "M"
                flags.append(minor | (a.get("dir") in ("r", "R")) << 1)
            elif name == "phase" and program is not None:
                seconds, state = float(a["duration"]), a["state"]
                greens, cycle = signals[program]
                greens.extend([0.0] * (len(state) - len(greens)))
                for k, light in enumerate(state):
                    if light in "Gg":
                        greens[k] += seconds * (1 if light == "G" else PERMISSIVE)
                signals[program] = greens, cycle + seconds
            elif name == "tlLogic":
                program = a["id"]
                signals[program] = [], 0.0
            elif name == "edge" and "function" not in a:
                i = index.get(a["id"])
                if i is not None:
                    self.junction[i] = names.setdefault(a.get("to", ""), len(names))

        reader = expat.ParserCreate()
        reader.StartElementHandler = handle
        with gzip.open(path, "rb") as source:
            reader.ParseFile(source)
        order = np.argsort(np.frombuffer(keys, "q"), kind="stable") if keys else []
        self.keys = np.frombuffer(keys, "q")[order] if keys else np.empty(0, "q")
        self.first, self.last, self.flags = (
            np.frombuffer(v, "B")[order] if v else np.empty(0, "B") for v in (first, last, flags)
        )
        self.capacity = np.frombuffer(capacity, "f")[order] if capacity else np.empty(0, "f")

    def get(self, i, j):
        """The turn from road i to road j, or None if no lane allows it."""
        key = i * self.size + j
        if key in self._memo:
            return self._memo[key]
        lo, hi = np.searchsorted(self.keys, (key, key + 1))
        turn = None
        if lo < hi:
            pairs = tuple(zip(self.first[lo:hi].tolist(), self.last[lo:hi].tolist()))
            # A lane that fans out into several lanes still discharges only once.
            lanes = {}
            for (f, _), flow in zip(pairs, self.capacity[lo:hi].tolist()):
                lanes[f] = max(flow, lanes.get(f, 0))
            flags = int(self.flags[lo:hi].max())
            minor, right = bool(flags & 1), bool(flags & 2)
            trap = (
                minor
                and not right
                and self.roads[i].length < STORAGE_M
                and self.roads[j].rank == 1
            )
            turn = Turn(key, pairs, len(lanes), sum(lanes.values()), minor, right, trap)
        self._memo[key] = turn
        return turn

    def reach(self, path):
        """How many roads of this route can be driven without an impossible lane change.

        A car may enter the first road on any lane. Later it must get from the lane of
        one turn to the lane of the next within the road between them.
        """
        lanes = {k: 0.0 for k in range(self.roads[path[0]].lanes.bit_length())}

        def pairs():
            for n, (i, j) in enumerate(zip(path, path[1:])):
                turn = self.get(i, j)
                yield None if turn is None or (turn.trap and n) else turn.pairs

        return follow_lanes(pairs(), (self.roads[i].length for i in path[:-1]), lanes)

    def release(self, j, depth=4):
        """Most cars per hour that can leave road j again, an upper bound.

        A wide stop line does not help if two lanes feed it: past the first cars of a
        green, only the feeding lanes keep it supplied. A short road also cannot pass
        more than the roads right after it.
        """
        if depth == 4 and j in self._release:
            return self._release[j]
        lo, hi = np.searchsorted(self.keys, (j * self.size, (j + 1) * self.size))
        length = self.roads[j].length
        if lo == hi:
            result = float(SATURATION * self.width[j])
        else:
            lanes = {}
            for f, flow in zip(self.first[lo:hi].tolist(), self.capacity[lo:hi].tolist()):
                lanes[f] = max(flow, lanes.get(f, 0.0))
            flows = sorted(lanes.values(), reverse=True)
            result = sum(flows)
            if length < SPILL_M:
                a, b = np.searchsorted(self.targets, (j, j + 1))
                rows = self.by_target[a:b]
                feeding = len(set(zip(self.keys[rows].tolist(), self.first[rows].tolist())))
                if 0 < feeding < len(flows):
                    pockets = (len(flows) - feeding) * (length // STORAGE_M)
                    result = min(result, sum(flows[:feeding]) + pockets * 3600 / CYCLE_S)
                if depth:
                    after = set((self.keys[lo:hi] % self.size).tolist())
                    result = min(result, sum(self.release(k, depth - 1) for k in after))
        if depth == 4:
            self._release[j] = result
        return result

    def stands(self, j, vph, seconds):
        """Does the queue of this demand reach back over the whole road within the time?"""
        spare = (vph - self.release(j)) * seconds / 3600
        return spare > 0 and spare * STORAGE_M / self.width[j] >= self.roads[j].length

    def steps(self, path, slowdown, start=0.0):
        """(turn, entered road, seconds at which the turn is made) for Loads."""
        result = []
        clock = start
        for i, j in zip(path, path[1:]):
            clock += self.roads[i].travel * slowdown
            turn = self.get(i, j)
            if turn is not None:
                result.append((turn, j, clock))
        return result


class Loads:
    """Planned cars per turn and per entered road in 15-minute windows."""

    def __init__(self, turns):
        self.turns = turns
        self.turn = defaultdict(int)
        self.into = defaultdict(int)
        self.width = turns.width

    def add(self, steps, start, cars=1):
        for turn, j, t in steps:
            window = int((start + t) // BIN_S)
            self.turn[turn.key, window] += cars
            self.into[j, window] += cars

    def remove(self, steps, start):
        self.add(steps, start, -1)

    def excess(self, steps, start):
        """Total demand above the usable capacity if one more car took this route."""
        total = 0.0
        for turn, j, t in steps:
            window = int((start + t) // BIN_S)
            own = self.turn.get((turn.key, window), 0) + 1
            into = self.into.get((j, window), 0) + 1
            capacity = turn.capacity
            if turn.minor:
                # Cars already planned on the main road take the gaps of the merge.
                other = (into - own) / self.width[j] / BIN_S
                capacity *= math.exp(-other * CROSS_GAP_S)
                if self.turns.stands(j, into * 3600 / BIN_S, BIN_S):
                    capacity = 0.0  # nobody lets a yielding car into a standing queue
            share = own * 3600 / BIN_S / max(30.0, capacity)
            room = min(SATURATION * self.width[j], self.turns.release(j))
            entry = into * 3600 / BIN_S / max(30.0, room)
            total += max(0.0, share - FULL) + max(0.0, entry - FULL)
        return total

    def busiest_hour(self):
        """({entered road: vph}, {junction: vph with right of way}) of the busiest hour."""
        major = defaultdict(int)
        for (key, window), count in self.turn.items():
            i, j = divmod(key, self.turns.size)
            if not self.turns.get(i, j).minor:
                major[self.turns.junction[i], window] += count
        return tuple(_peak(rows) for rows in (self.into, major))


def _peak(rows):
    hours = defaultdict(int)
    for (key, window), count in rows.items():
        hours[key, window * BIN_S // 3600] += count
    result = {}
    for (key, _), count in hours.items():
        result[key] = max(count, result.get(key, 0))
    return result


def gap_wait(vph, gap):
    """Mean wait for a gap of this length in random traffic (Adams), capped."""
    q = vph / 3600
    if q <= 0:
        return 0.0
    x = min(50.0, q * gap)
    return min(WAIT_CAP_S, (math.exp(x) - x - 1) / q)


def turn_waits(graph, turns, loads):
    """({turn key: expected wait}, {turn key: avoidance}) where taxis would get stuck.

    Both are seconds and both steer the route. Only the first is time, for the ETA.
    """
    n = turns.size
    into, major = loads.busiest_hour()
    waits, avoid = defaultdict(float), defaultdict(float)
    ranks = [r.rank for r in turns.roads]
    stream = {}  # the largest road class that ends at each junction
    for i in graph.active:
        node = turns.junction[i]
        stream[node] = min(ranks[i], stream.get(node, 3))
    minor = np.unique(turns.keys[(turns.flags & 1) > 0])
    for key in minor.tolist():
        i, j = divmod(key, n)
        road = turns.roads[i]
        # Drivers leave a neighbourhood by its larger roads and signals, not by squeezing
        # out of an alley. Streets without another way out keep this turn.
        below = ranks[i] - stream.get(turns.junction[i], ranks[i])
        if below > 0:
            avoid[key] += SIDE_S * below
        short = road.length < STORAGE_M and ranks[j] == 1
        crossing, joining = major.get(turns.junction[i], 0), into.get(j, 0)
        if not (short or crossing or joining):
            continue
        turn = turns.get(i, j)
        if turns.stands(j, joining, 3600):
            wait = WAIT_CAP_S
        elif turn.right or road.kind.endswith("_link"):
            wait = gap_wait(joining / loads.width[j], MERGE_GAP_S)
        else:
            wait = gap_wait(crossing, CROSS_GAP_S)
        waits[key] = wait
        avoid[key] += TRAP_S * turn.trap
    # Turns out of short wide roads, seen from the approach that brings most lanes.
    matrix = graph.matrix
    before = matrix.transpose().tocsr()
    for i in graph.active:
        road = turns.roads[i]
        count = loads.width[i]
        if count < 3 or road.length >= CHANGE_M * (count - 1):
            continue
        entries = [turns.get(int(h), i) for h in _row(before, i)]
        entries = [t for t in entries if t is not None]
        if not entries:
            continue
        lanes = {t for _, t in max(entries, key=lambda t: (t.lanes, t.key)).pairs}
        for j in _row(matrix, i):
            turn = turns.get(i, int(j))
            if turn is None:
                continue
            changes = min(abs(f - lane) for f, _ in turn.pairs for lane in lanes)
            if changes * CHANGE_M > road.length:
                avoid[turn.key] += WEAVE_S
    return tuple({key: s for key, s in part.items() if s > 0} for part in (waits, avoid))


def _row(matrix, i):
    return matrix.indices[matrix.indptr[i] : matrix.indptr[i + 1]]


def link_graph(graph, turns, waits, avoid):
    """The routing graph with waits and avoidance kept apart from driving time."""
    matrix = graph.matrix
    n = turns.size
    keys = np.repeat(np.arange(n, dtype="i8"), np.diff(matrix.indptr)) * n + matrix.indices

    def per_turn(values):
        result = np.zeros(len(keys), "f4")
        for key, seconds in values.items():
            k = np.searchsorted(keys, key)
            if k < len(keys) and keys[k] == key:
                result[k] = seconds
        return result

    return Links(
        start=np.asarray(matrix.indptr, "i4"),
        to=np.asarray(matrix.indices, "i4"),
        cost=np.asarray(matrix.data, "f4"),
        wait=per_turn(waits),
        avoid=per_turn(avoid),
        minor=np.isin(keys, np.unique(turns.keys[(turns.flags & 1) > 0])),
        turn_key=turns.keys,
        turn_from=turns.first,
        turn_to=turns.last,
    )


def driving_time(links, tree, order):
    """Free-flow seconds along a routing tree. order: roads by distance from its root."""
    result = np.full(links.size, np.inf)
    for i in order:
        following = int(tree[i])
        if following < 0:
            result[i] = 0.0
        else:
            result[i] = result[following] + links.cost[links.arc(i, following)]
    return result


def merge_targets(graph, plan, destinations):
    """Roads that taxis join by yielding, first on planned rides, then near the curbs."""
    links = plan.links
    chosen = {}
    for zone, node in plan.node.items():
        for destination in sorted(destinations):
            metres = 0.0
            path = plan.from_curb(zone, destination) or []
            for i, j in zip(path, path[1:]):
                metres += float(plan.length[i])
                k = links.arc(i, j)
                if k is not None and links.minor[k]:
                    chosen[j] = min(metres, chosen.get(j, math.inf))
    result = sorted(chosen, key=lambda j: (chosen[j], j))
    curbs = [graph.roads[node].shape[0] for node in plan.node.values()]
    near = {}
    for j in np.unique(links.to[links.minor]).tolist():
        road = graph.roads[j]
        if j in chosen or not road.usable or road.rank > 2:
            continue
        distance = min(math.dist(road.shape[0], p) for p in curbs)
        if distance <= NEAR_M:
            near[j] = distance
    result += sorted(near, key=lambda j: (near[j], j))
    return [plan.keys[j] for j in result[:MAX_MERGES]]


def reroute_taxis(folder, graph, turns, loads):
    """Rebuild the taxi routing trees of a prepared run with the waits of blocked turns.

    The trees in routes.npz are built from free-flow times before background traffic is
    known. This runs afterwards, still before the input files are fingerprinted. Curbs,
    taxis, requests and destinations stay as they are. The delay-observation roads in
    fleet.json follow the new trees. Returns None if the folder has no taxi files.
    """
    folder = Path(folder)
    if not (folder / "routes.npz").is_file():
        return None
    from .dispatch import RoutePlan
    from .live import common_exit, observed_edges

    curbs = json.loads((folder / "curb_edges.json").read_text(encoding="utf-8"))
    fleet = json.loads((folder / "fleet.json").read_text(encoding="utf-8"))
    plan = RoutePlan.load(folder, curbs)
    if plan.keys != [r.key for r in graph.roads]:
        raise ValueError("택시 경로와 도로망의 도로 순서가 다릅니다.")
    waits, avoid = turn_waits(graph, turns, loads)
    plan.links = links = link_graph(graph, turns, waits, avoid)
    matrix = graph.matrix.copy()
    matrix.data += links.wait
    matrix.data += links.avoid
    reverse = matrix.transpose().tocsr()
    for zone, node in plan.node.items():
        cost, inbound = dijkstra(reverse, indices=node, return_predecessors=True)
        _, outbound = dijkstra(matrix, indices=node, return_predecessors=True)
        order = np.argsort(cost, kind="stable")[: int(np.isfinite(cost).sum())]
        # The ETA adds waits itself, together with observed delay.
        plan.cost[zone] = np.asarray(driving_time(links, inbound, order.tolist()), "f4")
        plan.inbound[zone] = np.asarray(inbound, "i4")
        plan.outbound[zone] = np.asarray(outbound, "i4")
    origins = [plan.index[x["edge"]] for x in fleet["taxis"]]
    destinations = [plan.index[r["destination"]["edge"]] for r in fleet["requests"]]
    exits = {zone: common_exit(plan, zone, set(destinations)) for zone in curbs}
    observed = observed_edges(plan, [*origins, *destinations], exits)
    merges = merge_targets(graph, plan, set(destinations))
    observed = list(dict.fromkeys(observed + merges))
    plan.save(folder)
    fleet.update(exits=exits, observed=observed)
    temporary = folder / "fleet.json.tmp"
    temporary.write_text(
        json.dumps(fleet, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(folder / "fleet.json")
    return dict(slow_turns=len(waits.keys() | avoid.keys()), observed_merges=len(merges))
