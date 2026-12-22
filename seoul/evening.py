"""Generate weekend evening profiles with python3 -m seoul.evening --xlsx TOPIS_DIR."""

import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean, quantiles, stdev
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from .calibrate import DIRECTIONS, sheet
from .jamsil import MANIFEST, RADIUS_M, distance_m, encode

MONTHS = ("202507", "202508")
HOURS = ("21", "22", "23")
BBOX = (127.0441, 37.4929, 127.1031, 37.5389)
OUTPUT = Path(__file__).with_name("evening.json")


def points(rows):
    """Include the rectangular map corners beyond the original 2.5 km radius."""
    west, south, east, north = BBOX
    result = {}
    for row in rows:
        code = row.get("A")
        if code in (None, "지점번호") or not row.get("D") or not row.get("E"):
            continue
        lat, lon = float(row["D"]), float(row["E"])
        if not (west <= lon <= east and south <= lat <= north):
            continue
        road, inbound = row["H"].split("]", 1)
        back, outbound = row["I"].split("]", 1)
        if code in result or road != back:
            raise ValueError(f"지점 또는 도로명 오류 {code}")
        result[code] = dict(
            name=row["B"],
            type=row["C"],
            road=road.lstrip("["),
            lat=lat,
            lon=lon,
            distance_m=distance_m(lat, lon),
            directions=dict(inbound=inbound, outbound=outbound),
        )
    return result


def read_rows(rows, metadata, month):
    if month not in MONTHS:
        raise ValueError("2025년 7·8월 자료만 사용합니다.")
    header = next(rows)
    columns = {}
    for hour in HOURS:
        (column,) = [key for key, label in header.items() if label == hour + "시"]
        columns[hour] = column
    counts = {
        (code, direction, hour): []
        for code in metadata
        for direction in DIRECTIONS.values()
        for hour in HOURS
    }
    seen = set()
    for row in rows:
        code, day = row.get("E"), row.get("A")
        if code not in metadata or not day or not day.startswith(month):
            continue
        if datetime.strptime(day, "%Y%m%d").weekday() < 5:
            continue
        direction = DIRECTIONS[row["F"]]
        point = metadata[code]
        key = (day, code, direction)
        if key in seen or row["D"] != point["name"] or row["G"] != point["directions"][direction]:
            raise ValueError(f"지점·진행방향 또는 중복 확인 필요 {key}")
        seen.add(key)
        for hour, col in columns.items():
            value = row.get(col)
            if value in (None, ""):
                continue
            count = int(value)
            if count < 0:
                raise ValueError(f"음수 교통량 {key} {hour}시")
            counts[code, direction, hour].append(count)
    return counts


def summary(values):
    if not values:
        return dict(days=0, mean=None, p10=None, p50=None, p90=None, sd=None)
    if len(values) == 1:
        return dict(days=1, mean=values[0], p10=values[0], p50=values[0], p90=values[0], sd=None)
    deciles = quantiles(values, n=10, method="inclusive")
    return dict(
        days=len(values),
        mean=mean(values),
        p10=deciles[0],
        p50=deciles[4],
        p90=deciles[8],
        sd=round(stdev(values), 3),
    )


def extract(directory):
    """Read only the two checksummed summer source files. No held-out data is used."""
    manifest = json.loads(MANIFEST.read_bytes())
    sources = {src["file"]: src for src in manifest["sources"]}
    points_by_code = None
    files, values = {}, {}
    for month in MONTHS:
        name = month + ".xlsx"
        path = directory / name
        digest = sha256(path.read_bytes()).hexdigest()
        if digest != sources[name]["sha256"]:
            raise ValueError(f"TOPIS 원본 해시 불일치 {name}")
        files[name] = digest
        with ZipFile(path) as book:
            strings = [
                "".join(v.itertext()) for v in ET.fromstring(book.read("xl/sharedStrings.xml"))
            ]
            sites = points(sheet(book, 3, strings))
            if points_by_code is None:
                points_by_code = sites
            elif sites != points_by_code:
                raise ValueError(f"검지기 위치나 방향 변경 {name}")
            for key, sample in read_rows(sheet(book, 2, strings), sites, month).items():
                values.setdefault(key, []).extend(sample)
    stations, extra_stations = {}, {}
    for code, point in points_by_code.items():
        destination = stations if point["distance_m"] <= RADIUS_M else extra_stations
        destination[code] = {
            direction: {hour: summary(values[code, direction, hour]) for hour in HOURS}
            for direction in DIRECTIONS.values()
        }
    return dict(
        source="서울특별시 TOPIS 지점별 일자별 교통량 (2025년 7·8월)",
        source_url=manifest["source_url"],
        source_sha256=files,
        retrieved_kst=manifest["retrieved_kst"],
        license=manifest["license"],
        license_url=manifest["license_url"],
        training=["2025-07-01", "2025-08-31"],
        day_filter="Saturday/Sunday",
        timezone="Asia/Seoul",
        hours=HOURS,
        unit="vehicles/hour",
        bbox=BBOX,
        radius_m=RADIUS_M,
        method=(
            "각 시각부터 1시간 동안 방향별 통과 대수. 결측은 지점·방향·시간별로 제외하고 0은 포함한다. "
            "days는 유효일 수, sd는 일별 표본표준편차, p10·p50·p90은 양 끝값을 포함한 선형보간 백분위수다. "
            "extra_stations는 지도 사각형 안이지만 반경 2.5km 밖인 지점이다."
        ),
        metadata=points_by_code,
        stations=stations,
        extra_stations=extra_stations,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xlsx", type=Path, required=True)
    data = extract(parser.parse_args().xlsx)
    OUTPUT.write_bytes(encode(data))
    for code, rows in {**data["stations"], **data["extra_stations"]}.items():
        print(
            code,
            data["metadata"][code]["directions"],
            {key: [(v["mean"], v["days"]) for v in hours.values()] for key, hours in rows.items()},
        )
