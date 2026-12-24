"""be-forecast.v0.1 시계, 단위, CSV 열, JSON 검사. 표준 라이브러리만 쓴다(E 묶음에 그대로 복사)."""

import csv
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re

VERSION = "be-forecast.v0.1"
ZONES = ("A", "B", "C")
HORIZONS = (5, 10)
VALID_S = 120
UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
KEY = ["scenario_id", "run_id", "show_id", "zone_id"]
COUNTS = [
    "new_people", "canceled_people", "expired_people", "boarded_people",
    "unassigned_people", "provisional_people", "assigned_not_boarded_people", "waiting_people",
    "available_vehicles", "inbound_vehicles", "occupied_bays", "free_bays",
]  # fmt: skip
MINUTE = KEY + ["bucket_at", "scheduled_end_at", "expected_attendance", *COUNTS, "is_closed"]
CSV_COLUMNS = {
    "zone_minutes.csv": MINUTE,
    "zone_targets.csv": KEY + [
        "bucket_at", "new_people_5m", "new_people_15m", "boarded_people_5m",
        "y_new_people_5m", "y_new_people_10m", "y_waiting_people_5m", "y_waiting_people_10m",
    ],
    "entrance_passages.csv": KEY + ["entrance_id", "vehicle_id", "entered_at", "exited_at"],
    "entrance_targets.csv": KEY + [
        "entrance_id", "bucket_at", "free_flow_seconds", "entering_vehicle_count",
        "observed_travel_seconds", "y_travel_seconds_5m", "y_travel_seconds_10m",
    ],
}  # fmt: skip
B_FIELDS = {"contract_version", "show_id", "zone_id", *MINUTE[4:]}
TEXT = re.compile(r"(_id|_at|_name|name|unit|value|reason|field|target|flag|split|outcome|lane|edge)$")


# 시계와 반올림 ------------------------------------------------------------


