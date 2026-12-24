"""Aggregate Seoul TOPIS weekend evenings once, then run offline.

    moata30/.venv/bin/python -B -m moata30.topis --xlsx reports/moata30-opus/topis

Reads the checksummed 202507.xlsx and 202508.xlsx and writes only station,
direction and hour aggregates to moata30/data/topis_evening.json. September is
held out, so the 00h count after Sunday 31 August is not used. Travel headings
come from located place names in the bundled OSM extract, never from a guess.
"""

import argparse
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from seoul.calibrate import DIRECTIONS, sheet
from seoul.evening import summary

HERE = Path(__file__).resolve().parent
PROFILE = HERE / "data" / "topis_evening.json"
OSM = HERE / "data" / "radius30km.osm.pbf"
MANIFEST = HERE.parent / "seoul" / "d44.meta.json"
CITS = HERE.parent / "jamsil" / "official" / "map.json"
MONTHS = ("202507", "202508")
HOURS = ("21", "22", "23", "00")
START, STOP = date(2025, 7, 1), date(2025, 9, 1)
STATION = re.compile(r"[A-Z]-\d+")
SUFFIXES = ("교차로", "사거리", "오거리", "삼거리", "네거리", "입구", "앞")


def evening(day, hour):
    """Return the Saturday or Sunday on which this evening started, inside training."""
    actual = datetime.strptime(day, "%Y%m%d").date()
    if not START <= actual < STOP:
        return None
    start = actual - timedelta(days=1) if hour == "00" else actual
    return start if start >= START and start.weekday() in (5, 6) else None


def read_points(rows):
    points, rejected = {}, {}
    for row in rows:
        code = row.get("A")
        if not STATION.fullmatch(code or ""):  # Headings and footnotes.
            continue
        try:
            road, inbound = row["H"].split("]", 1)
            back, outbound = row["I"].split("]", 1)
            lat, lon = float(row["D"]), float(row["E"])
        except (KeyError, ValueError, AttributeError, TypeError):
            rejected[code] = "좌표 또는 방향 표기 누락"
            continue
        if road != back or code in points:
            rejected[code] = "양방향 도로명 불일치 또는 지점 중복"
            continue
        points[code] = dict(
            name=row["B"],
            type=row.get("C"),
            road=road.lstrip("["),
            lat=lat,
            lon=lon,
            directions=dict(inbound=inbound, outbound=outbound),
        )
    return {k: v for k, v in points.items() if k not in rejected}, rejected


def read_rows(rows, metadata, month):
    header = next(rows)
    columns = {}
    for hour in HOURS:
        (columns[hour],) = [k for k, label in header.items() if label == f"{int(hour)}시"]
    counts = {(c, d, h): [] for c in metadata for d in DIRECTIONS.values() for h in HOURS}
    seen, rejected = set(), {}
    for row in rows:
        code, day = row.get("E"), row.get("A")
        if code not in metadata or not day or not day.startswith(month):
            continue
        hours = [h for h in HOURS if evening(day, h)]
        if not hours:
            continue
        direction = DIRECTIONS.get(row.get("F"))
        point = metadata[code]
        key = day, code, direction
        if direction is None or key in seen:
            rejected[code] = "일별 자료의 방향 누락 또는 중복"
            continue
        # Only spacing may differ between the location and daily sheets.
        pairs = (row.get("D"), point["name"]), (row.get("G"), point["directions"][direction])
        if any("".join((a or "").split()) != "".join(b.split()) for a, b in pairs):
            rejected[code] = "일별 자료의 지점명·진행 방향 불일치"
            continue
        seen.add(key)
        for hour in hours:
            value = row.get(columns[hour])
            if value in (None, ""):
                continue
            count = int(value)
            if count < 0:
                rejected[code] = "음수 교통량"
            else:
                counts[code, direction, hour].append(count)
    return counts, rejected


def normalize(name):
    return re.sub(r"\([^)]*\)|[\s.·]", "", name or "")


