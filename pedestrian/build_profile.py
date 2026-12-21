"""Build a 60-minute proxy profile from Seoul's public hourly station aggregates.

No dependencies or credentials. Download the 24 monthly aggregates only with --fetch.
The checked-in CSV is sufficient for offline reproduction and validation.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import time
from datetime import date
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
CSV = ROOT / "station_hourly.csv"
META = ROOT / "station_hourly.meta.json"
PROFILE = ROOT / "profile.json"
SOURCE = "https://data.seoul.go.kr/dataList/OA-12252/S/1/datasetView.do?tab=A"
API = "http://openapi.seoul.go.kr:8088/sample/json/CardSubwayTime/1/5/{month}/%20/"
STATION = "종합운동장"
LINES = ("2호선", "9호선2~3단계")
TRAIN, TEST = 2024, 2025
MONTHS = [f"{year}{month:02}" for year in (TRAIN, TEST) for month in range(1, 13)]
FIELDS = ("month", "line", "station", "board_21", "board_22", "board_23")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def retrieve(month):
    # The public sample endpoint allows five results. Expect two lines per month.
    url = API.format(month=month) + quote(STATION) + "/"
    for attempt in range(3):
        try:
            with urlopen(url, timeout=15) as response:
                raw = response.read()
            dataset = json.loads(raw)["CardSubwayTime"]
            if dataset["RESULT"]["CODE"] != "INFO-000" or dataset["list_total_count"] != len(LINES):
                raise ValueError(f"{month} expected {len(LINES)} station lines")
            rows = []
            for r in dataset["row"]:
                if r["USE_MM"] != month or r["STTN"] != STATION:
                    raise ValueError(f"{month} unexpected month or station")
                counts = [r[f"HR_{hour}_GET_ON_NOPE"] for hour in (21, 22, 23)]
                if not all(n >= 0 and int(n) == n for n in counts):
                    raise ValueError(f"{month} invalid boarding count")
                rows.append((month, r["SBWY_ROUT_LN_NM"], STATION, *map(int, counts)))
            return sorted(rows), sha256(raw)
        except (OSError, KeyError, json.JSONDecodeError) as exc:
            if attempt == 2:
                raise RuntimeError(f"{month} could not read OA-12252") from exc
            time.sleep(1 + attempt)


def fetch():
    output, digests = io.StringIO(newline=""), {}
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(FIELDS)
    for month in MONTHS:
        rows, digests[month] = retrieve(month)
        writer.writerows(rows)
        time.sleep(0.15)
    data = output.getvalue().encode("utf-8")
    metadata = {
        "provider": "서울특별시 교통카드 정산시스템",
        "title": "서울시 지하철 호선별 역별 시간대별 승하차 인원 정보",
        "source": SOURCE,
        "url_template": API + quote(STATION) + "/",
        "license": "서울 열린데이터광장 OA-12252 · 이용허락범위 제한 없음",
        "retrieved": date.today().isoformat(),
        "script": "pedestrian/build_profile.py --fetch",
        "fields": "USE_MM, SBWY_ROUT_LN_NM, STTN, HR_{21,22,23}_GET_ON_NOPE",
        "unit": "명 · 해당 월의 시간대별 승차 인원 합계, 서울 시각",
        "csv_sha256": sha256(data),
        "response_sha256": digests,
    }
    return data, metadata


def read_counts(data):
    reader = csv.DictReader(io.StringIO(data.decode("utf-8")))
    if tuple(reader.fieldnames or []) != FIELDS:
        raise ValueError("unexpected CSV header")
    counts = {}
    for row in reader:
        key = (row["month"], row["line"])
        if row["station"] != STATION or key in counts:
            raise ValueError(f"unexpected station or duplicate {key}")
        values = [int(row[f"board_{hour}"]) for hour in (21, 22, 23)]
        if any(n < 0 for n in values):
            raise ValueError(f"negative count {key}")
        counts[key] = values
    if set(counts) != {(month, line) for month in MONTHS for line in LINES}:
        raise ValueError("expected complete 24-month coverage for both lines")
    return {month: [sum(counts[month, line][i] for line in LINES) for i in range(3)]
            for month in MONTHS}


def fit(counts):
    def year_rows(year):
        return [counts[month] for month in MONTHS if month.startswith(str(year))]

    def totals(year):
        return {f"board_{hour}": sum(values) for hour, values in
                zip((21, 22, 23), zip(*year_rows(year)))}

    train, test = totals(TRAIN), totals(TEST)
    if train["board_22"] <= 0 or train["board_23"] <= 0 or test["board_23"] <= 0:
        raise ValueError("insufficient station traffic for the model")

    # A constant log slope over the two hours gives exactly this integral ratio.
    # The ratio is estimated solely from the training year. No five-minute data exists here.
    ratio = train["board_23"] / train["board_22"]
    step = 5
    raw = [ratio ** (minute / 60) for minute in range(0, 60, step)]
    mass = math.fsum(raw)
    weights = [x / mass for x in raw]
    if not all(math.isfinite(w) and w >= 0 for w in weights) or not math.isclose(sum(weights), 1):
        raise ValueError("invalid profile")
    errors = [ratio * h22 - h23 for _, h22, h23 in year_rows(TEST)]
    return {
        "station": STATION, "lines": list(LINES), "source": SOURCE,
        "status": "proxy", "observed_resolution_min": 60, "resolution_min": step,
        "start_hour": 22, "horizon_min": 60, "weights": weights,
        "method": "종합운동장역 월별 22시·23시 승차량 비율로 지수 곡선을 맞추고 첫 한 시간을 5분씩 나눠 정규화했습니다.",
        "caveat": "승차량은 역 이용자 전체의 집계입니다. 5분별 퇴장 분포는 추정이며 공연 관객 수와 택시 수요는 별도 가정입니다.",
        "calibration": {"year": TRAIN, "months": 12, **train, "hourly_ratio": ratio},
        "validation": {
            "year": TEST, "months": 12, **test,
            "predicted_board_23": round(test["board_22"] * ratio, 2),
            "wape_pct": round(100 * sum(abs(e) for e in errors) / test["board_23"], 2),
            "mae_per_month": round(sum(abs(e) for e in errors) / len(errors), 2),
            "target": "검증 연도의 월별 22시 승차량으로 23시 승차량을 예측한 오차입니다. 5분별 퇴장 곡선은 검증하지 못했습니다.",
        },
    }


def encode(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fetch", action="store_true", help="Refresh Seoul OA-12252 source rows")
    mode.add_argument("--check", action="store_true", help="Check offline without writing")
    args = parser.parse_args()
    data, meta = fetch() if args.fetch else (CSV.read_bytes(), json.loads(META.read_bytes()))
    if sha256(data) != meta["csv_sha256"]:
        raise ValueError("station_hourly.csv hash does not match its metadata")
    profile = fit(read_counts(data))
    profile["input_sha256"] = meta["csv_sha256"]
    if args.check:
        # pow() can differ by a final bit across system math libraries.
        stored = json.loads(PROFILE.read_bytes())
        expected, actual = profile["weights"], stored.pop("weights", [])
        if (stored != {k: v for k, v in profile.items() if k != "weights"} or
                len(expected) != len(actual) or
                not all(math.isclose(x, y, rel_tol=1e-14) for x, y in zip(expected, actual))):
            raise ValueError("rebuild profile.json with python3 pedestrian/build_profile.py")
    else:
        if args.fetch:
            CSV.write_bytes(data)
            META.write_bytes(encode(meta))
        PROFILE.write_bytes(encode(profile))
    print(json.dumps(profile, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