def parse(text):
    if not isinstance(text, str) or not UTC.fullmatch(text):
        raise ValueError(f"UTC 초 형식이 아닙니다. {text!r}")
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def stamp(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def shift(text, seconds):
    return stamp(parse(text) + timedelta(seconds=seconds))


def between(first, second):
    """second - first, in whole seconds."""
    return int((parse(second) - parse(first)).total_seconds())


def known_at(second):
    """A fractional event is known at the first whole second that is not before it."""
    return math.ceil(second)


def round_half_up(value):
    return math.floor(value + 0.5)


def median_seconds(values):
    values = sorted(values)
    if not values:
        return None
    n = len(values) // 2
    return round_half_up(values[n] if len(values) % 2 else (values[n - 1] + values[n]) / 2)


class Clock:
    """Simulation second 0 at a fixed UTC moment. Never reads the computer's clock."""

    def __init__(self, epoch):
        self.epoch = stamp(parse(epoch))

    def at(self, second):
        if second != int(second):
            raise ValueError("정수 초만 변환할 수 있습니다.")
        return shift(self.epoch, int(second))

    def sim(self, text):
        return between(self.epoch, text)


# CSV ----------------------------------------------------------------------


def _typed(name, text):
    if text == "" or text is None:
        return None
    if TEXT.search(name) or name in ("fold", "demand_group", "source"):
        return text
    try:
        return int(text)
    except ValueError:
        try:
            return float(text)
        except ValueError:
            return text


def read_csv(path):
    """Typed rows. A blank cell is None and never 0."""
    with Path(path).open(encoding="utf-8", newline="") as source:
        return [{k: _typed(k, v) for k, v in row.items()} for row in csv.DictReader(source)]


def write_csv(path, rows, columns):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as target:
        writer = csv.writer(target, lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            values = [row[c] for c in columns]
            writer.writerow(["" if v is None else int(v) if v is True or v is False else v for v in values])


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


# 파생값 --------------------------------------------------------------------


def pressure(waiting, capacity):
    """(wait_seconds, remaining_capacity_people, level). All None unless both are known."""
    if waiting is None or not capacity:
        return None, None, None
    wait = 60 * math.ceil(round(waiting / capacity, 9))
    left = max(0, math.floor(round(5 * capacity, 9)) - waiting)
    return wait, left, "LOW" if wait < 420 else "MEDIUM" if wait < 720 else "HIGH"


def delay(travel, free_flow):
    if travel is None:
        return None, None
    late = max(0, travel - free_flow)
    return late, "LOW" if late < 30 else "MEDIUM" if late < 60 else "HIGH"


# JSON 검사 ------------------------------------------------------------------


class Problem(ValueError):
    pass


def _need(ok, text):
    if not ok:
        raise Problem(text)


def _count(value, name, null=False, least=0):
    if value is None and null:
        return
    _need(type(value) is int and value >= least, f"{name} 정수 범위 오류")


def _text(value, name):
    _need(isinstance(value, str) and value, f"{name} 문자열 누락")


def _time(value, name, minute=False):
    try:
        moment = parse(value)
    except ValueError:
        raise Problem(f"{name} 시각 형식 오류")
    _need(not minute or moment.second == 0, f"{name} 분 경계가 아님")


def _fields(row, names, where):
    _need(isinstance(row, dict), f"{where} 객체가 아님")
    _need(set(row) == set(names), f"{where} 열 불일치 {sorted(set(row) ^ set(names))}")


def _bundle(rows, at):
    _need(isinstance(rows, list) and 1 <= len(rows) <= 3, "구역은 1~3개여야 함")
    for row in rows:
        _need(isinstance(row, dict), "객체가 아님")
        _need(row.get("contract_version") == VERSION, "계약 버전 불일치")
        _text(row.get("show_id"), "show_id")
        _need(row.get("zone_id") in ZONES, "모르는 구역")
        _time(row.get(at), at, minute=True)
    _need(len({r["zone_id"] for r in rows}) == len(rows), "구역 중복")
    _need(len({(r["show_id"], r[at]) for r in rows}) == 1, "회차 또는 시각 혼합")


def _check_b(rows):
    _bundle(rows, "bucket_at")
    for row in rows:
        _fields(row, B_FIELDS, "구역")
        _time(row["scheduled_end_at"], "scheduled_end_at")
        _count(row["expected_attendance"], "expected_attendance", null=True)
        for name in COUNTS:
            _count(row[name], name)
        _need(type(row["is_closed"]) is bool, "is_closed 형식 오류")
        problem = balance_problem(row)
        _need(problem is None, problem)


def balance_problem(row):
    if row["waiting_people"] != row["unassigned_people"] + row["assigned_not_boarded_people"]:
        return "미탑승 인원 합계 불일치"
    if row["provisional_people"] > row["unassigned_people"]:
        return "임시 확보 인원이 미배정 인원보다 많음"
    if row["is_closed"] and row["free_bays"]:
        return "통제 중 빈 칸"
    return None


E_FIELDS = (
    "contract_version", "show_id", "zone_id", "forecast_id", "as_of", "valid_until", "source",
    "model_version", "entrance_observations", "forecasts",
)  # fmt: skip
F_FIELDS = (
    "horizon_min", "target_at", "new_request_people", "waiting_people",
    "capacity_people_per_min", "wait_seconds", "remaining_capacity_people", "congestion_level",
    "inbound_vehicles", "free_bays", "entrances",
)  # fmt: skip


def _check_e(rows):
    _bundle(rows, "as_of")
    ids = []
    for row in rows:
        _fields(row, E_FIELDS, "예측")
        for name in ("forecast_id", "model_version"):
            _text(row[name], name)
        ids.append(row["forecast_id"])
        _need(row["source"] in ("SIMULATION", "OBSERVED"), "source 오류")
        _time(row["valid_until"], "valid_until", minute=True)
        _need(0 < between(row["as_of"], row["valid_until"]) <= VALID_S, "유효 시각 오류")
        free = {}
        _need(isinstance(row["entrance_observations"], list), "진입로 관측 목록 누락")
        for item in row["entrance_observations"]:
            _fields(
                item,
                ("entrance_id", "free_flow_seconds", "entering_vehicle_count", "observed_travel_seconds"),
                "진입로 관측",
            )
            _text(item["entrance_id"], "entrance_id")
            _need(item["entrance_id"] not in free, "진입로 중복")
            _count(item["free_flow_seconds"], "free_flow_seconds", least=1)
            _count(item["entering_vehicle_count"], "entering_vehicle_count", null=True)
            _count(item["observed_travel_seconds"], "observed_travel_seconds", null=True)
            free[item["entrance_id"]] = item["free_flow_seconds"]
        _need(isinstance(row["forecasts"], list) and len(row["forecasts"]) == 2, "예측은 두 건이어야 함")
        for horizon, item in zip(HORIZONS, row["forecasts"]):
            _forecast(item, horizon, row["as_of"], free)
        first, second = (f["new_request_people"] for f in row["forecasts"])
        _need(first is None or second is None or second >= first, "10분 누적 신규가 5분보다 작음")
    _need(len(set(ids)) == len(ids), "예측 ID 중복")


def _forecast(item, horizon, as_of, free):
    _fields(item, F_FIELDS, "예측 값")
    _need(type(item["horizon_min"]) is int and item["horizon_min"] == horizon, "지평 순서 오류")
    _need(item["target_at"] == shift(as_of, 60 * horizon), "목표 시각 오류")
    for name in (
        "new_request_people", "waiting_people", "wait_seconds", "remaining_capacity_people",
        "inbound_vehicles", "free_bays",
    ):  # fmt: skip
        _count(item[name], name, null=True)
    q = item["capacity_people_per_min"]
    _need(
        q is None or (type(q) in (int, float) and math.isfinite(q) and q >= 0), "처리 능력 형식 오류"
    )
    wait, left, grade = pressure(item["waiting_people"], q)
    _need((item["wait_seconds"], item["remaining_capacity_people"]) == (wait, left), "대기 산식 불일치")
    _need(item["congestion_level"] == grade, "대기 등급 불일치")
    _need(isinstance(item["entrances"], list), "진입로 예측 목록 누락")
    seen = set()
    for road in item["entrances"]:
        _fields(road, ("entrance_id", "travel_seconds", "delay_seconds", "congestion_level"), "진입로")
        _need(road["entrance_id"] in free and road["entrance_id"] not in seen, "진입로 미등록 또는 중복")
        seen.add(road["entrance_id"])
        _count(road["travel_seconds"], "travel_seconds", null=True)
        want = delay(road["travel_seconds"], free[road["entrance_id"]])
        _need((road["delay_seconds"], road["congestion_level"]) == want, "진입로 지연 산식 불일치")


def _problem(check, rows):
    try:
        check(rows)
    except Problem as error:
        return str(error)
    except (TypeError, KeyError, AttributeError) as error:
        return f"구조 오류 {error!r}"
    return None


def problem_b_to_e(rows):
    """None when valid, otherwise the first reason."""
    return _problem(_check_b, rows)


def problem_e_to_b(rows):
    return _problem(_check_e, rows)


def b_to_e(rows):
    """Contract objects from zone_minutes rows of one minute, in zone order."""
    return [
        dict(
            contract_version=VERSION,
            **{k: row[k] for k in ("show_id", "zone_id", *MINUTE[4:-1])},
            is_closed=bool(row["is_closed"]),
        )
        for row in sorted(rows, key=lambda r: r["zone_id"])
    ]
