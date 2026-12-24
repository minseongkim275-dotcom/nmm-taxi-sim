"""Remove the junction layouts that leave yielding cars standing across other lanes.

SUMO lets a car with right of way drive past one that stopped in its path to
yield. Collisions and forced moves then follow from the layout, not the traffic.
Five layouts were traced from the 30 km run. Each rule needs local evidence, and
keeps every approach and every permitted from/to movement except weaving turns:

- cores: an unsignalled crossing ringed by separate stop-line signals. Queues at
  the exit signals stand inside the crossing. Its signal moves to the crossing.
  Crossings joined by a pocket shorter than a car then share one stage plan.
- weaving: a left turn from a parallel ramp across the main road it is joining.
- shared lanes: a side road's right turn into lanes the main road already feeds.
- forks: lanes that split over 30 m or more, so two paths overlap side by side.
  Lanes are assigned before the fork. Its outline stays, because a shorter one
  moves the overlap to ordinary lanes, where SUMO no longer checks it at all.
- clearance: no time to clear between greens that cross each other.

Signal timing here is a model value. None of it was observed at 22h.
"""

from collections import defaultdict
from copy import deepcopy
from itertools import combinations, product
import math
from xml.etree import ElementTree as ET

from jamsil.official import apply as official
from jamsil.official.load import angle_difference

from .roads import passenger

KEYS = ("from", "to", "fromLane", "toLane")
STUB_M = 15  # A stop line this close belongs to the crossing, not to a road section.
FORK_M = 30
CHANGE_M = 40  # Road needed for one lane change before the next stop line.
APART_M = 2.2  # Paths closer than a car's width and a small margin overlap.
CAR_M = 5
CLEARING_MPS = 8  # Cars that start late in the green cross below the speed limit.
YELLOW_S = 3
MAX_CLEARANCE_S = 3
MIN_DONOR_S = 15


def _key(link):
    return tuple(link.get(k) for k in KEYS)


def _points(text):
    return [tuple(map(float, p.split(",")[:2])) for p in text.split()]


def _shape(lane):
    return _points(lane.get("shape"))


def _path(link):
    """Path through the junction, as drawn by netconvert. None if it was not surveyed."""
    return _points(link.get("path")) if link.get("path") else None


