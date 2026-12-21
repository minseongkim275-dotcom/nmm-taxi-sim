"""Directional TOPIS counts near Jamsil, 22:00–23:00 KST. Offline by default."""

import argparse
import json
import math
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from statistics import mean
from xml.etree import ElementTree as ET
from zipfile import ZipFile

if __package__:
    from .calibrate import DIRECTIONS, SPLIT, scores, sheet
else:
    from calibrate import DIRECTIONS, SPLIT, scores, sheet

BASE = Path(__file__).resolve().parent
MANIFEST = BASE / "d44.meta.json"
OBSERVATIONS = BASE / "jamsil.observations.json"
TARGETS = BASE / "jamsil.json"
CENTER = {"lon": 127.0736, "lat": 37.5159}
RADIUS_M = 2500
START, STOP = date(2025, 7, 1), date(2025, 10, 1)
DAYS = [START + timedelta(days=i) for i in range((STOP - START).days)]


def distance_m(lat, lon):
    """Great-circle distance on a sphere with a 6,371 km radius."""
    a, b = math.radians(CENTER["lat"]), math.radians(lat)
    e = math.radians(lon - CENTER["lon"])
    h = math.sin((b - a) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(e / 2) ** 2
    return 12_742_000 * math.asin(math.sqrt(h))


def nearby(rows):
    stations = {}
    for row in rows:
        if row.get("A") in (None, "지점번호") or not row.get("D") or not row.get("E"):
            continue
        lat, lon = float(row["D"]), float(row["E"])
        if distance_m(lat, lon) > RADIUS_M:
            continue
        code = row["A"]
        road, incoming = row["H"].split("]", 1)
        other_road, outgoing = row["I"].split("]", 1)
        if code in stations or road != other_road:
            raise ValueError(f"지점 또는 도로명 확인 필요 {code}")
        stations[code] = {
            "name": row["B"],
            "type": row["C"],
            "road": road.lstrip("["),
            "lat": lat,
            "lon": lon,
            "directions": {"inbound": incoming, "outbound": outgoing},
        }
    return stations


def extract(directory):
    """Preserve explicit blank cells separately from zero vehicle counts."""
    sites = None
    for source in json.loads(MANIFEST.read_bytes())["sources"]:
        path = directory / source["file"]
        if sha256(path.read_bytes()).hexdigest() != source["sha256"]:
            raise ValueError(f"TOPIS 원자료 해시 불일치 {path}")
        with ZipFile(path) as book:
            strings = [
                "".join(v.itertext()) for v in ET.fromstring(book.read("xl/sharedStrings.xml"))
            ]
            points = nearby(sheet(book, 3, strings))
            if sites is None:
                sites = points
                counts = {k: {} for k in points}
            elif sites != points:
                raise ValueError(f"TOPIS 지점 정보 변경 {path}")
            rows = sheet(book, 2, strings)
            header = next(rows)
            (column,) = [col for col, label in header.items() if label == "22시"]
            for row in rows:
                code = row.get("E")
                if code not in points:
                    continue
                day = datetime.strptime(row["A"], "%Y%m%d").date().isoformat()
                direction = DIRECTIONS[row["F"]]
                point = points[code]
                values = counts[code].setdefault(day, {})
                if row["D"] != point["name"] or row["G"] != point["directions"][direction]:
                    raise ValueError(f"지점명 또는 방향 불일치 {code} {day}")
                if direction in values:
                    raise ValueError(f"방향 중복 {code} {day} {direction}")
                value = row.get(column)
                values[direction] = int(value) if value is not None else None
    return {k: {**site, "counts": counts[k]} for k, site in sites.items()}


def profile(counts, weekend):
    days = [day for day in DAYS if (day.weekday() >= 5) == weekend]
    result = {"targets": {}, "holdout": {}, "training_days": {}, "holdout_days": {}, "errors": {}}
    for direction in DIRECTIONS.values():
        fit, check = [], []
        for day in days:
            value = counts[day.isoformat()][direction]
            if value is None:
                continue
            if type(value) is not int or value < 0:
                raise ValueError(f"잘못된 교통량 {day} {direction}")
            (fit if day < SPLIT else check).append(value)
        if not fit or not check:
            raise ValueError(f"보정 또는 검증 자료 부족 {direction}")
        target = mean(fit)
        result["targets"][direction] = target
        result["holdout"][direction] = mean(check)
        result["training_days"][direction] = len(fit)
        result["holdout_days"][direction] = len(check)
        result["errors"][direction] = {
            "training": scores(target, fit),
            "holdout": scores(target, check),
        }
    return result


def encode(data):
    return (
        json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n"
    ).encode()


def calibrate(sites):
    meta = json.loads(MANIFEST.read_bytes())
    stations = {}
    for code, site in sorted(sites.items()):
        distance = distance_m(site["lat"], site["lon"])
        if not distance <= RADIUS_M:
            raise ValueError(f"반경 밖 지점 {code}")
        counts = site["counts"]
        if set(counts) != {day.isoformat() for day in DAYS} or any(
            set(values) != set(DIRECTIONS.values()) for values in counts.values()
        ):
            raise ValueError(f"일자 또는 방향 누락 {code}")
        stations[code] = {
            **{k: v for k, v in site.items() if k != "counts"},
            "distance_m": round(distance, 1),
            **profile(counts, weekend=True),
            "weekdays": profile(counts, weekend=False),
        }
    return {
        **{k: meta[k] for k in ("source", "source_url", "retrieved_kst", "license", "license_url")},
        "source_manifest": "seoul/" + MANIFEST.name,
        "source_manifest_sha256": sha256(MANIFEST.read_bytes()).hexdigest(),
        "observations": "seoul/" + OBSERVATIONS.name,
        "observations_sha256": sha256(encode(sites)).hexdigest(),
        "center": CENTER,
        "radius_m": RADIUS_M,
        "hour": 22,
        "timezone": "Asia/Seoul",
        "unit": "vehicles/hour",
        "day_filter": "Saturday/Sunday",
        "training": [START.isoformat(), (SPLIT - timedelta(days=1)).isoformat()],
        "validation": [SPLIT.isoformat(), (STOP - timedelta(days=1)).isoformat()],
        "method": "지점·방향별 토일 평균. weekdays는 별도 월~금 평균. 결측은 방향별로 제외한다.",
        "stations": stations,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xlsx", type=Path, help="TOPIS 원본 3개 파일이 있는 폴더")
    parser.add_argument("--check", action="store_true", help="저장된 값과 대조만 수행")
    args = parser.parse_args()
    sites = extract(args.xlsx) if args.xlsx else json.loads(OBSERVATIONS.read_bytes())
    report = calibrate(sites)
    files = {TARGETS: encode(report)}
    if args.xlsx or args.check:
        files[OBSERVATIONS] = encode(sites)
    for path, body in files.items():
        if args.check:
            if path.read_bytes() != body:
                raise SystemExit(f"TOPIS 산출물 불일치 {path.name}")
        else:
            path.write_bytes(body)
    for code, site in report["stations"].items():
        print(code, site["name"], "22시", site["targets"], "9월", site["holdout"])


if __name__ == "__main__":
    main()
