"""Route 22:00 TOPIS background flow on the projected Jamsil SUMO network.

Station counts constrain expected rates, not individual origin-destination trips.
The 750-second insertion period starts on an empty network. A downstream loop
will see fewer cars than the assigned hourly rate until the first cars arrive.
"""

import gzip
import math
import random
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

from .volume import PERIOD, arrivals, modeled_rate, profiles

OSM = Path(__file__).resolve().parent / "data/roads.osm.gz"
# Keep existing stream order for common random numbers. OLY borrows a rate
# from D-42, but the data do not establish a common origin-destination pair.
CHAINS = (("F-07", "C-17"), ("D-42",), ("C-16",), ("C-18",), ("D-44",), ("OLY",), ("D-39",))
END_S = 750
DETECTORS = "detector.xml"
WINDOW = ((450, 600), (600, 750))
CLASS = "passenger"
# Approximate east/north vectors for TOPIS inbound labels, reversed for outbound.
# Match locally against the road tangent, so bends and divided roads are retained.
INBOUND = {
    "C-16": (0.45, 1),  # 영동대교 남단 → 북단
    "C-17": (0.15, 1),  # 청담대교 남단 → 북단
    "C-18": (-0.6, 1),  # 잠실대교 남단 → 북단
    "D-42": (1, 0.38),  # 선릉역 → 포스코사거리
    "D-44": (-0.2, 1),  # 아시아선수촌아파트 → 종합운동장
    "F-07": (-1, 0.43),  # 수서IC → 탄천1교
    "OLY": (1, 0.2),
    "D-39": (-1, 0.43),  # 남부순환로, parallel to but separate from F-07
}
OLYMPIC = {
    "name": "올림픽로(종합운동장 앞)",
    "road": "올림픽로",
    "lat": 37.5112,
    "lon": 127.0737,
    "directions": {"inbound": "동행", "outbound": "서행"},
}


def _alignment(a, b):
    divisor = math.hypot(*a) * math.hypot(*b)
    return (a[0] * b[0] + a[1] * b[1]) / divisor if divisor else 0


def _vector(a, b):
    return b[0] - a[0], b[1] - a[1]


def match(edges, point, road, heading):
    """Return a drivable named edge, lateral distance and longitudinal offset in m."""
    options = []
    for edge in edges:
        if edge.getName() != road or edge.getFunction() or not edge.allows(CLASS):
            continue
        shape = edge.getShape()
        segment = []
        length = 0
        for a, b in zip(shape, shape[1:]):
            dx, dy = _vector(a, b)
            size = math.hypot(dx, dy)
            if not size:
                continue
            x, y = _vector(a, point)
            fraction = min(1, max(0, (dx * x + dy * y) / size**2))
            dist = math.hypot(x - fraction * dx, y - fraction * dy)
            segment.append((dist, length + fraction * size, _alignment((dx, dy), heading)))
            length += size
        if segment:
            distance, offset, cosine = min(segment)
            if distance <= 125 and cosine >= 0.75:
                options.append((distance, edge.getID(), offset / length * edge.getLength(), edge))
    if not options:
        raise ValueError(f"No passenger edge within 125 m on {road} heading {heading}")
    distance, _, offset, edge = min(options)
    return edge, distance, offset


def combine(net, markers, reserved):
    """Route the overlapping rate once, plus a local stream for any residual."""
    if len(markers) == 2:
        (a, x), (b, y) = markers
        path, length = net.getShortestPath(a, b, vClass=CLASS, withInternal=False)
        if path and length < 7000 and not reserved.intersection(path[1:-1]):
            shared = min(x, y)
            parts = [(tuple(path), shared)]
            parts.extend(((edge,), rate - shared) for edge, rate in markers if rate > shared)
            return parts
    return [((edge,), rate) for edge, rate in markers]


def _original_ways(edge):
    # Merged edges can have more than one space-separated OSM way ID.
    return set(edge.getLanes()[0].getParam("origId", "").split())


def _bridge_ways():
    with gzip.open(OSM) as source:
        ways = ET.parse(source).findall("way")
    bridges = {w.get("id") for w in ways if w.find("tag[@k='bridge'][@v='yes']") is not None}
    ends = defaultdict(set)
    for way in ways:
        name = way.find("tag[@k='name']")
        if name is not None:
            refs = [n.get("ref") for n in way.findall("nd")]
            for ref in (refs[0], refs[-1]):
                ends[ref, name.get("v")].add(way.get("id"))
    return bridges.union(*(ids for ids in ends.values() if ids & bridges))


