"""Build the Jamsil subset. Run python -m jamsil.official.load --cache /tmp/jamsil.

Uses public, attributed Seoul C-ITS files. The daily ZIP is about 1.58 GB.
Read its single 19.8 GB CSV member in a stream, without unpacking it to disk.
"""

import argparse
import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from shutil import copyfileobj
from statistics import median
from urllib.request import urlopen
from zipfile import ZipFile

HERE = Path(__file__).parent
CENTER = (127.0736, 37.5159)
RADIUS = 2500
PORTAL = "https://t-data.seoul.go.kr/dataprovide/"
CATALOG = {11346: 10144, 11347: 10145, 11348: 10146, 11349: 10147, 16537: 10382}
GROUPS = {
    "10": "N",
    "20": "E",
    "30": "S",
    "40": "W",
    "50": "NE",
    "60": "SE",
    "70": "SW",
    "80": "NW",
}
CARDINAL = {
    "NT": "N",
    "ET": "E",
    "WT": "W",
    "ST": "S",
    "NE": "NE",
    "SE": "SE",
    "SW": "SW",
    "NW": "NW",
}
MOVES = {"Straight": "through", "Right": "right", "Left": "left", "UTurn": "uturn"}
KINDS = {"STSG": "through", "LTSG": "left", "PDSG": "pedestrian"}


def collect(cache):
    files, sources = {}, {}
    cache.mkdir(exist_ok=True, parents=True)
    for key, dataset in CATALOG.items():
        path = cache / ("jamsil-td-" + str(key) + (".zip" if key == 16537 else ".csv"))
        url = PORTAL + "download.do?id=" + str(key)
        if not path.exists():
            temp = path.with_suffix(".part")
            with urlopen(url, timeout=90) as response, temp.open("wb") as dest:
                copyfileobj(response, dest, 1024 * 1024)
            temp.replace(path)
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        files[key] = path
        sources[key] = dict(
            catalog=PORTAL + "trafficdataviewfile.do?data_id=" + str(dataset),
            download=url,
            sha256=digest.hexdigest(),
        )
    return files, sources


def distance(lon, lat):
    # Haversine radius filter, rather than a rectangular clip.
    dl, dp = math.radians(lon - CENTER[0]), math.radians(lat - CENTER[1])
    a = (
        math.sin(dp / 2) ** 2
        + math.cos(math.radians(lat)) * math.cos(math.radians(CENTER[1])) * math.sin(dl / 2) ** 2
    )
    return 12742000 * math.asin(math.sqrt(a))


def angle_difference(a, b):
    return abs((a - b + 180) % 360 - 180)


def make_approaches(lanes, links, offsets):
    # Signal connections are one-to-many. Count each incoming lane once per
    # movement, and once overall. Some incoming lanes have no connection.
    connected = defaultdict(set)
    directions = defaultdict(set)
    for lane, group, move in links:
        if lanes.get(lane) == "0":
            directions[lane].add(group)
            connected[group, move].add(lane)
    bearings = {}
    for lane, points in offsets.items():
        # MAP node 0 is relative to the junction centre. Subsequent nodes
        # are deltas moving away from the stop line. Only angles are used.
        dx = sum(p[0] for p in points[1:5])
        dy = sum(p[1] for p in points[1:5])
        if dx or dy:
            bearings[lane] = math.degrees(math.atan2(dx, dy)) % 360
    groups = defaultdict(set)
    for lane, choices in directions.items():
        if len(choices) == 1 and lane in bearings:
            groups[next(iter(choices))].add(lane)
    result = {}
    for group, ids in groups.items():
        angles = [math.radians(bearings[i]) for i in sorted(ids)]
        heading = (
            math.degrees(math.atan2(sum(map(math.sin, angles)), sum(map(math.cos, angles)))) % 360
        )
        result[group] = dict(
            bearing_deg=round(heading, 2),
            lanes=len(ids),
            inferred=0,
            **{move: len(connected[group, move]) for move in MOVES.values()},
        )
    for lane, drc in lanes.items():
        if drc != "0" or lane in directions or lane not in bearings:
            continue
        candidates = [
            side
            for side, g in result.items()
            if angle_difference(bearings[lane], g["bearing_deg"]) <= 12
        ]
        if len(candidates) == 1:
            group = candidates[0]
            groups[group].add(lane)
            result[group]["lanes"] += 1
            result[group]["inferred"] += 1
    for group, ids in groups.items():
        # Signed projection onto the approaching driver's left at the stop
        # line. Lane numbers alone need not indicate physical order.
        angle = math.radians(result[group]["bearing_deg"])

        def lateral(lane):
            x, y = offsets[lane][0]
            return x * math.cos(angle) - y * math.sin(angle)

        ordered = sorted(ids, key=lateral, reverse=True)
        result[group]["lane_ids"] = ordered
        result[group]["turns"] = [
            ";".join(
                "reverse" if m == "uturn" else m
                for m in ("uturn", "left", "through", "right")
                if lane in connected[group, m]
            )
            or None
            for lane in ordered
        ]
    return result


