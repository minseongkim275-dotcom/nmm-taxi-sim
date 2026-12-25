import gzip
from math import hypot, isfinite
from xml.etree import ElementTree as ET
from xml.parsers import expat

from .registry import ENTRANCES
from .session import SETTLE_S

NEAR_M = 300
RECOVER_S = 600
INPUT_S = 300
PER_1000 = 1
LIGHT = dict(speed_mps=5, last_s=10, settle_s=SETTLE_S)
MATCH_S = 2
ASSUMED = dict(near_m=NEAR_M, recover_s=RECOVER_S, per_1000_cars=PER_1000, light=LIGHT)
COLUMNS = ["begin_s", "end_s", "type", "lane", "pos", "x", "y", "vehicle_a", "vehicle_b", "taxi", "speed_mps", "light", "distance_m", "near"]


def shapes(net):
    wanted = {edge: name for name, e in ENTRANCES.items() for edge in e["allowed_edges"]}
    found, state = {}, dict(edge=None)

    def handle(tag, a):
        if tag == "edge":
            state["edge"] = a["id"]
        elif tag == "lane" and state["edge"] in wanted:
            points = [tuple(map(float, p.split(",")[:2])) for p in a["shape"].split()]
            found.setdefault(state["edge"], []).append(points)

    reader = expat.ParserCreate()
    reader.StartElementHandler = handle
    with gzip.open(net, "rb") as source:
        reader.ParseFile(source)
    missing = set(wanted) - set(found)
    if missing:
        raise ValueError(f"진입로 형상이 없습니다. {sorted(missing)}")
    return {name: [line for edge in e["allowed_edges"] for line in found[edge]] for name, e in ENTRANCES.items()}


def distance(point, line):
    x, y = point
    best = min(hypot(x - a, y - b) for a, b in line)
    for (ax, ay), (bx, by) in zip(line, line[1:]):
        dx, dy = bx - ax, by - ay
        size = dx * dx + dy * dy
        if size:
            k = min(1.0, max(0.0, ((x - ax) * dx + (y - ay) * dy) / size))
            best = min(best, hypot(x - ax - k * dx, y - ay - k * dy))
    return best


def point(row):
    try:
        x, y = map(float, row["colliderFront"].split(",")[:2])
    except (KeyError, ValueError):
        return None
    return (x, y) if isfinite(x) and isfinite(y) else None


def speed(row):
    try:
        found = float(row["colliderSpeed"]), float(row["victimSpeed"])
    except (KeyError, ValueError):
        return None
    return max(found) if all(map(isfinite, found)) else None


def is_light(row, settled):
    calm = row["speed_mps"] is not None and row["speed_mps"] <= LIGHT["speed_mps"]
    short = row["end_s"] - row["begin_s"] <= LIGHT["last_s"]
    return calm and short and not row["taxi"] and (row["vehicle_a"], row["vehicle_b"], row["end_s"]) in settled


def places(path):
    found = {}
    for _, node in ET.iterparse(path):
        if node.tag == "collision":
            pair = tuple(sorted((node.get("collider"), node.get("victim"))))
            found.setdefault(pair, []).append(dict(node.attrib))
    return found


def read(path, lines, events, end_s, settled=()):
    where, rows, running = places(path), [], {}
    for e in events:
        if e["event_type"] not in ("collision", "collision_ended"):
            continue
        pair, t = tuple(sorted(e["vehicles"])), e["sim_s"]
        if e["event_type"] == "collision_ended":
            running.pop(pair)["end_s"] = t
            continue
        spots = [s for s in where.get(pair, ()) if abs(float(s["time"]) - t) <= MATCH_S and point(s)]
        row = dict.fromkeys(COLUMNS)
        row.update(begin_s=t, end_s=end_s, vehicle_a=pair[0], vehicle_b=pair[1], taxi=int(e["taxi"]), near=sorted(lines))
        if spots:
            s = min(spots, key=lambda s: abs(float(s["time"]) - t))
            where[pair].remove(s)
            x, y = point(s)
            away = {name: min(distance((x, y), line) for line in group) for name, group in lines.items()}
            row.update(
                type=s["type"], lane=s["lane"], pos=float(s["pos"]), x=x, y=y, speed_mps=speed(s), distance_m=round(min(away.values()), 1),
                near=sorted(n for n, m in away.items() if m <= NEAR_M),
            )  # fmt: skip
        running[pair] = row
        rows.append(row)
    settled = {tuple(s) for s in settled}
    for row in rows:
        row["light"] = int(is_light(row, settled))
    return rows


def table(rows):
    return [dict(r, near="|".join(r["near"])) for r in rows]


def touches(rows, entrance, start_s, end_s):
    return any(
        (r["near"] if entrance is None else entrance in r["near"])
        and not r["light"]
        and r["begin_s"] <= end_s
        and start_s < r["end_s"] + RECOVER_S
        for r in rows
    )
