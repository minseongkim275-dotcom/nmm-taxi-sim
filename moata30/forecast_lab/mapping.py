"""지도에서 한 번만 정하는 것들: 택시 경로 비용, 관측 도로, 대기장, 가능한 하차 도로.

기존 reroute_taxis는 그 실행의 미래 교통 계획과 전체 호출의 목적지로 경로 비용과 관측 도로를
다시 만든다. 여기서는 자유 통행 비용과 고정된 권역만 쓰므로 시나리오·시드·호출을 받지 않는다.
"""

import json
import math
from pathlib import Path
import random
import shutil
import tempfile

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

from . import config, registry

VERSION = "map.v1"
DROPS = 300  # 거리 권역마다 남기는 하차 도로 수
SAMPLE = 200  # 합류 관측 도로를 고를 때 쓰는 고정 목적지 수
LOT_M, LOT_SLOTS = 64.0, 8
SOURCES = ("mapping.py", "registry.py", "../live.py", "../live_motion.py", "../dispatch.py", "../plans.py", "../roads.py")


def base_settings():
    from ..concert import concert_settings

    settings = concert_settings(11)
    settings.update(warmup_s=900, demand_s=4500, drain_s=1800, end_s=7200)
    return settings


def key(net=registry.NET):
    here = Path(__file__).resolve().parent
    parts = dict(net=registry.sha256(net), version=VERSION, code={n: registry.sha256(here / n) for n in SOURCES})
    return config.digest(parts)[:16]


def ensure(root, net=registry.NET):
    """Folder with the frozen map products of this exact network and code."""
    folder = Path(root) / "maps" / key(net)
    if (folder / "map.json").is_file():
        saved = json.loads((folder / "map.json").read_text(encoding="utf-8"))
        for name, digest in saved["files"].items():
            if registry.sha256(folder / name) != digest:
                raise ValueError(f"지도 산출물이 바뀌었습니다. {folder / name}")
        return folder
    folder.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=folder.name + ".", dir=folder.parent))
    try:
        build(temporary, net)
        try:
            temporary.rename(folder)
        except OSError:
            if not (folder / "map.json").is_file():
                raise
            return ensure(root, net)  # 다른 작업자가 먼저 만들었다
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    return folder


def build(folder, net):
    from .. import live, live_motion
    from ..demand import distance_band
    from ..dispatch import RoutePlan
    from ..plans import Router
    from ..roads import RoadGraph

    table = registry.verify(net)
    settings = base_settings()
    graph = RoadGraph(net, settings)
    curbs = graph.curbs(settings)
    for zone, curb in curbs.items():
        z = registry.ZONES[zone]
        if (curb["lane"], curb["start"], curb["end"]) != (z["lane"], z["start"], z["end"]):
            raise ValueError(f"{zone} 정차 위치가 등록표와 다릅니다.")
    plan = RoutePlan.from_router(Router(graph, curbs), settings)
    turns = live_motion.Turns(net, graph)
    # 배경 교통을 넣지 않은 부하. 평시 신호·합류 규칙만 비용에 남는다.
    waits, avoid = live_motion.turn_waits(graph, turns, live_motion.Loads(turns))
    plan.links = links = live_motion.link_graph(graph, turns, waits, avoid)
    matrix = graph.matrix.copy()
    matrix.data += links.wait
    matrix.data += links.avoid
    reverse = matrix.transpose().tocsr()
    for zone, node in plan.node.items():
        cost, inbound = dijkstra(reverse, indices=node, return_predecessors=True)
        _, outbound = dijkstra(matrix, indices=node, return_predecessors=True)
        order = np.argsort(cost, kind="stable")[: int(np.isfinite(cost).sum())]
        plan.cost[zone] = np.asarray(live_motion.driving_time(links, inbound, order.tolist()), "f4")
        plan.inbound[zone] = np.asarray(inbound, "i4")
        plan.outbound[zone] = np.asarray(outbound, "i4")

    def reachable(i):
        return all(math.isfinite(plan.cost[z][i]) and plan.outbound[z][i] >= 0 for z in curbs)

    rng = random.Random(VERSION)
    waits_at = [int(i) for i in np.flatnonzero(plan.wait) if reachable(i)]
    busy = {e for x in registry.ENTRANCES.values() for e in x["allowed_edges"]}
    drops, nodes = {}, []
    for band in settings["distance_bands"]:
        found = [
            i for i in graph.active
            if graph.roads[i].street and graph.roads[i].length >= 30 and graph.roads[i].key not in busy
            and distance_band(settings, graph.radius(graph.roads[i].shape[-1])) == band and reachable(i)
        ]  # fmt: skip
        found = sorted(rng.sample(found, min(DROPS, len(found))))
        drops[band] = [live.drop_stop(graph, settings, graph.roads[i], band) for i in found]
        nodes += found
    fixed = sorted(rng.sample(nodes, min(SAMPLE, len(nodes))))
    exits = {z: live.common_exit(plan, z, set(fixed)) for z in curbs}
    observed = live.observed_edges(plan, waits_at, exits)
    observed = list(dict.fromkeys(observed + live_motion.merge_targets(graph, plan, set(fixed))))
    lots = {z: _lot(graph, plan, z, waits_at, busy) for z in curbs}
    crowd = [
        i for i in graph.active
        if graph.roads[i].usable and graph.roads[i].rank <= 2 and graph.roads[i].length >= 60
        and 250 <= graph.radius(graph.roads[i].shape[0]) <= 900 and graph.roads[i].key not in busy and reachable(i)
    ]  # fmt: skip
    plan.save(folder)
    live.write(folder / "curb_edges.json", curbs)
    files = {n: registry.sha256(folder / n) for n in ("routes.npz", "edges.txt", "curb_edges.json")}
    live.write(
        folder / "map.json",
        dict(
            version=VERSION, registry=table, exits=exits, observed=observed, lots=lots, drops=drops,
            waits=[dict(edge=plan.keys[i], radius_m=round(float(plan.radius[i]), 1)) for i in waits_at],
            crowd=[graph.roads[i].key for i in sorted(rng.sample(crowd, min(8, len(crowd))))],
            cost_basis="자유 통행 시간과 신호·합류 규칙. 그 실행의 배경 교통과 호출은 쓰지 않음.",
            files=files,
        ),
    )  # fmt: skip