def stadium_connections(lanes, offsets, links):
    """Resolve the four exits at 126 from the signal group and registered movement."""
    compass = "NESW"
    rotation = {"uturn": 0, "left": 1, "through": 2, "right": 3}
    destination = {}
    pairs = set()
    for source, target, group, move in links:
        if lanes.get(source) != "0" or lanes.get(target) != "1":
            raise ValueError(f"Invalid lane direction at 126: {source} → {target}")
        side = compass[(compass.index(group) + rotation[move]) % 4]
        if destination.setdefault(target, side) != side:
            raise ValueError(f"Conflicting exit at 126: {target}")
        pairs.add((source, target))
    if set(destination) != {lane for lane, drc in lanes.items() if drc == "1"}:
        raise ValueError("Exit inventory at 126 changed; review signal connections")

    # Node 0 is relative to the junction centre. Project onto the departing
    # driver's right so ascending order is left to right on each compass arm.
    def lateral(lane):
        x, y = offsets[lane][0]
        return {"N": x, "E": -y, "S": -x, "W": y}[destination[lane]]

    exits = {
        side: sorted((i for i in destination if destination[i] == side), key=lateral)
        for side in compass
    }
    return {"exits": exits, "connections": [list(pair) for pair in sorted(pairs)]}


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def read_map(files):
    sites = {}
    for r in rows(files[11346]):
        if not r["MAP_CTPT_INT_LOT"] or not r["MAP_CTPT_INT_LAT"]:
            continue
        lon, lat = float(r["MAP_CTPT_INT_LOT"]), float(r["MAP_CTPT_INT_LAT"])
        if distance(lon, lat) <= RADIUS:
            key = r["ITST_ID"]
            sites[key] = dict(
                id=key, name=r["ITST_NM"], lon=lon, lat=lat, registered=r["REG_DT"][:10]
            )
    lane = defaultdict(dict)
    links = defaultdict(list)
    stadium_links = []
    points = defaultdict(lambda: defaultdict(dict))
    for r in rows(files[11347]):
        if r["ITST_ID"] in sites and r["LANE_TYPE_CD"] in ("", "0"):
            lane[r["ITST_ID"]][int(float(r["LANE_ID"]))] = r["PERM_DRC_CD"]
    for r in rows(files[11348]):
        if r["ITST_ID"] in sites and r["SIGNLGROUP_CD"] in GROUPS:
            name = r["SIGNL_PERM_MUVR_NM"].removeprefix("maneuver").removesuffix("Allowed")
            source, side, move = int(float(r["LANE_ID"])), GROUPS[r["SIGNLGROUP_CD"]], MOVES[name]
            links[r["ITST_ID"]].append((source, side, move))
            if r["ITST_ID"] == "126":
                stadium_links.append((source, int(float(r["LANE_CNNC_ID"])), side, move))
    for r in rows(files[11349]):
        if r["ITST_ID"] in sites and float(r["NODE_ORDR"]) <= 4:
            points[r["ITST_ID"]][int(float(r["LANE_ID"]))][float(r["NODE_ORDR"])] = (
                float(r["OFST_XAXS_CRDNT"]),
                float(r["OFST_YAXS_CRDNT"]),
            )
    for key, site in sites.items():
        offsets = {i: [nodes[n] for n in sorted(nodes)] for i, nodes in points[key].items()}
        site["approaches"] = make_approaches(lane[key], links[key], offsets)
        if key == "126":
            site.update(stadium_connections(lane[key], offsets, stadium_links))
    return sites