def _extend(path, reserved, local_ways=None):
    """Extend each end along connected through lanes, avoiding all other counters."""
    road = list(path)
    for before in (True, False):
        distance = 0
        while distance < 500:
            current = road[0 if before else -1]
            candidates = current.getIncoming() if before else current.getAllowedOutgoing(CLASS)
            options = []
            for edge in candidates:
                if edge in road or edge in reserved or edge.getFunction() or not edge.getName():
                    continue
                previous, following = (edge, current) if before else (current, edge)
                if local_ways is not None:
                    # A local screenline has no evidence for a distant origin
                    # that would first have to cross another signal.
                    if not local_ways.intersection(_original_ways(edge)):
                        continue
                    if previous.getToNode().getType().startswith("traffic_light"):
                        continue
                if before and following not in previous.getAllowedOutgoing(CLASS):
                    continue
                a = _vector(*previous.getShape()[-2:])
                b = _vector(*following.getShape()[:2])
                cosine = _alignment(a, b)
                if cosine < 0.75:
                    continue
                same = edge.getName() == current.getName()
                options.append((not same, -edge.getLaneNumber(), -cosine, edge.getID(), edge))
            if not options:
                break
            edge = min(options)[-1]
            distance += edge.getLength()
            road.insert(0 if before else len(road), edge)
    if len(road) != len(set(road)) or any(e.getFunction() or not e.allows(CLASS) for e in road):
        raise ValueError("Invalid background route")
    for a, b in zip(road, road[1:]):
        if b not in a.getAllowedOutgoing(CLASS):
            raise ValueError(f"No passenger connection {a.getID()} -> {b.getID()}")
    return tuple(road)


def plan(net):
    """Map TOPIS cross sections to a sumolib network with projected coordinates."""
    sites, hourly = profiles()
    sites["OLY"] = OLYMPIC
    edges = net.getEdges()
    markers, rows = {}, {}
    for code, station in sites.items():
        proxy = code == "OLY"
        point = net.convertLonLat2XY(station["lon"], station["lat"])
        for direction, sign in (("inbound", 1), ("outbound", -1)):
            heading = tuple(x * sign for x in INBOUND[code])
            edge, distance, offset = match(edges, point, station["road"], heading)
            targets = sites["D-42" if proxy else code]["targets"]
            flow = targets[direction]
            markers[code, direction] = edge, modeled_rate(code, targets, direction)
            rows[code, direction] = {
                "station": code,
                "name": station["name"],
                "direction": direction,
                "label": station["directions"][direction],
                "edge": edge.getID(),
                "distance_m": round(distance, 2),
                "offset_m": round(offset, 2),
                "target": None if proxy else flow,
                "holdout": None if proxy else station["holdout"][direction],
                "profile": hourly.get(code, {}).get(direction),
                "source": "proxy" if proxy else "TOPIS" if flow is not None else "missing",
                "rationale": "올림픽로 실측 없음. 테헤란로 D-42의 방향별 통과율만 빌려 별도 차량으로 배정."
                if proxy
                else "관측 결측. 양방향 5차로인 수서IC는 반대편과 같은 수요를 가정하고 오차 집계에서 제외."
                if flow is None
                else "TOPIS 주말 22시 방향별 평균. 같은 도로명과 진행 방향 중 최단거리로 연결.",
            }

    reserved = {edge for edge, _ in markers.values()}
    if len(reserved) != len(markers):
        raise ValueError("Multiple counters matched the same edge")
    streams = []
    bridges = _bridge_ways()
    for chain in CHAINS:
        for direction in ("inbound", "outbound"):
            order = chain if direction == "inbound" else chain[::-1]
            pair = [markers[code, direction] for code in order]
            if all(flow is None for _, flow in pair):
                continue
            parts = combine(net, pair, reserved)
            local_ways = None
            if chain in (("C-16",), ("C-18",)):
                local_ways = bridges
                rows[chain[0], direction]["rationale"] += (
                    " 교량 표식이 있는 원본 도로를 포함하는 본선에서 인접 신호 전까지만 연결."
                )
            elif chain == ("D-39",):
                local_ways = _original_ways(pair[0][0])
                rows["D-39", direction]["rationale"] += (
                    " 남부순환로 본선에서만 생성. 분당수서로 F-07과 분리."
                )
            elif chain == ("D-42",):
                local_ways = _original_ways(pair[0][0])
                rows["D-42", direction]["rationale"] += (
                    " 검지기를 포함한 테헤란로 원본 구간에서 인접 신호 전까지만 연결."
                )
            if len(pair) == 2:
                shared = parts[0][1] if len(parts[0][0]) > 1 else 0
                for code in order:
                    row = rows[code, direction]
                    row["paired_with"] = next(c for c in order if c != code)
                    row["through_rate"] = shared
                    row["rationale"] += (
                        " 두 단면 중 작은 통과율을 공유하고 차이만 별도 배정."
                        if shared
                        else " 직결 경로 미확보로 각 구간에 독립 배정."
                    )
            streams.extend((_extend(path, reserved, local_ways), rate) for path, rate in parts)
    return streams, list(rows.values())