def _lot(graph, plan, zone, waits_at, busy):
    """A hypothetical off-road waiting area on the approach most waiting roads use."""
    from ..trip_safety import follow_lanes

    count = {}
    for i in waits_at[:: max(1, len(waits_at) // 400)]:
        for j in plan.to_curb(i, zone) or []:
            count[j] = count.get(j, 0) + 1
    best = None
    for j, n in count.items():
        road, cost = graph.roads[j], float(plan.cost[zone][j])
        if road.key in busy or road.length < LOT_M + 60 or not road.lanes & 1 or not 20 <= cost <= 240:
            continue
        path = plan.to_curb(j, zone)
        end = round(min(road.length - 30, LOT_M + 30), 2)
        lengths = [road.length - end, *(float(plan.length[i]) for i in path[1:-1])]
        pairs = (plan.links.pairs(a, b) for a, b in zip(path, path[1:]))
        if follow_lanes(pairs, lengths, {0: 0.0}) != len(path):
            continue
        rank = -n, cost, road.key
        if best is None or rank < best[0]:
            best = rank, dict(
                id=f"STAGE-{zone}", zone_id=zone, edge=road.key, lane=0, start=round(end - LOT_M, 2), end=end,
                pos=end, slots=LOT_SLOTS, free_flow_to_stand_s=round(cost), hypothetical=True,
            )  # fmt: skip
    if best is None:
        raise ValueError(f"{zone} 대기장을 둘 도로가 없습니다.")
    return best[1]


class Paths:
    """Shortest legal routes between any two roads, on the frozen free-flow costs."""

    def __init__(self, plan):
        links = plan.links
        self.plan = plan
        cost = np.asarray(links.cost, "f8") + links.wait + links.avoid
        self.matrix = csr_matrix((cost, links.to, links.start), shape=(links.size, links.size))
        self.trees = {}

    def _tree(self, i):
        if i not in self.trees:
            if len(self.trees) >= 128:
                self.trees.pop(next(iter(self.trees)))
            cost, before = dijkstra(self.matrix, indices=i, return_predecessors=True)
            self.trees[i] = cost.astype("f4"), before.astype("i4")
        return self.trees[i]

    def resting(self, i, home_radius, taxi_id):
        """(path, position) of a waiting road that is near and close to the car's home ring."""
        cost = self._tree(i)[0]
        places = np.flatnonzero(self.plan.wait & np.isfinite(cost))
        places = places[places != i]
        if not len(places):
            return None
        # 250 m 어긋남을 60초 주행과 같게 본다. 가정값
        score = cost[places] + np.abs(self.plan.radius[places] - home_radius) * 60 / 250
        for k in np.argsort(score, kind="stable")[:20]:
            j = int(places[k])
            path = self.between(i, j)
            if path and self.plan.to_curb(j, next(iter(self.plan.curbs))):
                spread = sum(map(ord, taxi_id)) * 37 % 101 / 100
                return path, round(10 + (float(self.plan.length[j]) - 20) * spread, 1)
        return None

    def between(self, i, j):
        before = self._tree(i)[1]
        if i == j:
            return self._loop(i)
        path = [int(j)]
        while path[-1] != i:
            k = int(before[path[-1]])
            if k < 0:
                return None
            path.append(k)
        return path[::-1]

    def _loop(self, i):
        lo, hi = self.matrix.indptr[i], self.matrix.indptr[i + 1]
        options = [p for n in self.matrix.indices[lo:hi] if n != i for p in [self.between(int(n), i)] if p]
        return [i, *min(options, key=self.seconds)] if options else None

    def seconds(self, path):
        """Driving time from the end of the first road to the end of the last."""
        links = self.plan.links
        total = 0.0
        for a, b in zip(path, path[1:]):
            k = links.arc(a, b)
            total += float(links.cost[k] + links.wait[k])
        return total
