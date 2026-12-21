"""Fit D-44 directional hourly volume profiles. Python 3.9+, offline by default."""
import argparse
import csv
from datetime import date, timedelta
from hashlib import sha256
from io import StringIO
import json
import math
from pathlib import Path
from statistics import mean
from xml.etree import ElementTree as ET
from zipfile import ZipFile

BASE = Path(__file__).resolve().parent
HOURS = [f"{h:02}" for h in range(24)]
DIRECTIONS = {"유입": "inbound", "유출": "outbound"}
SPLIT = date(2025, 9, 1)


def weekends():
    day = date(2025, 7, 1)
    while day < date(2025, 10, 1):
        if day.weekday() in (5, 6):
            yield day
        day += timedelta(days=1)


def sheet(book, number, strings):
    """Read the pinned TOPIS layout, respecting missing cells."""
    with book.open(f"xl/worksheets/sheet{number}.xml") as file:
        for _, row in ET.iterparse(file):
            if not row.tag.endswith("}row"):
                continue
            cells = {}
            for cell in row:
                column = cell.attrib["r"].rstrip("0123456789")
                raw = cell.findtext("{*}v")
                cells[column] = strings[int(raw)] if cell.get("t") == "s" else raw
            row.clear()
            yield cells


def extract(directory, meta):
    """Select one point and calendar weekends. Keep just hourly aggregates."""
    selected = {}
    days = {d.strftime("%Y%m%d"): d.isoformat() for d in weekends()}
    for item in meta["sources"]:
        path = directory / item["file"]
        if sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError(f"원자료 해시 불일치 {path}")
        with ZipFile(path) as book:
            strings = ["".join(v.itertext()) for v in ET.fromstring(book.read("xl/sharedStrings.xml"))]
            point, = (r for r in sheet(book, 3, strings) if r["A"] == "D-44")
            if (float(point["D"]), float(point["E"])) != (meta["lat"], meta["lon"]):
                raise ValueError("D-44 좌표 변경")
            rows = sheet(book, 2, strings)
            header = next(rows)
            expected = [f"{h}시" for h in range(24)]
            columns = [col for col, name in header.items() if name in expected]
            if [header[c] for c in columns] != expected:
                raise ValueError("시간 열 확인 필요")
            for row in rows:
                if row.get("E") != "D-44" or row.get("A") not in days:
                    continue
                direction = DIRECTIONS[row["F"]]
                key = days[row["A"]], direction
                if row["G"] != meta["directions"][direction] or key in selected:
                    raise ValueError(f"방향 또는 중복 확인 필요 {key}")
                selected[key] = [int(row[c]) for c in columns]
    buf = StringIO()
    output = csv.writer(buf, lineterminator="\n")
    output.writerow(["date_kst", "direction", *HOURS])
    for key, counts in sorted(selected.items()):
        output.writerow([*key, *counts])
    return buf.getvalue()


def parse(text):
    rows = csv.reader(StringIO(text))
    if next(rows) != ["date_kst", "direction", *HOURS]:
        raise ValueError("시간 열 오류")
    result = {}
    for day, direction, *fields in rows:
        key = date.fromisoformat(day), direction
        values = list(map(int, fields))
        if len(values) != 24 or min(values) < 0 or key in result:
            raise ValueError(f"중복 또는 잘못된 관측 {key}")
        result[key] = values
    if set(result) != {(d, name) for d in weekends() for name in DIRECTIONS.values()}:
        raise ValueError("기간 또는 방향 누락")
    return result


def scores(prediction, observations):
    # Compare against individual days, not the sample mean of the same days.
    hourly = [abs(prediction - value) for value in observations]
    gehs = [math.sqrt(2 * err**2 / (prediction + value)) if prediction + value else 0
            for value, err in zip(observations, hourly)]
    return {"mae": round(mean(hourly), 3), "rmse": round(math.sqrt(mean(v*v for v in hourly)), 3),
            "mean_geh": round(mean(gehs), 3), "geh_lt_5": sum(v < 5 for v in gehs)}


def calibrate(observations, meta):
    training = [d for d in weekends() if d < SPLIT]
    validation = [d for d in weekends() if d >= SPLIT]
    output = {"station": "D-44", "name": meta["name"], "lat": meta["lat"], "lon": meta["lon"],
              "source": meta["source"], "unit": "vehicles/hour", "timezone": "Asia/Seoul",
              "day_filter": "Saturday/Sunday", "training_days": len(training),
              "holdout_days": len(validation), "targets": {}, "holdout": {}, "errors_22": {}}
    for direction in DIRECTIONS.values():
        fit = [observations[d, direction] for d in training]
        check = [observations[d, direction] for d in validation]
        profile = list(map(mean, zip(*fit)))
        output["targets"][direction] = profile
        output["holdout"][direction] = list(map(mean, zip(*check)))
        output["errors_22"][direction] = {
            group: scores(profile[22], [counts[22] for counts in subset])
            for group, subset in (("training", fit), ("holdout", check))}
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xlsx", type=Path, help="TOPIS 원본 202507.xlsx~202509.xlsx 폴더")
    parser.add_argument("--check", action="store_true", help="기존 산출물과 대조만 수행")
    args = parser.parse_args()
    meta = json.loads((BASE / "d44.meta.json").read_text(encoding="utf-8"))
    measurements = BASE / "d44.csv"
    raw = extract(args.xlsx, meta) if args.xlsx else measurements.read_text(encoding="utf-8")
    if sha256(raw.encode()).hexdigest() != meta["csv_sha256"]:
        raise ValueError("D-44 집계 해시 불일치")
    result = calibrate(parse(raw), meta)
    target = BASE / "targets.json"
    text = json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n"
    provenance = {k: meta[k] for k in ("source", "source_url", "license", "license_url", "retrieved_kst")}
    provenance.update(script="seoul/calibrate.py", input="seoul/d44.csv",
                      input_sha256=meta["csv_sha256"], output_sha256=sha256(text.encode()).hexdigest(),
                      fit="2025-07-01/2025-08-31", holdout="2025-09-01/2025-09-30",
                      method="Calendar Saturday/Sunday by direction and KST hour, arithmetic mean")
    files = {target: text, BASE / "targets.meta.json": json.dumps(provenance, ensure_ascii=False, indent=2) + "\n"}
    if args.xlsx:
        files[measurements] = raw
    for path, body in files.items():
        if args.check:
            if path.read_bytes() != body.encode():
                raise SystemExit(f"D-44 산출물 불일치 {path.name}")
        else:
            path.write_bytes(body.encode())
    for direction in DIRECTIONS.values():
        print(direction, "22h", result["targets"][direction][22], result["holdout"][direction][22],
              result["errors_22"][direction])


if __name__ == "__main__":
    main()