def background(net, seed, scale=1.0):
    """Return time-ordered route XML elements and directional expected rates per hour."""
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("Expected a positive finite traffic multiplier")
    streams, rows = plan(net)
    rates = defaultdict(float)
    records = []
    for index, (path, flow) in enumerate(streams):
        rate = flow * scale
        ids = [edge.getID() for edge in path]
        for edge_id in ids:
            rates[edge_id] += rate
        rng = random.Random(f"jamsil-{seed}-{index}")
        for count, depart in enumerate(arrivals(rate, END_S, rng)):
            vehicle = ET.Element(
                "vehicle",
                id=f"c{index}_{count}",
                type="car",
                depart=f"{depart:.2f}",
                departLane="best",
                departSpeed="max",
            )
            ET.SubElement(vehicle, "route", edges=" ".join(ids))
            records.append(vehicle)
    metadata = []
    for row in rows:
        info = dict(row, rate=rates[row["edge"]])
        if "through_rate" in info:
            info["through_rate"] *= scale
        metadata.append(info)
    return sorted(records, key=lambda v: float(v.get("depart"))), metadata


def _point_at(shape, fraction):
    """Interpolate on the projected polyline, accounting for SUMO length overrides."""
    lengths = [math.dist(a, b) for a, b in zip(shape, shape[1:])]
    remaining = fraction * sum(lengths)
    for i, length in enumerate(lengths):
        if length and remaining <= length:
            dx, dy = _vector(shape[i], shape[i + 1])
            x, y = shape[i]
            return x + dx * remaining / length, y + dy * remaining / length
        remaining -= length
    return shape[-1]


def add_detectors(root, net, rows):
    """Append SUMO E1 loops and attach projected map coordinates and loop IDs to rows."""
    for row in rows:
        edge = net.getEdge(row["edge"])
        length = edge.getLength()
        margin = min(5, length / 2)
        position = min(length - margin, max(margin, row["offset_m"]))
        fraction = position / length
        row["detector_pos_m"] = position
        row["x"], row["y"] = _point_at(edge.getShape(), fraction)
        row["detectors"] = []
        for i, lane in enumerate(edge.getLanes()):
            if not (lane.allows(CLASS) or lane.allows("taxi")):
                continue
            loop = f"e1_{row['station']}_{row['direction']}_{i}"
            ET.SubElement(
                root,
                "inductionLoop",
                id=loop,
                lane=lane.getID(),
                pos=f"{lane.getLength() * fraction:.3f}",
                period=str(PERIOD),
                file=DETECTORS,
            )
            row["detectors"].append(loop)
        if not row["detectors"]:
            raise ValueError(f"No detector lane on {edge.getID()}")
    return rows


def detector_summary(folder, rows):
    """Compare 300 s of complete E1 crossings to an unscaled share of the hourly count."""
    counts = {}
    speeds = {}
    for interval in ET.parse(Path(folder) / DETECTORS).findall("interval"):
        window = float(interval.attrib["begin"]), float(interval.attrib["end"])
        if window not in WINDOW:
            continue
        key = interval.attrib["id"], window
        value = int(interval.attrib["nVehContrib"])
        if key in counts or value < 0:
            raise ValueError(f"Invalid E1 observation {key}")
        counts[key] = value
        speed = float(interval.get("speed", "-1"))
        if value and math.isfinite(speed) and speed >= 0:
            speeds[key] = speed * value
    result = []
    for row in rows:
        keys = [(loop, window) for loop in row["detectors"] for window in WINDOW]
        complete = bool(keys) and all(key in counts for key in keys)
        observed = sum(counts[key] for key in keys) if complete else None
        speed = None
        if observed and all(not counts[k] or k in speeds for k in keys):
            speed = round(3.6 * sum(speeds.get(k, 0) for k in keys) / observed, 1)
        target = row["target"]
        expected = target / 12 if target is not None else None
        result.append(
            {
                **row,
                "count": observed,
                "speed_kmh": speed,
                "expected": expected,
                "error": observed - expected
                if observed is not None and expected is not None
                else None,
                "window_s": [450, 750],
                "note": "5분간 통과 완료 대수. 시간당 관측을 12등분한 기대치는 실제 5분 실측과 다를 수 있다."
                if target is not None
                else "5분간 통과 완료 대수. 이 구간에는 별도 실측 목표가 없다.",
            }
        )
    return result
