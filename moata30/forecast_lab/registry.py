"""승차대·칸·진입로 등록표. 5km 도로망 하나에 고정하고, 다르면 시작하지 않는다.

위치는 모두 가정(hypothetical)이다. 현재 망에는 구역마다 두 칸만 있어 B-3은 없다.
"""

import gzip
import hashlib
from pathlib import Path
from xml.parsers import expat

MAPPING = "jamsil-5km-e1.v1"
NET = Path(__file__).resolve().parents[1] / "map/concert5-forks/d13c2a20e990b0f2/jamsil-live.net.xml.gz"
NET_SHA256 = "a9814b6ae6f1885823673ab1a0941d46835aea7ec4673c04541323f96955a66a"
SLOT_M = 10.0
POINTS = {"POINT-02": "A", "POINT-01": "B", "POINT-03": "C"}
ZONES = dict(
    A=dict(point_id="POINT-02", lane="218899419#2_0", start=111.18, end=131.18),
    B=dict(point_id="POINT-01", lane="59097444#1_0", start=71.29, end=91.29),
    C=dict(point_id="POINT-03", lane="1596177916#0_0", start=119.44, end=139.44),
)
BAYS = {zone: (f"{zone}-1", f"{zone}-2") for zone in ZONES}

# 상류선은 마지막 분기 뒤(또는 측면 진출을 등록한 도로)에, 하류선은 정차 구간 직전에 둔다.
ENTRANCES = {
    "A-IN-1": dict(
        zone_id="A", scored=True, direction="올림픽로 본선, 합류 뒤",
        upstream=[("218899419#2_0", 8.0), ("218899419#2_1", 8.0)],
        downstream=[("218899419#2_0", 105.0), ("218899419#2_1", 105.0)],
        allowed_edges=["218899419#2"], side_exits=[],
        note="상류 네 방향이 짧은 교차로에서 합쳐져 신호 앞까지 늘리면 분기 이탈이 절반이라 합류 뒤로 정함.",
    ),
    "B-IN-1": dict(
        zone_id="B", scored=True, direction="올림픽로 진입 연결로",
        upstream=[("1022445077_0", 8.0)], downstream=[("59097444#1_0", 65.0)],
        allowed_edges=["1022445077", "59097444#1"], side_exits=["-61188963#7"], note="",
    ),
    "B-IN-2": dict(
        zone_id="B", scored=False, direction="이면도로",
        upstream=[("61188963#5_0", 8.0)], downstream=[("59097444#1_0", 65.0)],
        allowed_edges=["61188963#5", "59097444#1"], side_exits=[],
        note="기준 실행에서 통과 차가 없어 원장에만 남기고 채점하지 않음.",
    ),
    "C-IN-1": dict(
        zone_id="C", scored=True, direction="백제고분로",
        upstream=[(f"73591210#0_{i}", 8.0) for i in range(4)],
        downstream=[("1596177916#0_0", 113.0), ("1596177916#0_1", 113.0)],
        allowed_edges=["73591210#0", "1596177916#0"], side_exits=["73591210#1"], note="",
    ),
}  # fmt: skip


class UnmappedBay(ValueError):
    code = "UNMAPPED_BAY"


def bay_ids():
    return {bay for bays in BAYS.values() for bay in bays}


def resolve_bay(point_id, bay_id):
    """The bay itself or an error. A missing bay is never replaced by another one."""
    zone = POINTS.get(point_id)
    if zone is None or bay_id not in BAYS[zone]:
        raise UnmappedBay(f"UNMAPPED_BAY {point_id} {bay_id}")
    return bay_id


def bay_span(bay_id):
    zone, number = bay_id.split("-")
    start = ZONES[zone]["start"] + SLOT_M * (int(number) - 1)
    return round(start, 2), round(start + SLOT_M, 2)


def loops():
    """{detector id: (entrance, side)} and the lane positions of each detector."""
    result = {}
    for name, entrance in ENTRANCES.items():
        for side, lines in (("in", entrance["upstream"]), ("out", entrance["downstream"])):
            for lane, pos in lines:
                result[f"lab_{name}_{side}_{lane}"] = dict(
                    entrance_id=name, side=side, lane=lane, pos=pos
                )
    return result


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _read(net):
    wanted = {e for x in ENTRANCES.values() for e in x["allowed_edges"]}
    lanes, internal, joins, state = {}, {}, {}, dict(edge=None)

    def handle(name, a):
        if name == "edge":
            state["edge"] = a["id"]
        elif name == "lane":
            if state["edge"] in wanted:
                lanes[a["id"]] = float(a["length"]), float(a["speed"]), int(a["index"])
            elif state["edge"].startswith(":"):
                internal[a["id"]] = float(a["length"])
        elif name == "connection" and a["from"] in wanted:
            joins.setdefault(a["from"], []).append((a["to"], a.get("via")))

    reader = expat.ParserCreate()
    reader.StartElementHandler = handle
    with gzip.open(net, "rb") as source:
        reader.ParseFile(source)
    return lanes, internal, joins


def verify(net):
    """Check hash, lanes, connections and side exits. Returns the full registered table."""
    digest = sha256(net)
    if digest != NET_SHA256:
        raise ValueError(f"등록된 도로망이 아닙니다. {digest}")
    lanes, internal, joins = _read(net)
    zones = {}
    for zone, z in ZONES.items():
        length = lanes[z["lane"]][0]
        bays = []
        for bay in BAYS[zone]:
            start, end = bay_span(bay)
            if not 0 <= start < end <= min(length, z["end"] + 1e-6):
                raise ValueError(f"{bay} 칸이 정차 구간을 벗어납니다.")
            bays.append(
                dict(bay_id=bay, parking_area_id=bay, lane_id=z["lane"], start_m=start, end_m=end,
                     allowed_class="passenger")
            )  # fmt: skip
        zones[zone] = dict(z, bays=bays, hypothetical=True, net_hash=digest)
    entrances = {}
    for name, e in ENTRANCES.items():
        edges = e["allowed_edges"]
        for lane, pos in [*e["upstream"], *e["downstream"]]:
            if lane not in lanes or not 0 < pos < lanes[lane][0]:
                raise ValueError(f"{name} 검지선이 도로에 없습니다. {lane} {pos}")
        for part in ("upstream", "downstream"):
            edge = e[part][0][0].rsplit("_", 1)[0]
            want = {k for k in lanes if k.rsplit("_", 1)[0] == edge}
            if {lane for lane, _ in e[part]} != want:
                raise ValueError(f"{name} {part} 검지선이 전 차로를 덮지 않습니다.")
        exits = {to for a in edges[:-1] for to, _ in joins.get(a, ())} - set(edges)
        if exits != set(e["side_exits"]):
            raise ValueError(f"{name} 측면 진출 등록 불일치 {sorted(exits)}")
        a, z = e["upstream"][0], e["downstream"][0]
        if len(edges) == 1:
            metres = z[1] - a[1]
        else:
            via = [v for to, v in joins[edges[0]] if to == edges[1] and v]
            metres = lanes[a[0]][0] - a[1] + z[1] + min((internal.get(v, 0) for v in via), default=0)
        entrances[name] = dict(
            e, distance_m=round(metres, 1), vehicle_scope="ALL", mapping_version=MAPPING, net_hash=digest
        )
    return dict(mapping_version=MAPPING, net_sha256=digest, zones=zones, entrances=entrances)
