"""Turn TOPIS screenline counts into routed traffic and E1 comparisons.

Create moata30/data/topis_evening.json once with `python -m moata30.topis` (see
that module). Then, optionally, inspect the traffic without running SUMO:

    moata30/.venv/bin/python -B -m moata30.live_traffic --folder moata30/runs/traffic-check

After a run, print its observed/simulated comparison:

    moata30/.venv/bin/python -B -m moata30.live_traffic --summary moata30/runs/RUN_ID

prepare_traffic writes traffic.add.xml, to be listed in SUMO additional-files.
SUMO then writes traffic.xml next to it and traffic_summary reads that file.

Optional settings key "live_traffic" overrides DEFAULTS. Stations inside the core
keep their full counts. Outside it, outer_scale samples vehicles for an 8 GB Mac.
"""

import argparse
import bisect
from collections import defaultdict, namedtuple
import json
import math
from pathlib import Path
import random
from xml.etree import ElementTree as ET

from jamsil.flows import INBOUND

from .live_motion import SATURATION, Loads, Turns, reroute_taxis
from .plans import background
from .roads import point_at, project_on_lane
from .topis import HOURS, PROFILE, STATION, normalize

DEFAULTS = dict(core_radius_m=4000, core_scale=1.0, outer_scale=0.1, detector_period_s=300)
VERIFIED = {k: v for k, v in INBOUND.items() if k != "OLY"}
BIN = 150
CLOCK_START = 1800  # Simulation begins at 21:30.
MAX_SNAP_M = 125
OUTPUT = "traffic.xml"
PLAN = "traffic_plan.json"
TURN_WEIGHT = 0.3  # Modelling assumption, not a measured turning ratio.
SLOWDOWN = 1.25  # Expected travel time relative to free flow. Not a measured speed.
BACKWARD = -0.7  # Cosine between roads that run in opposite directions.
OPPOSITE_M = 60  # Opposite carriageways of one named road lie closer than this.


def load_profile(path=PROFILE):
    if not path.exists():
        raise FileNotFoundError(
            "TOPIS 집계가 없습니다. 먼저 실행하세요: "
            "moata30/.venv/bin/python -B -m moata30.topis --xlsx reports/moata30-opus/topis"
        )
    return json.loads(path.read_text(encoding="utf-8"))


def configuration(settings):
    given = settings.get("live_traffic", {})
    if set(given) - set(DEFAULTS):
        raise ValueError(f"알 수 없는 live_traffic 설정 {sorted(set(given) - set(DEFAULTS))}")
    config = {**DEFAULTS, **given}
    if not all(math.isfinite(v) and v >= 0 for v in config.values()):
        raise ValueError("교통량 배율과 반경은 0 이상이어야 합니다.")
    if config["detector_period_s"] <= 0 or CLOCK_START % config["detector_period_s"]:
        raise ValueError("검지 주기는 1800초의 약수여야 합니다.")
    if settings["end_s"] > 3 * 3600:
        raise ValueError("관측 집계는 21:30부터 0:30까지만 지원합니다.")
    return config