def cycle_seconds(series):
    # A repeated countdown to the SAME end time is a single boundary.
    # Missing cycles create long gaps. Only accept a dominant short lag.
    gaps = []
    for ends in series:
        ordered = sorted(set(ends))
        gaps.extend(b - a for a, b in zip(ordered, ordered[1:]) if 60 <= b - a <= 240)
    if not gaps:
        return None
    counts = Counter(gaps)
    best = max(
        sorted(counts), key=lambda d: (sum(counts[d + i] for i in (-2, -1, 0, 1, 2)), counts[d])
    )
    close = [d for d in gaps if abs(d - best) <= 2]
    return round(median(close)) if len(close) >= max(4, 0.6 * len(gaps)) else None


def evening(stream, sites):
    ids = {key.encode("ascii") for key in sites}
    yield stream.readline().decode("utf-8-sig")
    # The first nine fields in this export are unquoted numeric/controller
    # identifiers. Reject non-local rows before parsing the 98 signal fields.
    for row in stream:
        fields = row.split(b",", 9)
        if fields[5] in {b"18", b"19", b"20", b"21", b"22", b"23"} and fields[8] in ids:
            yield row.decode("utf-8")


def signals(stream, sites):
    observations = defaultdict(Counter)
    endpoints = defaultdict(lambda: defaultdict(Counter))
    fields = [
        (f"{d}_{k}_STAT_NM", f"{d}_{k}_RMDR_CS", side + "_" + move)
        for d, side in CARDINAL.items()
        for k, move in KINDS.items()
    ]
    for r in csv.DictReader(evening(stream, sites)):
        key = r["ITST_ID"]
        observations[key][r["TRSM_HR"]] += 1
        sec = int(r["TRSM_UTC_TIME"]) / 1000 + 9 * 3600
        for state, remain, group in fields:
            if (
                r[state] not in ("protected-Movement-Allowed", "permissive-Movement-Allowed")
                or not r[remain]
            ):
                continue
            left = int(r[remain])
            if 0 < left < 3000:
                endpoints[key][group][round(sec % 86400 + left / 10)] += 1
    result = {}
    for key in sorted(observations):
        # Require at least two messages to corroborate a predicted green end.
        groups = {
            name: sorted(t for t, n in data.items() if n >= 2)
            for name, data in sorted(endpoints[key].items())
            if max(data.values()) >= 2
        }
        through = [v for name, v in groups.items() if name.endswith("_through")]
        result[key] = dict(
            observations=sum(observations[key].values()),
            by_hour=dict(sorted(observations[key].items())),
            cycle_s=cycle_seconds(through),
            groups=groups,
        )
    return result


def save(sites, timing, sources):
    common = dict(
        provider="서울특별시 미래첨단교통과 · 서울교통빅데이터플랫폼 C-ITS",
        license="저작자 표시(BY)",
        center_lon_lat=CENTER,
        radius_m=RADIUS,
        direction_guide=PORTAL + "download.do?id=10000",
    )
    geometry = dict(
        source=dict(
            **common,
            files=[sources[k] for k in CATALOG if k != 16537],
            method="진입 차로별 신호 연결을 중복 제거. 연결 없는 진입 차로는 노드 방위가 유일하게 12도 이내인 그룹에 포함하고 inferred로 집계. 회전 차로 포함. lane_ids와 turns는 진입 운전자 기준 좌측부터 나열하며 연결 미확인은 null.",
        ),
        intersections=list(sites.values()),
    )
    times = dict(
        source=dict(
            **common,
            files=[sources[16537]],
            date="2026-12-20",
            timezone="Asia/Seoul",
            hours=[18, 19, 20, 21, 22, 23],
            method="groups는 신호 그룹별 녹색 종료 예고시각(자정 이후 초). 전송시각과 0.1초 단위 잔여시간을 합산해 초로 반올림하고 2건 이상 일치할 때 보존. 보행신호는 진입 차량 우측 횡단보도. 직진 녹색 종료 간 60~240초 간격 중 ±2초 이내가 4건 이상, 60% 이상일 때 중앙값을 관측 주기로 사용. 22시와 23시 자료가 없어 저녁 관측값으로 추정.",
        ),
        intersections=timing,
    )
    for name, value in (("map", geometry), ("signals", times)):
        (HERE / (name + ".json")).write_text(
            json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
    print(
        "C-ITS",
        len(sites),
        "MAP sites,",
        len(timing),
        "SPaT sites,",
        sum(bool(s["cycle_s"]) for s in timing.values()),
        "cycle estimates",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    paths, metadata = collect(args.cache)
    locations = read_map(paths)
    with ZipFile(paths[16537]) as archive, archive.open("signalPhaseTimeFusion.csv") as data:
        save(locations, signals(data, locations), metadata)