def _gap(p, q):
    """Smallest distance between two lines, 0 if they cross."""

    def side(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    def reach(c, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        size = dx * dx + dy * dy
        t = ((c[0] - a[0]) * dx + (c[1] - a[1]) * dy) / size if size else 0
        t = min(1, max(0, t))
        return math.dist(c, (a[0] + t * dx, a[1] + t * dy))

    best = math.inf
    for a, b in zip(p, p[1:]):
        for c, d in zip(q, q[1:]):
            if side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0:
                return 0
            best = min(best, reach(a, c, d), reach(b, c, d), reach(c, a, b), reach(d, a, b))
    return best


def _bearing(a, b):
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360


def _axis_gap(a, b):
    gap = abs(a - b) % 180
    return min(gap, 180 - gap)


class Roads:
    """Lookups over the small survey tree. Links between plain edges only."""

    def __init__(self, root):
        self.edges = {}
        self.lanes = {}
        self.into, self.out = defaultdict(set), defaultdict(set)
        for e in root.findall("edge"):
            name = e.get("id")
            self.edges[name] = e
            self.into[e.get("to")].add(name)
            self.out[e.get("from")].add(name)
            for lane in e.findall("lane"):
                if passenger(lane.attrib):
                    self.lanes[name, lane.get("index")] = lane
        self.driven = {name for name, _ in self.lanes}
        self.junctions = {j.get("id"): j for j in root.findall("junction")}
        self.links = [
            c
            for c in root.findall("connection")
            if passenger(c.attrib) and c.get("from") in self.edges and c.get("to") in self.edges
        ]
        self.at = defaultdict(list)
        self.controlled = defaultdict(list)
        for c in self.links:
            self.at[self.node(c)].append(c)
            if c.get("tl"):
                self.controlled[c.get("tl")].append(c)

    def node(self, link):
        return self.edges[link.get("from")].get("to")

    def ends(self, link):
        """Stop line and first point of the receiving lane, None if not drivable."""
        a = self.lanes.get((link.get("from"), link.get("fromLane")))
        b = self.lanes.get((link.get("to"), link.get("toLane")))
        return (_shape(a)[-1], _shape(b)[0]) if a is not None and b is not None else None

    def position(self, node):
        j = self.junctions[node]
        return float(j.get("x")), float(j.get("y"))

    def arrival(self, edge):
        points = _shape(next(v for (e, _), v in self.lanes.items() if e == edge))
        return _bearing(*points[-2:])

    def length(self, edge):
        return float(self.edges[edge].find("lane").get("length"))

    def complete(self, node):
        """The survey is cut at a radius. Never judge a junction with missing roads."""
        j = self.junctions.get(node)
        if j is None:
            return False
        listed = {v.rsplit("_", 1)[0] for v in j.get("incLanes", "").split()}
        return bool(listed) and listed <= self.into[node]

    def reaches(self, sources, target, without=()):
        after = defaultdict(set)
        for c in self.links:
            if _key(c) not in without:
                after[c.get("from")].add(c.get("to"))
        seen, queue = set(sources), list(sources)
        while queue:
            edge = queue.pop()
            if edge == target:
                return True
            fresh = after[edge] - seen
            seen |= fresh
            queue.extend(fresh)
        return False


def _signalled(j):
    return j.get("type", "").startswith("traffic_light")


def signal_cores(roads):
    """Crossings whose only signals are stop lines on short stubs of two roads."""
    found, claims = {}, defaultdict(set)
    for name, j in roads.junctions.items():
        if j.get("type") not in ("priority", "priority_stop", "right_before_left"):
            continue
        if not roads.complete(name):
            continue
        center = roads.position(name)
        near = {}
        for edge in (roads.into[name] | roads.out[name]) & roads.driven:
            if roads.length(edge) > STUB_M:
                continue
            e = roads.edges[edge]
            other = e.get("from") if e.get("to") == name else e.get("to")
            if other == name or not roads.complete(other):
                continue
            if not _signalled(roads.junctions[other]):
                continue
            links = roads.at[other]
            # A stop line controls nothing but traffic entering or leaving here.
            touching = all(
                roads.edges[c.get("from")].get("from") == name
                or roads.edges[c.get("to")].get("to") == name
                for c in links
            )
            programs = {c.get("tl") for c in links}
            alone = len(programs) == 1 and all(
                p and all(roads.node(c) == other for c in roads.controlled[p]) for p in programs
            )
            if links and touching and alone:
                near[other] = _bearing(center, roads.position(other)) % 180
        arrivals = [roads.arrival(e) for e in roads.into[name] & roads.driven]
        crossing = any(_axis_gap(a, b) >= 45 for a in arrivals for b in arrivals)
        if crossing and any(_axis_gap(a, b) >= 45 for a in near.values() for b in near.values()):
            found[name] = sorted(near)
            for other in near:
                claims[other].add(name)
    # A stop line between two crossings gives no evidence for either of them.
    return {k: v for k, v in sorted(found.items()) if all(len(claims[s]) == 1 for s in v)}


def weaving_turns(roads, skip=()):
    """Left turns from a ramp across two or more lanes of the road it runs beside."""
    rows = []
    for node, links in sorted(roads.at.items(), key=lambda v: str(v[0])):
        if node in skip or node not in roads.junctions or _signalled(roads.junctions[node]):
            continue
        if not roads.complete(node):
            continue
        through = defaultdict(list)
        for c in links:
            if c.get("dir") == "s" and roads.ends(c):
                through[c.get("from")].append(c)
        for turn in links:
            source, target = turn.get("from"), turn.get("to")
            if turn.get("dir") not in ("l", "L") or turn.get("state") != "m":
                continue
            onward = {c.get("to") for c in through[source]}
            stays = any(
                c.get("fromLane") == turn.get("fromLane") for c in through[source]
            )
            if not onward or not stays or not roads.ends(turn):
                continue
            for main, straight in through.items():
                crossed = [c for c in straight if c.get("to") in onward]
                proper = any(
                    c.get("from") == main and c.get("to") == target and c.get("dir") in ("l", "L")
                    for c in links
                )
                if main == source or not proper:
                    continue
                if len({c.get("fromLane") for c in crossed}) < 2:
                    continue
                heading = roads.arrival(main)
                if angle_difference(heading, roads.arrival(source)) > 30:
                    continue
                inner = max(crossed, key=lambda c: int(c.get("fromLane")))
                (ax, ay), (bx, by) = roads.ends(turn)[0], roads.ends(inner)[0]
                dx, dy = math.sin(math.radians(heading)), math.cos(math.radians(heading))
                if dx * (ay - by) - dy * (ax - bx) >= 0:  # Already left of the main road.
                    continue
                # Drivers must still be able to get there by another local route.
                if roads.reaches(onward, target, {_key(turn)}):
                    rows.append(turn)
                    break
    return rows


def shared_lanes(roads, skip=()):
    """Yielding right turns into lanes with a priority stream, if a free lane remains."""
    rows = []
    for node, links in sorted(roads.at.items(), key=lambda v: str(v[0])):
        if node in skip or node not in roads.junctions or _signalled(roads.junctions[node]):
            continue
        if not roads.complete(node):
            continue
        groups = defaultdict(list)
        for c in links:
            if c.get("dir") in ("r", "R") and c.get("state") == "m":
                groups[c.get("from"), c.get("fromLane"), c.get("to")].append(c)
        for (source, _, target), turns in groups.items():
            taken = {
                c.get("toLane")
                for c in links
                if c.get("to") == target and c.get("from") != source and c.get("state") == "M"
            }
            blocked = [c for c in turns if c.get("toLane") in taken]
            # Later lane changes need room before the next stop line.
            if blocked and len(blocked) < len(turns) and roads.length(target) >= 40:
                rows.extend(blocked)
    return rows


def _fork_gap(roads, node):
    ends = [roads.ends(c) for c in roads.at[node]]
    return max((math.dist(*e) for e in ends if e), default=0)


def _overlaps(links):
    """Number of path pairs on which two cars side by side would touch."""
    count = 0
    for a, b in combinations(links, 2):
        if a.get("fromLane") == b.get("fromLane"):
            count += 1
        elif _path(a) and _path(b):
            count += _gap(_path(a), _path(b)) < APART_M
    return count


def _outside(roads, node):
    """Lane pairs of different roads after the fork that run into each other."""
    lanes = [(e, _shape(v)) for (e, _), v in roads.lanes.items() if e in roads.out[node]]
    return sum(a[0] != b[0] and _gap(a[1], b[1]) < APART_M for a, b in combinations(lanes, 2))


def _assign(roads, source, links):
    """Turns to drop so that as few paths as possible overlap, or None and the reason.

    Every road stays reachable and a road fed by several lanes keeps at least two.
    A lane is given up only if there is room to change lanes before and after.
    """
    if not all(_path(c) for c in links):
        return None, "교차로 내부 선형을 확인하지 못함"
    before_m = roads.length(source)
    if before_m < CHANGE_M:
        return None, "진입 도로가 짧아 미리 차로를 바꿀 수 없음"
    targets = defaultdict(list)
    options = defaultdict(list)
    for c in links:
        targets[c.get("to")].append(c)
        options[c.get("fromLane")].append(c)
    # The lanes of a short road lead to different turns or queues at the next stop line.
    fixed = [c for to, rows in targets.items() if roads.length(to) < CHANGE_M for c in rows]
    choices = []
    for rows in options.values():
        subsets = (s for n in range(1, len(rows) + 1) for s in combinations(rows, n))
        choices.append([s for s in subsets if all(c in s for c in rows if c in fixed)])
    if math.prod(map(len, choices)) > 5000:
        return None, "가능한 차로 배정이 너무 많음"
    heading = roads.arrival(source)

    def near(rows, kept, name, room):
        lanes = [int(c.get(name)) for c in kept]
        return all(min(abs(int(c.get(name)) - v) for v in lanes) * CHANGE_M <= room for c in rows)

    def allowed(kept):
        for to, rows in targets.items():
            left = [c for c in rows if c in kept]
            feeding = [len({c.get("fromLane") for c in v}) for v in (rows, left)]
            if feeding[1] < min(2, feeding[0]):
                return False
            if not near(rows, left, "fromLane", before_m):
                return False
            if not near(rows, left, "toLane", roads.length(to)):
                return False
        return True

    best = None
    for combo in product(*choices):
        kept = [c for rows in combo for c in rows]
        if allowed(kept):
            bend = sum(angle_difference(heading, _bearing(*roads.ends(c))) for c in kept)
            score = _overlaps(kept), -len(kept), round(bend, 3)
            if best is None or score < best[0]:
                best = score, kept
    if best is None or best[0][0] >= _overlaps(links):
        return None, "분리하면 필요한 직진·회전 차로를 잃음"
    return [c for c in links if c not in best[1]], None


def separate_forks(roads, actions=(), skip=()):
    """Lane use before pure forks where sibling paths overlap for 30 m or more."""
    gone = {_key(a) for a in actions if a.tag == "delete"}
    added = {a.get("from") for a in actions if a.tag == "connection" and not a.get("contPos")}
    rows = {}
    for node, links in sorted(roads.at.items(), key=lambda v: str(v[0])):
        if node in skip or node not in roads.junctions or _signalled(roads.junctions[node]):
            continue
        incoming = roads.into[node]
        if not roads.complete(node) or len(incoming) != 1 or not incoming <= roads.driven:
            continue
        links = [c for c in links if _key(c) not in gone]
        lanes = [c.get("fromLane") for c in links]
        before = _fork_gap(roads, node)
        if len(set(lanes)) == len(lanes) or before < FORK_M:
            continue
        if any(c.get("dir") not in ("s", "r", "R", "l", "L") for c in links):
            continue
        if not all(map(roads.ends, links)):
            continue
        source = next(iter(incoming))
        center, heading = roads.position(node), roads.arrival(source)
        if any(angle_difference(heading, _bearing(center, roads.ends(c)[1])) > 40 for c in links):
            continue
        if source in added:
            dropped, reason = None, "같은 접근로에 다른 연결 보정이 있음"
        else:
            dropped, reason = _assign(roads, source, links)
        kept = [c for c in links if c not in (dropped or ())]
        rows[node] = dict(
            before_m=round(before, 1),
            delete=[list(_key(c)) for c in dropped or ()],
            roads=sorted({c.get("to") for c in links}),
            conflicts_before=_overlaps(links),
            conflicts_after=_overlaps(kept),
            outside_before=_outside(roads, node),
            reason=reason,
        )
    return rows


def stop_turnarounds(roads, actions):
    """U-turns wait at their stop line too, as left turns already do."""
    changed = {_key(a) for a in actions}
    count = 0
    for c in roads.links:
        if c.get("dir") == "t" and c.get("via") and _key(c) not in changed:
            ET.SubElement(actions, "connection", dict(zip(KEYS, _key(c))), contPos="0")
            count += 1
    return count


def plan(root, actions):
    """Append turn edits to actions. Return (node edits, plan for confirm)."""
    roads = Roads(root)
    cores = signal_cores(roads)
    skip = set(cores) | {s for v in cores.values() for s in v}
    present = {_key(a) for a in actions}
    deleted = {}
    for name, rows in (
        ("weaving", weaving_turns(roads, skip)),
        ("shared_lanes", shared_lanes(roads, skip)),
    ):
        rows = [c for c in rows if _key(c) not in present]
        deleted[name] = [dict(junction=roads.node(c), link=list(_key(c))) for c in rows]
        for c in rows:
            ET.SubElement(actions, "delete", dict(zip(KEYS, _key(c))))
            present.add(_key(c))
    forks = separate_forks(roads, actions, skip)
    for row in forks.values():
        for link in row["delete"]:
            ET.SubElement(actions, "delete", dict(zip(KEYS, link)))
    nodes = ET.Element("nodes")
    for core, stops in cores.items():
        ET.SubElement(nodes, "node", id=core, type="traffic_light", tlType="static")
        for stop in stops:
            ET.SubElement(nodes, "node", id=stop, type="priority")
    return nodes, dict(cores=cores, forks=forks, **deleted)


def confirm(root, planned):
    """Compare the plan with the network netconvert actually wrote."""
    roads = Roads(root)
    links = {_key(c) for c in roads.links}
    cores, forks, held = [], [], []
    for core, stops in planned["cores"].items():
        own = roads.at[core]
        done = bool(own) and all(c.get("tl") for c in own)
        done = done and not any(c.get("tl") for s in stops for c in roads.at[s])
        cores.append(dict(junction=core, stop_lines=stops, applied=done))
    for node, row in planned["forks"].items():
        own = roads.at[node]
        found = dict(
            junction=node,
            length_m=row["before_m"],
            conflicts_before=row["conflicts_before"],
            conflicts_after=_overlaps(own),
            outside_before=row["outside_before"],
            outside_after=_outside(roads, node),
        )
        if not row["delete"]:
            held.append(dict(found, reason=row["reason"]))
            continue
        done = not links & {tuple(v) for v in row["delete"]}
        done = done and {c.get("to") for c in own} == set(row["roads"])
        done = done and all(map(_path, own))
        done = done and found["conflicts_after"] <= row["conflicts_after"]
        done = done and found["outside_after"] <= found["outside_before"]
        forks.append(dict(found, removed=row["delete"], applied=done))
    result = dict(signal_cores=cores, long_forks=forks, held_forks=held)
    for name in ("weaving", "shared_lanes"):
        result[name] = [
            dict(row, applied=tuple(row["link"]) not in links) for row in planned[name]
        ]
    return result


# Signal timing --------------------------------------------------------------


def prime_cycles(root, cores, sites, signals):
    """Give new controllers a cycle from which the measured one is reachable.

    official.retime() changes greens by at most a factor of two. That suits the
    two phases of a former stop line, but not a full crossing of 90 s.
    """
    places = [(s["id"], official.xy(s["lon"], s["lat"])) for s in sites]
    report = {}
    for logic, center in official.controllers(root):
        if logic.get("id") not in cores:
            continue
        near = sorted((math.dist(center, p), key) for key, p in places)
        if not near or near[0][0] > 30 or len(near) > 1 and near[1][0] - near[0][0] < 5:
            continue
        cycle = signals.get(near[0][1], {}).get("cycle_s")
        phases = logic.findall("phase")
        if not cycle or official.retime(deepcopy(phases), cycle) is not None:
            continue
        total = sum(float(p.get("duration")) for p in phases)
        middle = round(math.sqrt(total * cycle))
        trial = deepcopy(phases)
        if official.retime(trial, middle) is None or official.retime(trial, cycle) is None:
            continue
        official.retime(phases, middle)
        report[logic.get("id")] = dict(site=near[0][1], from_s=total, via_s=middle, cycle_s=cycle)
    return report


def _foes(roads):
    return {
        name: {r.get("index"): r.get("foes") for r in j.findall("request")}
        for name, j in roads.junctions.items()
    }


def _request(link):
    """SUMO numbers a junction's requests like its first internal lanes."""
    edge, lane = link.get("via", "_-1_0").rsplit("_", 2)[1:]
    return int(edge) + int(lane) if edge.isdigit() else None


def _linked(roads, cores):
    """Groups of crossings joined by roads too short to be a section of their own."""
    pockets = {
        e
        for e in roads.driven
        if roads.edges[e].get("from") in cores
        and roads.edges[e].get("to") in cores
        and roads.edges[e].get("from") != roads.edges[e].get("to")
        and roads.length(e) <= STUB_M
    }
    group = {}
    for e in sorted(pockets):
        a, b = roads.edges[e].get("from"), roads.edges[e].get("to")
        merged = group.get(a, {a}) | group.get(b, {b})
        group.update({node: merged for node in merged})
    return pockets, sorted({tuple(sorted(v)) for v in group.values()})


def _stage_plan(roads, foes, group, pockets, logics, measured):
    """One plan for all signals of a group. Returns ({tls: tlLogic}, report).

    A movement into a pocket opens only together with every way out of it. Each
    stage holds movements without any conflict. When a stage ends, the ways out
    stay green until the last car that entered has left.
    """
    own = [c for node in group for c in roads.at[node]]
    if not all(c.get("tl") and c.get("linkIndex") for c in own):
        raise ValueError("신호 없는 연결이 있음")
    moves = defaultdict(list)
    for c in own:
        moves[c.get("tl"), int(c.get("linkIndex"))].append(c)
    names = sorted({name for name, _ in moves})
    sizes = {n: len(logics[n].find("phase").get("state")) for n in names}
    if set(moves) != {(n, i) for n in names for i in range(sizes[n])}:
        raise ValueError("도로 연결로 확인되지 않은 신호가 있음")
    if any(roads.node(c) not in group for n in names for c in roads.controlled[n]):
        raise ValueError("신호기가 다른 교차로도 제어함")
    if any(logics[n].get("type") != "static" for n in names):
        raise ValueError("고정식 신호가 아님")
    if any(str(_request(c)) not in foes[roads.node(c)] or not roads.ends(c) for c in own):
        raise ValueError("연결의 상충 정보를 확인하지 못함")

    def run(c):
        points = _path(c) or roads.ends(c)
        return sum(math.dist(*v) for v in zip(points, points[1:]))

    def cross(x, y):
        for a in moves[x]:
            for b in moves[y]:
                if roads.node(a) == roads.node(b):
                    row, other = foes[roads.node(a)][str(_request(a))], _request(b)
                    if other >= len(row) or row[-1 - other] == "1":
                        return True
                elif a.get("to") == b.get("from") or b.get("to") == a.get("from"):
                    continue  # One after the other through the same pocket.
                elif _path(a) and _path(b) and _gap(_path(a), _path(b)) == 0:
                    return True
        return False

    def follow(start):
        """Every signal on the way out, with its distance from the first stop line."""
        found, queue = {start: 0}, [start]
        while queue:
            here = queue.pop(0)
            for c in moves[here]:
                pocket = c.get("to")
                if pocket not in pockets:
                    continue
                size = roads.length(pocket)
                onward = {
                    k
                    for k, rows in moves.items()
                    for d in rows
                    if d.get("from") == pocket
                    and (size > CAR_M or d.get("fromLane") == c.get("toLane"))
                }
                if not onward:
                    raise ValueError("짧은 대기 공간에서 나갈 연결이 없음")
                for k in sorted(onward - set(found)):
                    found[k] = found[here] + run(c) + size
                    queue.append(k)
        return found

    inner = {k for k, rows in moves.items() if all(c.get("from") in pockets for c in rows)}
    streams = {k: follow(k) for k in sorted(set(moves) - inner)}
    # Cars may also start their trip inside a pocket.
    reached = {k for v in streams.values() for k in v}
    streams.update({k: follow(k) for k in sorted(inner - reached)})
    crossing = {(x, y) for x in moves for y in moves if x != y and (cross(x, y) or cross(y, x))}

    def clash(a, b):
        return any((x, y) in crossing for x in streams[a] for y in streams[b])

    if any(clash(k, k) for k in streams):
        raise ValueError("한 흐름의 앞뒤 신호가 서로 상충함")
    # Movements with most conflicts first. That needs few stages.
    order = sorted(streams, key=lambda k: (-sum(clash(k, v) for v in streams), k))
    stages, waiting = [], list(order)
    while waiting:
        chosen = []
        for k in waiting + [v for v in order if v not in waiting]:
            if not any(clash(k, v) for v in chosen):
                chosen.append(k)
        waiting = [k for k in waiting if k not in chosen]
        stages.append(chosen)
    lit = [{k for v in stage for k in streams[v]} for stage in stages]

    def change(i):
        """Phases between a stage and the next one, as (seconds, green, yellow)."""
        now, after = lit[i], lit[(i + 1) % len(lit)]
        keep, ending = now & after, now - after
        exits = ending & inner
        if not ending:
            return []
        rows = [(YELLOW_S, keep | exits, ending - exits)]
        late = 0
        if exits:
            way = max(streams[v].get(k, 0) for v in stages[i] for k in exits)
            hold = math.ceil((way + CAR_M) / CLEARING_MPS)
            rows += [(hold, keep | exits, set()), (YELLOW_S, keep, exits)]
            late = hold + YELLOW_S
        left = [
            max(run(c) for c in moves[k])
            - (YELLOW_S + (0 if k in exits else late)) * CLEARING_MPS
            for k in ending
            if any((k, v) in crossing for v in after - now)
        ]
        extra = math.ceil((max(left, default=-CAR_M) + CAR_M) / CLEARING_MPS)
        return rows + ([(extra, keep, set())] if extra > 0 else [])

    changes = [change(i) for i in range(len(lit))]
    lost = sum(row[0] for rows in changes for row in rows)
    known = {n: measured[n] for n in names if n in measured}
    present = {n: sum(float(p.get("duration")) for p in logics[n].findall("phase")) for n in names}
    wanted = round(max((known or present).values()))
    cycle = max(wanted, lost + MIN_DONOR_S * len(lit))
    green, rest = divmod(cycle - lost, len(lit))
    plan = []
    for i, rows in enumerate(changes):
        plan += [(green + (i < rest), lit[i], set()), *rows]
    result = {}
    for n in names:
        result[n] = ET.Element("tlLogic", dict(logics[n].attrib, offset="0"))
        for seconds, on, ending in plan:
            state = "".join(
                "G" if (n, i) in on else "y" if (n, i) in ending else "r" for i in range(sizes[n])
            )
            ET.SubElement(result[n], "phase", duration=str(seconds), state=state)
    return result, dict(
        applied=True,
        stages=len(lit),
        cycle_s=cycle,
        lost_s=lost,
        measured_cycles=known,
        measured_kept=all(v == cycle for v in known.values()),
    )


def coordinate_cores(root, logics, cores, measured):
    """Common stages for crossings whose pockets cannot hold a waiting car.

    Independent programs could let a car in while its way out stays red. measured
    maps signals to a known cycle, which is kept if every stage still fits.
    """
    roads = Roads(root)
    foes = _foes(roads)
    pockets, groups = _linked(roads, cores)
    result, report = {}, []
    for group in groups:
        own = {e for e in pockets if roads.edges[e].get("from") in group}
        row = dict(junctions=list(group), pockets_m={e: roads.length(e) for e in sorted(own)})
        try:
            made, found = _stage_plan(roads, foes, group, own, logics, measured)
        except ValueError as error:
            report.append(dict(row, applied=False, reason=str(error)))
            continue
        result.update(made)
        report.append(dict(row, **found))
    return result, report


def add_clearance(root, logics):
    """Insert clearing time between greens that cross, taken from the longest green."""
    roads = Roads(root)
    foes = _foes(roads)
    report = dict(changed=[], held=[])
    for name, logic in logics.items():
        if logic.get("type") != "static":
            continue
        links = defaultdict(list)
        for c in roads.controlled[name]:
            if roads.ends(c) and _request(c) is not None:
                links[int(c.get("linkIndex"))].append(
                    (roads.node(c), _request(c), math.dist(*roads.ends(c)))
                )

        def cross(a, b):
            row = foes.get(a[0], {}).get(str(a[1]), "")
            return a[0] == b[0] and b[1] < len(row) and row[-1 - b[1]] == "1"

        phases = logic.findall("phase")
        times = [float(p.get("duration")) for p in phases]
        inserts = {}
        for i, p in enumerate(phases):
            now, after = p.get("state"), phases[(i + 1) % len(phases)].get("state")
            lost = [k for k, v in enumerate(now) if v == "y" and after[k] not in "Gg"]
            gained = [k for k, v in enumerate(after) if v in "Gg" and now[k] not in "Ggy"]
            far = max(
                (a[2] for k in lost for a in links[k] for m in gained for b in links[m]
                 if cross(a, b)),
                default=None,
            )  # fmt: skip
            if far is None:
                continue
            extra = math.ceil((far + CAR_M) / CLEARING_MPS - times[i])
            if extra > 0:
                state = "".join(
                    v if v in "Gg" and after[k] in "Gg" else "r" for k, v in enumerate(now)
                )
                inserts[i] = min(extra, MAX_CLEARANCE_S), state
        if not inserts:
            continue
        needed = sum(seconds for seconds, _ in inserts.values())
        greens = [
            i
            for i, p in enumerate(phases)
            if set(p.get("state")) & set("Gg") and not set(p.get("state")) & set("yuY")
        ]
        # Share the loss so that two equal greens stay balanced.
        trial = list(times)
        for _ in range(needed):
            donor = max(greens, key=lambda i: trial[i], default=None)
            if donor is None or trial[donor] - 1 < MIN_DONOR_S:
                trial = None
                break
            trial[donor] -= 1
        if trial is None or any(not t.is_integer() for t in times):
            report["held"].append(dict(tls=name, needed_s=needed, reason="줄일 수 있는 녹색 부족"))
            continue
        for p, seconds in zip(phases, trial):
            p.set("duration", str(int(seconds)))
        children = list(logic)
        for i, (seconds, state) in sorted(inserts.items(), reverse=True):
            row = ET.Element("phase", duration=str(seconds), state=state)
            logic.insert(children.index(phases[i]) + 1, row)
        total = sum(float(p.get("duration")) for p in logic.findall("phase"))
        if total != sum(times):
            raise ValueError(f"비움 시간 추가 후 신호 주기 불일치 {name}")
        # Other movements may keep their green meanwhile. That is not an all-red.
        partial = sum(seconds for seconds, state in inserts.values() if set(state) & set("Gg"))
        report["changed"].append(
            dict(tls=name, all_red_s=needed - partial, partial_green_s=partial, cycle_s=total)
        )
    return report
