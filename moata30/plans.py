"""Common road endpoints and traffic, then two counterfactual reservation plans."""

import random
from collections import defaultdict
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree

from .demand import assign, distance_band
from .roads import route_steps


class Router:
    def __init__(self, graph, curbs):
        self.graph = graph
        self.curbs = curbs
        self.nodes = {z: graph.index[c["edge"]] for z, c in curbs.items()}
        self.cost = {}
        self.inbound = {}
        self.outbound = {}
        # One pair of trees per curb suffices for any number of seeds.
        reverse = graph.matrix.transpose().tocsr()
        for z, i in self.nodes.items():
            self.cost[z], self.inbound[z] = dijkstra(reverse, indices=i, return_predecessors=True)
            _, self.outbound[z] = dijkstra(graph.matrix, indices=i, return_predecessors=True)

    def approach(self, i, zone):
        curb = self.curbs[zone]
        speed = self.graph.roads[self.nodes[zone]].speed
        return float(self.cost[zone][i]) + (curb["start"] + curb["end"]) / (2 * speed)

    def route(self, origin, zone, destination):
        i = self.nodes[zone]
        before = route_steps(self.inbound[zone], origin, i)
        after = route_steps(self.outbound[zone], destination, i)
        return before + after[-2::-1]


def map_rows(router, settings, requests, taxis):
    """Snap the actual departure and arrival ends, with no crossing of distance bands."""
    graph = router.graph
    targets = defaultdict(list)
    lo, hi = settings["taxi_range_m"]
    forbidden = set(router.nodes.values())
    for i in graph.active:
        r = graph.roads[i]
        if i in forbidden or not r.street or r.length < 12:
            continue
        if lo <= graph.radius(r.shape[0]) <= hi:
            targets["origin"].append(i)
        band = distance_band(settings, graph.radius(r.shape[-1]))
        if band is not None:
            targets[band].append(i)

    def snap(items, key, end, label):
        if not items:
            return {}
        candidates = targets[key]
        if not candidates:
            raise ValueError(f"No connected roads in {key} distance band")
        tree = cKDTree([graph.roads[i].shape[end] for i in candidates])
        _, rows = tree.query([graph.xy(v["lon"], v["lat"]) for v in items])
        return {v[label]: candidates[int(j)] for v, j in zip(items, rows)}

    destinations = {}
    for band in settings["distance_bands"]:
        destinations.update(
            snap([r for r in requests if r["band"] == band], band, -1, "request_id")
        )
    origins = snap(taxis, "origin", 0, "taxi_id")
    return origins, destinations


def make_pair(router, settings, requests, taxis):
    origins, destinations = map_rows(router, settings, requests, taxis)
    graph = router.graph
    travel = {taxi: {z: router.approach(i, z) for z in router.curbs} for taxi, i in origins.items()}
    result = {}
    for policy in ("nearest", "spread"):
        rows = assign(settings, requests, taxis, policy, travel)
        for row in rows:
            dest = destinations[row["request_id"]]
            last = graph.roads[dest]
            row["destination_edge"] = last.key
            row["destination_m"] = round(graph.radius(last.shape[-1]), 2)
            if row["status"] == "assigned":
                i = origins[row["taxi_id"]]
                first = graph.roads[i]
                row["origin_edge"] = first.key
                row["origin_m"] = round(graph.radius(first.shape[0]), 2)
                indices = router.route(i, row["zone"], dest)
                row["route"] = [graph.roads[n].key for n in indices]
        result[policy] = rows
    return result


def background(graph, settings, seed, level):
    """Stratify departures by hour. Global sampling can also draw a local edge."""
    rate = settings["background_vph"][level]
    fraction = settings["background_local_fraction"]
    if not 0 <= fraction <= 1 or rate < 0:
        raise ValueError("Invalid background rate")
    sources = [i for i in graph.active if graph.roads[i].length >= 12]
    local = [
        i
        for i in sources
        if graph.radius(graph.roads[i].shape[0]) <= settings["background_local_radius_m"]
    ]
    if rate and (not sources or (fraction and not local)):
        raise ValueError("No suitable background departure roads")
    rng = random.Random(f"moata30-cars-{seed}-{level}")
    matrix = graph.matrix
    rows = []
    for hour in range(0, settings["end_s"], 3600):
        duration = min(3600, settings["end_s"] - hour)
        count = round(rate * duration / 3600)
        for k in range(count):
            area = local if k < round(count * fraction) else sources
            i = rng.choice(area)
            route = [graph.roads[i].key]
            remain = rng.uniform(1200, 5500)
            while remain > 0 and len(route) < 90:
                options = [
                    int(j)
                    for j in matrix.indices[matrix.indptr[i] : matrix.indptr[i + 1]]
                    if graph.roads[j].usable and graph.roads[j].key not in route
                ]
                if not options:
                    break
                same = [
                    j
                    for j in options
                    if graph.roads[j].name and graph.roads[j].name == graph.roads[i].name
                ]
                i = rng.choice(same if same and rng.random() < 0.75 else options)
                route.append(graph.roads[i].key)
                remain -= graph.roads[i].length
            rows.append(
                dict(id=f"bg_{len(rows):06d}", depart=hour + rng.randrange(duration), route=route)
            )
    return sorted(rows, key=lambda r: r["depart"])