def place_names(osm, points):
    """Locate junctions, interchanges and bridges named on the roads themselves."""
    import osmium

    places = {}

    def add(name, lon, lat):
        name = normalize(name)
        if name:
            places.setdefault(name, []).append((lon, lat))

    named = osmium.FileProcessor(str(osm), osmium.osm.NODE).with_filter(
        osmium.filter.KeyFilter("name")
    )
    for node in named:
        add(node.tags["name"], node.location.lon, node.location.lat)
    bridges = (
        osmium.FileProcessor(str(osm), osmium.osm.NODE | osmium.osm.WAY)
        .with_locations("sparse_mem_array")
        .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
        .with_filter(osmium.filter.KeyFilter("bridge"))
    )
    for way in bridges:
        spots = [n.location for n in way.nodes if n.location.valid()]
        for key in ("name", "bridge:name"):
            if key in way.tags and spots:
                middle = spots[len(spots) // 2]
                add(way.tags[key], middle.lon, middle.lat)
    for site in json.loads(CITS.read_text(encoding="utf-8"))["intersections"]:
        add(site["name"], site["lon"], site["lat"])
    for point in points.values():
        add(point["name"], point["lon"], point["lat"])
    return places


def offset(origin, point):
    return (
        (point[0] - origin[0]) * 111320 * math.cos(math.radians(origin[1])),
        (point[1] - origin[1]) * 110950,
    )


def locate(label, point, places, limit=6000):
    """One nearby cluster only. A repeated name elsewhere nearby is ambiguous."""
    name = normalize(label)
    for key in (name, *(name + s for s in SUFFIXES)):
        near = [offset(point, p) for p in places.get(key, ())]
        near = sorted((p for p in near if math.hypot(*p) <= limit), key=lambda p: math.hypot(*p))
        if not near:
            continue
        group = [p for p in near if math.dist(p, near[0]) <= 400]
        if len(group) != len(near):
            return None
        return tuple(sum(v) / len(group) for v in zip(*group))
    return None


def heading(label, point, places):
    """Unit east/north vector for 'A->B', with the evidence that supports it."""
    ends = [v.strip() for v in re.split(r"->|→", label or "")]
    if len(ends) != 2 or not all(ends):
        return None, "진행 방향 표기 해석 불가"
    for a, b, north in (("남단", "북단", 1), ("북단", "남단", -1)):
        if ends[0].endswith(a) and ends[1].endswith(b):
            return [0.0, float(north)], "교량 남단·북단 표기"
    a, b = (locate(v, point, places) for v in ends)
    if a and b:
        vector = b[0] - a[0], b[1] - a[1]
        size = math.hypot(*vector)
        if size < 100:
            return None, "양끝 지명 간격 부족"
        along = -(a[0] * vector[0] + a[1] * vector[1]) / size**2
        aside = abs(a[0] * vector[1] - a[1] * vector[0]) / size
        if not -0.2 <= along <= 1.2 or aside > 0.5 * size:
            return None, "지점이 양끝 지명 사이에 있지 않음"
        evidence = "양끝 지명 좌표"
    elif a or b:
        vector = b or (-a[0], -a[1])
        size = math.hypot(*vector)
        if not 150 <= size <= 3000:
            return None, "한쪽 지명만 확인되고 거리가 부적합"
        evidence = "한쪽 지명 좌표"
    else:
        return None, "진행 방향 지명의 위치 근거 없음"
    return [round(v / size, 4) for v in vector], evidence


def extract(directory, osm=OSM):
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    expected = {s["file"]: s["sha256"] for s in manifest["sources"]}
    files, values, points, excluded = {}, {}, None, {}
    for month in MONTHS:
        name = month + ".xlsx"
        path = Path(directory) / name
        digest = sha256(path.read_bytes()).hexdigest()
        if digest != expected[name]:
            raise ValueError(f"TOPIS 원본 해시 불일치 {name}")
        files[name] = digest
        with ZipFile(path) as book:
            strings = [
                "".join(v.itertext()) for v in ET.fromstring(book.read("xl/sharedStrings.xml"))
            ]
            sites, rejected = read_points(sheet(book, 3, strings))
            excluded.update(rejected)
            if points is None:
                points = sites
            for code in set(points) | set(sites):
                if points.get(code) != sites.get(code):
                    excluded.setdefault(code, "월별 지점 정보 변경")
            counts, rejected = read_rows(sheet(book, 2, strings), sites, month)
            excluded.update(rejected)
            for key, sample in counts.items():
                values.setdefault(key, []).extend(sample)
    places = place_names(osm, points)
    stations = {}
    for code, point in sorted(points.items()):
        if code in excluded:
            continue
        headings = {}
        for direction, label in point["directions"].items():
            vector, evidence = heading(label, (point["lon"], point["lat"]), places)
            headings[direction] = dict(vector=vector, evidence=evidence)
        hours = {
            d: {h: summary(values[code, d, h]) for h in HOURS} for d in DIRECTIONS.values()
        }
        stations[code] = dict(point, headings=headings, hours=hours)
    return dict(
        source="서울특별시 TOPIS 지점별 일자별 교통량 (2025년 7·8월)",
        source_url=manifest["source_url"],
        license=manifest["license"],
        license_url=manifest["license_url"],
        source_sha256=files,
        osm_sha256=sha256(Path(osm).read_bytes()).hexdigest(),
        training=["2025-07-01", "2025-08-31"],
        unit="vehicles/hour",
        hours=HOURS,
        method=(
            "토·일에 시작한 저녁의 21·22·23시와 다음날 0시. 결측은 제외하고 0은 포함. "
            "0시가 9월인 표본은 제외. days는 유효일 수. 속도 자료는 없음."
        ),
        stations=stations,
        excluded=dict(sorted(excluded.items())),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--xlsx", type=Path, required=True, help="202507·202508.xlsx 폴더")
    parser.add_argument("--osm", type=Path, default=OSM)
    args = parser.parse_args()
    data = extract(args.xlsx, args.osm)
    temporary = PROFILE.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    temporary.replace(PROFILE)
    known = sum(
        all(h["vector"] for h in s["headings"].values()) for s in data["stations"].values()
    )
    print(
        f"집계 지점 {len(data['stations'])}곳, 제외 {len(data['excluded'])}곳, "
        f"양방향 지명 근거 {known}곳 → {PROFILE}"
    )


if __name__ == "__main__":
    main()