def hour_at(second):
    return HOURS[int((second + CLOCK_START) // 3600)]


# Matching -----------------------------------------------------------------


def names(graph):
    result = defaultdict(list)
    for i in graph.active:
        if graph.roads[i].name:
            result[normalize(graph.roads[i].name)].append(i)
    return result


def nearest(road, point, vector):
    """Distance, tangent cosine and whether the foot is inside the road."""
    best = None
    points = road.shape
    last = len(points) - 2
    for n, ((x, y), (u, v)) in enumerate(zip(points, points[1:])):
        dx, dy = u - x, v - y
        size = math.hypot(dx, dy)
        if not size:
            continue
        raw = ((point[0] - x) * dx + (point[1] - y) * dy) / size**2
        f = min(1, max(0, raw))
        gap = math.dist(point, (x + f * dx, y + f * dy))
        cosine = (dx * vector[0] + dy * vector[1]) / (size * math.hypot(*vector))
        inside = not (n == 0 and raw < 0) and not (n == last and raw > 1)
        if best is None or gap < best[0]:
            best = gap, cosine, inside
    return best


def match_direction(graph, candidates, point, vector, verified):
    found = []
    closest = math.inf
    for i in candidates:
        road = graph.roads[i]
        if road.kind.endswith("_link") or math.dist(point, road.shape[0]) > 500 + 2 * road.length:
            continue
        hit = nearest(road, point, vector)
        if hit is None or hit[1] < (0.75 if verified else 0.5):
            continue
        closest = min(closest, hit[0])
        if hit[0] <= MAX_SNAP_M:
            found.append((hit[0], road.key, i, hit[2]))
    if not found:
        return None, "125m 안에 같은 이름·방향의 승용차 도로 없음"
    found.sort()
    gap, _, node, inside = found[0]
    # Consecutive pieces of one road meet at their ends. Roads whose
    # perpendicular feet are both inside run side by side or on another deck.
    if not verified and any(
        other[3] and inside and other[0] - gap < 25 for other in found[1:]
    ):
        return None, "가까운 평행로·복층 후보가 모호함"
    road = graph.roads[node]
    s, _, _ = project_on_lane(road.shape, road.length, point)
    margin = min(5, road.length / 2)
    s = min(road.length - margin, max(margin, s))
    return dict(node=node, distance_m=round(gap, 1), offset=round(s, 2)), None


def match_station(graph, index, site, code=None):
    """Match both directions or neither. Never move counts onto another road."""
    road = normalize(site["road"])
    candidates = set(index.get(road, ()))
    if normalize(site["name"]).endswith("대교"):
        candidates.update(index.get(normalize(site["name"]), ()))
    if not candidates:
        return {}, "도로명이 일치하는 승용차 도로 없음"
    point = graph.xy(site["lon"], site["lat"])
    vectors = {}
    for direction, sign in (("inbound", 1), ("outbound", -1)):
        if code in VERIFIED:
            vectors[direction] = tuple(v * sign for v in VERIFIED[code])
        else:
            info = site["headings"][direction]
            if not info["vector"]:
                return {}, f"진행 방향 근거 없음: {info.get('evidence') or '미확인'}"
            vectors[direction] = info["vector"]
    if sum(a * b for a, b in zip(*vectors.values())) >= 0:
        return {}, "양방향의 방향 근거가 서로 반대가 아님"
    result = {}
    for direction, vector in vectors.items():
        found, reason = match_direction(
            graph, sorted(candidates), point, vector, code in VERIFIED
        )
        if found is None:
            return {}, reason
        result[direction] = found
    if result["inbound"]["node"] == result["outbound"]["node"]:
        return {}, "양방향이 같은 도로 구간에 연결됨"
    return result, None


# Routed volumes -----------------------------------------------------------


def quota(rates, end, rng):
    """Integer passages by 150 s. None is unobserved, which differs from zero."""
    phase = rng.random()
    total = 0.0
    result = []
    for start in range(0, end, BIN):
        rate = rates[hour_at(start)]
        if rate is None:
            result.append(None)
            continue
        before = math.floor(total + phase + 1e-9)
        total += rate * (min(end, start + BIN) - start) / 3600
        result.append(math.floor(total + phase + 1e-9) - before)
    return result


def bend(first, second):
    """Cosine between leaving one road and entering the next."""
    (a, b), (c, d) = first[-2:], second[:2]
    u, v = (b[0] - a[0], b[1] - a[1]), (d[0] - c[0], d[1] - c[1])
    size = math.hypot(*u) * math.hypot(*v)
    return (u[0] * v[0] + u[1] * v[1]) / size if size else 1.0


# steps: (turn, entered road, seconds from the counted passage), see live_motion.Loads.
Trip = namedtuple("Trip", "route lead passes pos steps")


class Walks:
    """Draw connected trips around a screenline with lane-weighted merges.

    With ``turns`` (live_motion.Turns) the weights use signal time and right of way,
    and a trip must also be drivable lane by lane.
    """

    def __init__(self, graph, screens, turns=None):
        self.graph = graph
        self.turns = turns
        self.screens = {s["node"]: k for k, s in enumerate(screens)}
        self.offsets = [s["offset"] for s in screens]
        self.forward = graph.matrix
        self.backward = graph.matrix.transpose().tocsr()

    def options(self, i, before):
        matrix = self.backward if before else self.forward
        here = self.graph.roads[i]
        rows = []
        for j in matrix.indices[matrix.indptr[i] : matrix.indptr[i + 1]]:
            j = int(j)
            road = self.graph.roads[j]
            if road.usable:
                rows.append((j, road))
        merging = before and any(r.kind.endswith("_link") for _, r in rows)
        result = []
        for j, road in rows:
            # At a merge, three main lanes and one ramp lane share traffic 3:1.
            lanes = bin(road.lanes).count("1")
            turn = self.turns and (self.turns.get(j, i) if before else self.turns.get(i, j))
            if turn:
                # One turn lane into a four-lane road carries one lane of traffic.
                lanes = min(lanes, max(0.02, turn.capacity / SATURATION))
            weight = lanes * (1, 0.3, 0.03)[road.rank - 1]
            if road.name and road.name == here.name and not merging:
                weight *= 4
            first, second = (road, here) if before else (here, road)
            # Turn shares are not observed. Most through traffic goes straight,
            # which also avoids overloading unsignalled left turns.
            cosine = bend(first.shape, second.shape)
            if cosine < 0.5:
                weight *= TURN_WEIGHT
            if cosine < BACKWARD or math.dist(first.shape[0], second.shape[-1]) < 12:
                weight *= 0.01  # A turnaround, retained only as a last resort.
            result.append((j, weight))
        return result

    def doubles_back(self, j, used):
        """Is this the opposite carriageway of a road already on the trip?

        A U-turn across a wide avenue leads to another road object 40 m away, so
        neither the used roads nor the end points of one turn reveal it.
        """
        road = self.graph.roads[j]
        (x, y), (u, v) = road.shape[0], road.shape[-1]
        if not road.name or (x, y) == (u, v):
            return False
        middle = point_at(road, road.length / 2)
        for i in used:
            other = self.graph.roads[i]
            if (
                other.name != road.name
                or math.dist(middle, other.shape[0]) > other.length * 1.1 + OPPOSITE_M
            ):
                continue
            hit = nearest(other, middle, (u - x, v - y))
            if hit and hit[0] < OPPOSITE_M and hit[1] < BACKWARD:
                return True
        return False

    def walk(self, start, before, metres, used, blocked, rng, strict=True):
        path = []
        i = start
        remain = metres
        while (remain > 0 or self.graph.roads[i].length < 20) and len(path) < 90:
            options = [
                (j, w)
                for j, w in self.options(i, before)
                if j not in used and not (blocked and j in self.screens)
            ]
            following = None
            while options and following is None:
                n = rng.choices(range(len(options)), [w for _, w in options])[0]
                j, _ = options.pop(n)
                if not (strict and self.doubles_back(j, used)):
                    following = j
            if following is None:
                break
            i = following
            used.add(i)
            path.append(i)
            remain -= self.graph.roads[i].length
        # A departure needs room for one vehicle.
        while path and self.graph.roads[path[-1]].length < 12:
            path.pop()
        return path

    def trip(self, index, node, blocked, rng, strict=True):
        used = {node}
        metres = rng.uniform(1000, 2500)
        before = self.walk(node, True, metres, used, blocked, rng, strict)
        after = self.walk(node, False, rng.uniform(1200, 3500), used, blocked, rng, strict)
        # Cars neither appear nor vanish on the road that is being counted.
        if not before or not after or before[-1] in self.screens or after[-1] in self.screens:
            return None
        path = before[::-1] + [node] + after
        if strict and self.turns and self.turns.reach(path) < len(path):
            return None
        # A first road of 2 km is entered where the drawn distance begins. Otherwise
        # the cars of every such trip queue up for one spot at its far end.
        first = self.graph.roads[path[0]]
        pos = sum(self.graph.roads[i].length for i in before) - metres
        pos = round(min(pos, first.length - 50), 1)
        if first.length < 100 or pos < 10:
            pos = 0.0
        clock, passes = 0.0, {}
        for i in path:
            road = self.graph.roads[i]
            if i in self.screens:
                k = self.screens[i]
                passes[k] = clock + self.offsets[k] / road.speed * SLOWDOWN
            clock += road.travel * SLOWDOWN
        lead = passes.pop(index)
        return Trip(
            [self.graph.roads[i].key for i in path],
            lead - pos / first.speed * SLOWDOWN,
            [(k, t - lead) for k, t in passes.items()],
            pos,
            self.turns.steps(path, SLOWDOWN, -lead) if self.turns else [],
        )

    def pools(self, index, node, size, rng):
        """Trips that pass other screenlines freely, then trips that avoid them."""
        for strict in (True, False):
            pools = []
            for blocked in (False, True):
                found = []
                for _ in range(3 * size):
                    trip = self.trip(index, node, blocked, rng, strict)
                    if trip:
                        found.append(trip)
                        if len(found) == size:
                            break
                pools.append(found)
            # Observed cars are never dropped because the map offers no better route.
            if any(pools):
                break
        return pools

    def repair(self, route, rng):
        """Keep a synthetic trip up to a loop or impossible turn, then drive on elsewhere."""
        path = [self.graph.index[key] for key in route]
        cut = self.turns.reach(path) if self.turns else len(path)
        for n in range(1, cut):
            if self.doubles_back(path[n], path[:n]):
                cut = n
                break
        if cut == len(path):
            return route
        metres = sum(self.graph.roads[i].length for i in path[cut:])
        for _ in range(8):
            tail = self.walk(path[cut - 1], False, metres, set(path[:cut]), True, rng)
            trial = path[:cut] + tail
            if tail and (not self.turns or self.turns.reach(trial) == len(trial)):
                return [self.graph.roads[i].key for i in trial]
        return route[:cut] if cut >= 2 else route


def relieve(drawn, pools, loads, stats, seed):
    """Reconsider trips that turned out overloaded once all traffic was known.

    A merge looks free to the first cars, before the main road fills up. Each such car
    may swap to another trip of its screenline that passes the same counted roads in the
    same 150 s windows, so no count, vehicle or hour changes. It may not be a clearly
    shorter trip either, which would only look like less congestion.
    """
    rng = random.Random(f"moata30-relief-{seed}")

    def windows(trip, when):
        return {j: int((when + t) // BIN) for j, t in trip.passes}

    def driven(trip):
        return trip.lead + trip.steps[-1][2] if trip.steps else 0.0

    for car, k, trip, when in drawn:
        loads.remove(trip.steps, when)
        excess, best = loads.excess(trip.steps, when), trip
        if excess:
            passed, least = windows(trip, when), 0.9 * driven(trip)
            options = [other for pool in pools[k] for other in pool]
            left = 16
            for other in rng.sample(options, len(options)):
                if (
                    other.lead > when
                    or driven(other) < least
                    or windows(other, when) != passed
                ):
                    continue
                left -= 1
                if left < 0:
                    break
                value = loads.excess(other.steps, when)
                if value < excess:
                    excess, best = value, other
                if not excess:
                    break
        loads.add(best.steps, when)
        row = stats[k]
        row["over_capacity"] = row.get("over_capacity", 0) + (excess > 0)
        if best is not trip:
            row["relieved"] = row.get("relieved", 0) + 1
            car.update(depart=round(when - best.lead, 1), route=best.route)
            car.pop("pos", None)
            if best.pos:
                car["pos"] = best.pos


def assign(graph, screens, end, seed, turns=None, loads=None):
    """Satisfy residual counts, charging a trip at every screenline it crosses.

    With ``loads`` (live_motion.Loads) each car takes the first drawn trip whose turns
    still have room, or else the least overloaded one. The counts do not change.
    """
    walks = Walks(graph, screens, turns)
    remaining, stats = [], []
    for s in screens:
        rng = random.Random(f"moata30-count-{seed}-{s['code']}-{s['direction']}")
        remaining.append(quota(s["rates"], end, rng))
        stats.append(dict(planned=dict.fromkeys(HOURS, 0), unfilled=0, warmup_omitted=0))
    cars, drawn, drawn_from = [], [], {}

    def available(k, second):
        """Return a residual window, or -1 if this passage needs no deduction."""
        n = int(second // BIN)
        if not 0 <= n < len(remaining[k]):
            return -1
        for m in (n, n + 1, n - 1):
            if not 0 <= m < len(remaining[k]):
                continue
            if remaining[k][m] is None:
                if m == n:
                    return -1
            elif remaining[k][m] > 0:
                return m
        return None

    order = sorted(
        range(len(screens)),
        key=lambda k: (-sum(v or 0 for v in remaining[k]), screens[k]["code"], k),
    )
    for k in order:
        total = sum(v or 0 for v in remaining[k])
        if not total:
            continue
        screen = screens[k]
        rng = random.Random(f"moata30-routes-{seed}-{screen['code']}-{screen['direction']}")
        size = min(100, max(16, total // 20))
        pools = walks.pools(k, screen["node"], size, rng)
        for n in range(len(remaining[k])):
            for _ in range(remaining[k][n] or 0):
                when = min(end, (n + rng.random()) * BIN)
                early = False
                best = None
                for trip in (
                    rng.choice(pool)
                    for pool in pools
                    for _ in range(8 if pool else 0)
                ):
                    if when < trip.lead:
                        early = True
                        continue
                    windows = [(j, available(j, when + t)) for j, t in trip.passes]
                    if any(m is None for _, m in windows):
                        continue
                    excess = loads.excess(trip.steps, when) if loads else 0
                    if best is None or excess < best[0]:
                        best = excess, trip, windows
                    if not excess:
                        break
                if best is None:
                    stats[k]["warmup_omitted" if early else "unfilled"] += 1
                    continue
                excess, trip, windows = best
                remaining[k][n] -= 1
                stats[k]["planned"][hour_at(n * BIN)] += 1
                for j, m in windows:
                    if m >= 0:
                        remaining[j][m] -= 1
                        stats[j]["planned"][hour_at(m * BIN)] += 1
                car = dict(depart=round(when - trip.lead, 1), route=trip.route)
                if trip.pos:
                    car["pos"] = trip.pos
                cars.append(car)
                if loads:
                    loads.add(trip.steps, when)
                    drawn.append((car, k, trip, when))
                    drawn_from[k] = pools
    if loads:
        relieve(drawn, drawn_from, loads, stats, seed)
    cars.sort(key=lambda c: c["depart"])
    for n, car in enumerate(cars):
        car["id"] = f"bg_obs_{n:06d}"
    return cars, stats


def outside_screens(route, edges):
    """Keep only the part of a synthetic trip before an observed road."""
    stop = next((n for n, edge in enumerate(route) if edge in edges), len(route))
    return route[:stop] if stop >= 2 else None


# Public interface ---------------------------------------------------------


def _write_loops(path, graph, screens, period):
    root = ET.Element("additional")
    for s in screens:
        road = graph.roads[s["node"]]
        s["detectors"] = []
        for i in range(road.lanes.bit_length()):
            if not road.lanes >> i & 1:
                continue
            key = f"e1_{s['code']}_{s['direction']}_{i}"
            ET.SubElement(
                root,
                "inductionLoop",
                id=key,
                lane=f"{road.key}_{i}",
                pos=str(s["offset"]),
                period=str(period),
                file=OUTPUT,
                friendlyPos="true",
            )
            s["detectors"].append(key)
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def find_screens(graph, settings, profile, config):
    index = names(graph)
    screens, unmatched, used = [], [], {}
    for code, reason in profile["excluded"].items():
        if STATION.fullmatch(code):
            unmatched.append(dict(station=code, reason=reason))
    for code, site in sorted(
        profile["stations"].items(), key=lambda v: (v[0] not in VERIFIED, v[0])
    ):
        radius = graph.radius(graph.xy(site["lon"], site["lat"]))
        if radius > settings["radius_m"]:
            unmatched.append(dict(station=code, reason="하차 반경 밖"))
            continue
        matched, reason = match_station(graph, index, site, code)
        clash = {used[m["node"]] for m in matched.values() if m["node"] in used}
        if clash:
            matched, reason = {}, f"같은 도로 구간에 {'·'.join(sorted(clash))} 연결됨"
        if not matched:
            unmatched.append(dict(station=code, name=site["name"], reason=reason))
            continue
        core = radius < config["core_radius_m"] or code in VERIFIED
        scale = config["core_scale" if core else "outer_scale"]
        means = {d: {h: site["hours"][d][h]["mean"] for h in HOURS} for d in matched}
        for direction, found in matched.items():
            used[found["node"]] = code
            observed = means[direction]
            demand, basis = observed, "TOPIS"
            if all(v is None for v in observed.values()):
                basis = "missing"
                if code == "D-39":
                    # As in the 5 km model: equal five-lane carriageways, a scenario.
                    demand = means["outbound" if direction == "inbound" else "inbound"]
                    basis = "opposite_assumed"
            road = graph.roads[found["node"]]
            x, y = point_at(road, found["offset"])
            screens.append(
                dict(
                    found,
                    code=code,
                    direction=direction,
                    name=site["name"],
                    label=site["directions"][direction],
                    heading=(
                        "5km 검증 방향"
                        if code in VERIFIED
                        else site["headings"][direction].get("evidence")
                    ),
                    edge=road.key,
                    x=round(x, 1),
                    y=round(y, 1),
                    area="core" if core else "outer",
                    scale=scale,
                    basis=basis,
                    observed_vph=observed,
                    days={h: site["hours"][direction][h]["days"] for h in HOURS},
                    rates={h: None if v is None else v * scale for h, v in demand.items()},
                )
            )
    return screens, unmatched


def prepare_traffic(graph, settings, seed, level, folder, net_path):
    """Return (vehicles, summary) and write E1 definitions without running SUMO."""
    config = configuration(settings)
    profile = load_profile()
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    screens, unmatched = find_screens(graph, settings, profile, config)
    turns = Turns(net_path, graph)
    loads = Loads(turns)
    walks = Walks(graph, screens, turns)
    edges = {s["edge"] for s in screens}
    synthetic, removed, repaired = [], 0, 0
    for row in background(graph, settings, seed, level):
        route = outside_screens(row["route"], edges)
        if route is None:
            removed += 1
            continue
        fixed = walks.repair(route, random.Random(f"moata30-repair-{seed}-{row['id']}"))
        repaired += fixed != route
        synthetic.append(dict(row, route=fixed))
        steps = turns.steps([graph.index[key] for key in fixed], SLOWDOWN)
        loads.add(steps, row["depart"])
    cars, stats = assign(graph, screens, settings["end_s"], seed, turns, loads)
    taxi_routes = reroute_taxis(folder, graph, turns, loads)
    _write_loops(folder / "traffic.add.xml", graph, screens, config["detector_period_s"])
    rows = []
    for screen, stat in zip(screens, stats):
        rows.append({**{k: v for k, v in screen.items() if k != "node"}, **stat})
    summary = dict(
        source=profile.get("source"),
        source_sha256=profile["source_sha256"],
        network=Path(net_path).name,
        config=config,
        end_s=settings["end_s"],
        matched_sites=len({s["code"] for s in screens}),
        matched_directions=len(screens),
        core_directions=sum(s["area"] == "core" for s in screens),
        vehicles=dict(
            observed_routes=len(cars),
            synthetic=len(synthetic),
            total=len(cars) + len(synthetic),
            synthetic_removed=removed,
        ),
        unfilled=sum(s["unfilled"] for s in stats),
        warmup_omitted=sum(s["warmup_omitted"] for s in stats),
        routing=dict(
            synthetic_repaired=repaired,
            over_capacity=sum(s.get("over_capacity", 0) for s in stats),
            relieved=sum(s.get("relieved", 0) for s in stats),
            taxi_slow_turns=taxi_routes and taxi_routes["slow_turns"],
            taxi_observed_merges=taxi_routes and taxi_routes["observed_merges"],
        ),
        unmatched=unmatched,
        note=(
            "핵심부는 core_scale, 외곽은 outer_scale 표본. level은 미관측 합성 통행에만 적용. "
            "경기도와 결측 방향은 합성 통행이며 TOPIS에는 속도 실측이 없음."
        ),
    )
    (folder / PLAN).write_text(
        json.dumps(dict(summary, sites=rows), ensure_ascii=False, allow_nan=False, indent=1) + "\n",
        encoding="utf-8",
    )
    vehicles = cars + synthetic
    vehicles.sort(key=lambda r: (r["depart"], r["id"]))
    return vehicles, summary


def _intervals(path, period):
    """Stream complete detector periods. Return {loop: {begin: (count, speed)}}."""
    result = defaultdict(dict)
    for _, item in ET.iterparse(path):
        if item.tag == "interval":
            begin, end = float(item.get("begin")), float(item.get("end"))
            if abs(end - begin - period) < 0.01:
                key, count = item.get("id"), int(item.get("nVehContrib"))
                if begin in result[key] or count < 0:
                    raise ValueError(f"E1 관측 중복 또는 오류 {key} {begin}")
                result[key][begin] = count, float(item.get("speed", "-1"))
            item.clear()
    return result


def traffic_summary(folder):
    """Compare complete E1 periods with the prorated observation and scaled target."""
    folder = Path(folder)
    plan = json.loads((folder / PLAN).read_text(encoding="utf-8"))
    result = dict(
        available=False,
        matched_sites=plan["matched_sites"],
        matched_directions=plan["matched_directions"],
        compared_directions=0,
        observed=None,
        target=None,
        simulated=None,
        ratio=None,
        hours={},
        sites=[],
        vehicles=plan["vehicles"],
        unmatched_sites=len(plan["unmatched"]),
        config=plan["config"],
        note=(
            "observed는 관측 시간당 평균을 완전 집계 시간에 맞춘 대수, target은 표본 배율 적용값, "
            "simulated는 택시를 포함한 E1 통과 대수. speed_kmh는 모의값이며 실측 비교가 아님."
        ),
    )
    try:
        data = _intervals(folder / OUTPUT, plan["config"]["detector_period_s"])
    except (FileNotFoundError, ET.ParseError) as error:
        result["reason"] = f"E1 결과를 읽을 수 없음: {type(error).__name__}"
        return result
    period = plan["config"]["detector_period_s"]
    totals = {h: dict(observed=0.0, target=0.0, simulated=0) for h in HOURS}
    compared = set()
    for site in plan["sites"]:
        loops = [data.get(key, {}) for key in site["detectors"]]
        begins = set.intersection(*(set(v) for v in loops)) if loops else set()
        hours = {}
        for hour in HOURS:
            chosen = [b for b in begins if hour_at(b) == hour]
            samples = [loop[b] for loop in loops for b in chosen]
            count = sum(n for n, _ in samples)
            measured = [(n, v) for n, v in samples if n and v >= 0]
            weight = sum(n for n, _ in measured)
            covered = len(chosen) * period
            mean = site["observed_vph"][hour]
            seen = None if mean is None or not chosen else mean * covered / 3600
            hours[hour] = dict(
                covered_s=covered,
                days=site["days"][hour],
                observed=None if seen is None else round(seen, 1),
                target=None if seen is None else round(seen * site["scale"], 1),
                simulated=count if chosen else None,
                speed_kmh=round(3.6 * sum(n * v for n, v in measured) / weight, 1)
                if weight
                else None,
            )
            if seen is not None:
                compared.add((site["code"], site["direction"]))
                totals[hour]["observed"] += seen
                totals[hour]["target"] += seen * site["scale"]
                totals[hour]["simulated"] += count
        keep = ("code", "direction", "name", "label", "edge", "x", "y", "area", "scale", "basis")
        result["sites"].append(dict({k: site[k] for k in keep}, hours=hours))
    if compared:
        observed, target, simulated = (
            sum(t[k] for t in totals.values()) for k in ("observed", "target", "simulated")
        )
        result.update(
            available=True,
            compared_directions=len(compared),
            observed=round(observed, 1),
            target=round(target, 1),
            simulated=simulated,
            ratio=round(simulated / target, 3) if target else None,
            hours={h: {k: round(v, 1) for k, v in t.items()} for h, t in totals.items()},
        )
    return result


def main():
    from .demand import load_settings
    from .live_network import ensure_live_map
    from .roads import RoadGraph

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--folder", type=Path, help="새 점검 폴더. SUMO는 실행하지 않음")
    mode.add_argument("--summary", type=Path, help="완료한 실행 폴더의 E1 비교 출력")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--level", choices=["low", "normal", "high"], default="normal")
    args = parser.parse_args()
    if args.summary:
        print(json.dumps(traffic_summary(args.summary), ensure_ascii=False, indent=2))
        return
    settings = load_settings()
    load_profile()
    args.folder.mkdir(parents=True, exist_ok=False)
    path, _ = ensure_live_map(settings)
    seed = settings["seed"] if args.seed is None else args.seed
    vehicles, summary = prepare_traffic(
        RoadGraph(path, settings), settings, seed, args.level, args.folder, path
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    departures = [v["depart"] for v in vehicles]
    for start in range(0, settings["end_s"], 1800):
        count = bisect.bisect_left(departures, start + 1800) - bisect.bisect_left(departures, start)
        print(f"{start:>5}초부터 30분 출발 {count}대")


if __name__ == "__main__":
    main()
