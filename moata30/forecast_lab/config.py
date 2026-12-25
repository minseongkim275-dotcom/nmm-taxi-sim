"""실험 조건 한 벌. 값마다 출처(measured / derived / assumed / stress)를 붙인다."""

import copy
import hashlib
import json
from pathlib import Path

VERSION = "forecast-lab.v1"
RUNS = Path(__file__).resolve().parents[1] / "runs"
ROOT = RUNS / "forecast_lab"
DATA = RUNS.parent / "data"
ZONES = ("A", "B", "C")
PATTERNS = ("dispersed", "concentrated", "skewed", "second_wave")
POLICIES = ("P0", "P1", "P2", "P3")
STREAMS = (
    "show", "gates", "parties", "calls", "destinations", "walks", "supply",
    "background", "event_cars", "sumo", "context",
)  # fmt: skip

# 이름: (기본값, 출처)
_TABLE = dict(
    # 시계
    epoch_utc=("2026-12-24T12:30:00Z", "assumed"),
    plan_end_s=(1800, "assumed"),
    warmup_s=(900, "derived"),
    intake_until_s=(5400, "derived"),
    end_s=(7200, "derived"),
    seed=(101, "derived"),
    # 공연과 퇴장
    attendance=(10000, "assumed"),
    expected_attendance=(None, "assumed"),  # None이면 공지 인원 = attendance
    turnout=(0.95, "assumed"),
    usage_rate=(0.01, "assumed"),
    usage_spread=(0.2, "assumed"),
    actual_end_offset_s=(0, "assumed"),
    notices=([], "assumed"),  # [{known_s, plan_end_s, expected_attendance}]
    exit_pattern=("concentrated", "assumed"),
    early_share=(0.1, "assumed"),
    gate_shares=({"A": 0.5, "B": 0.25, "C": 0.25}, "assumed"),
    gate_capacity_per_min=(700, "assumed"),
    # 일행과 호출
    party_mix=({"1": 0.45, "2": 0.4, "3": 0.15}, "assumed"),
    request_timing=({"early": 0.2, "exit": 0.55, "curb": 0.25}, "assumed"),
    wait_limits_s=({"300": 0.1, "600": 0.25, "900": 0.4, "1200": 0.25}, "assumed"),
    nearest_preference=(0.75, "assumed"),
    pool_consent=(0.5, "assumed"),
    destination_mix=({"near": 0.2, "mid": 0.3, "far": 0.2, "outer": 0.3}, "assumed"),
    outer_service_s=([600, 1800], "assumed"),
    walk_factor=([0.85, 1.35], "assumed"),
    max_walk_s=(600, "assumed"),
    # 행동
    cancel_per_min_waiting=(0.01, "assumed"),
    cancel_per_min_assigned=(0.004, "assumed"),
    cancel_growth=(1.0, "assumed"),
    no_show=(0.02, "assumed"),
    no_show_grace_s=(180, "assumed"),
    rep_accept=(0.85, "assumed"),
    driver_accept=(0.85, "assumed"),
    recommend_accept=(0.5, "assumed"),
    # 공급
    taxis=(80, "assumed"),
    onsite_share=(0.1, "assumed"),
    late_shift_share=(0.15, "assumed"),
    early_leave_share=(0.1, "assumed"),
    other_job_share=(0.3, "assumed"),
    dwell_s=(30, "assumed"),
    # 도로
    traffic_scale=(0.35, "assumed"),  # TOPIS 2025년 7·8월 평균에 곱하는 배율
    background_vph=(900, "assumed"),
    junction_blocker_s=(-1, "assumed"),
    reroute_share=(0.0, "assumed"),
    reroute_period_s=(300, "assumed"),
    private_share=(0.2, "assumed"),
    pickup_share=(0.05, "assumed"),
    pickup_stop_share=({"A": 0.2, "B": 0.1, "C": 0.2}, "assumed"),
    pickup_stop_s=(20, "assumed"),
    # 통제와 돌발
    closures=([], "stress"),  # [{zone_id, from_s, until_s}]
    slow_lanes=([], "stress"),  # [{lane, from_s, until_s, speed}]
    disabled_bays=([], "stress"),  # [{bay_id, from_s, until_s}]
    # 관측과 전달
    sensor_gaps=([], "stress"),  # [{entrance_id, from_s, until_s}]
    report_gaps=([], "stress"),  # [{zone_id, from_s, until_s}] 분 집계 유실
    late_report_share=(0.0, "stress"),
    late_report_s=(90, "stress"),
    forecast_delay_s=(7, "assumed"),
    forecast_outages=([], "stress"),  # [{from_s, until_s}]
    quote_mode=("ok", "assumed"),
)
DEFAULTS = {k: v for k, (v, _) in _TABLE.items()}
ORIGIN = {k: o for k, (_, o) in _TABLE.items()}
SHARES = ("party_mix", "request_timing", "wait_limits_s", "destination_mix", "gate_shares")
RATIOS = (
    "turnout", "usage_rate", "early_share", "nearest_preference", "pool_consent", "no_show",
    "rep_accept", "driver_accept", "recommend_accept", "onsite_share", "late_shift_share",
    "early_leave_share", "other_job_share", "private_share", "pickup_share", "late_report_share", "reroute_share",
)  # fmt: skip


def _need(ok, text):
    if not ok:
        raise ValueError(f"시나리오 설정 오류: {text}")


def scenario(**change):
    """Complete, checked settings. Unknown names are errors, not ignored."""
    _need(not set(change) - set(DEFAULTS), f"모르는 항목 {sorted(set(change) - set(DEFAULTS))}")
    c = copy.deepcopy({**DEFAULTS, **change})
    for name in SHARES:
        values = c[name]
        _need(
            values and all(v >= 0 for v in values.values()) and abs(sum(values.values()) - 1) < 1e-9,
            f"{name} 비율 합은 1",
        )
    for name in RATIOS:
        _need(0 <= c[name] <= 1, f"{name}은 0~1")
    _need(set(c["party_mix"]) <= {"1", "2", "3"}, "일행은 1~3명")
    _need(set(c["gate_shares"]) == set(ZONES), "출구 A·B·C 필요")
    stops = c["pickup_stop_share"]
    _need(set(stops) == set(ZONES) and all(0 <= v <= 1 for v in stops.values()), "pickup_stop_share는 A·B·C마다 0~1")
    _need(type(c["pickup_stop_s"]) is int and c["pickup_stop_s"] > 0, "pickup_stop_s는 1 이상 정수")
    _need(c["exit_pattern"] in PATTERNS, "퇴장 방식")
    _need(c["quote_mode"] in ("ok", "missing", "expired"), "견적 방식")
    for name in ("attendance", "gate_capacity_per_min", "taxis", "background_vph", "forecast_delay_s"):
        _need(type(c[name]) is int and c[name] >= 0, f"{name}은 0 이상 정수")
    _need(c["gate_capacity_per_min"] > 0, "출구 처리 인원은 1 이상")
    _need(0 < c["traffic_scale"] <= 1, "traffic_scale은 0 초과 1 이하")
    blocker = c["junction_blocker_s"]
    _need(type(blocker) is int and (blocker == -1 or blocker > 0), "junction_blocker_s는 -1 또는 1 이상 정수")
    _need(type(c["reroute_period_s"]) is int and c["reroute_period_s"] > 0, "reroute_period_s는 1 이상 정수")
    times = [c[k] for k in ("warmup_s", "plan_end_s", "intake_until_s", "end_s")]
    _need(all(type(t) is int and t % 60 == 0 for t in times), "시각은 분 경계의 정수 초")
    _need(c["end_s"] <= 10800, "교통 프로필은 00:30까지")
    _need(c["plan_end_s"] >= 1800, "종료 30분 전부터 관측")
    _need(c["warmup_s"] <= c["plan_end_s"] - 900, "첫 채점 전 15분 이력 필요")
    last = scored_minutes(c)[-1]
    _need(last + 660 <= c["end_s"], "마지막 10분 목표와 진입 집단이 끝나지 않음")
    _need(c["intake_until_s"] <= c["end_s"], "접수 종료가 실행보다 늦음")
    for name, zone_key, known in (
        ("closures", "zone_id", ZONES), ("report_gaps", "zone_id", ZONES), ("forecast_outages", None, ()),
        ("sensor_gaps", "entrance_id", None), ("disabled_bays", "bay_id", None), ("slow_lanes", "lane", None),
    ):  # fmt: skip
        for row in c[name]:
            _need(0 <= row["from_s"] < row["until_s"], f"{name} 구간")
            _need(zone_key is None or known is None or row[zone_key] in known, f"{name} 대상")
    _need(all(0 <= n["known_s"] for n in c["notices"]), "공지 시각")
    return c


def scored_minutes(c):
    """60 minutes from 15 minutes before to 44 minutes after the first announced end."""
    return list(range(c["plan_end_s"] - 900, c["plan_end_s"] + 2700, 60))


def origins(c):
    """Every value not at its default stays an assumption unless it is a stress input."""
    return dict(ORIGIN)


def notices(c):
    """Public schedule: [(known_s, plan_end_s, expected people)], oldest first."""
    people = c["attendance"] if c["expected_attendance"] is None else c["expected_attendance"]
    rows = [(0, c["plan_end_s"], people if people >= 0 else None)]
    for n in sorted(c["notices"], key=lambda n: n["known_s"]):
        rows.append((n["known_s"], n["plan_end_s"], n.get("expected_attendance", rows[-1][2])))
    return rows


def seeds(master):
    """One fixed integer per random stream, independent of the process."""
    return {
        name: int.from_bytes(hashlib.sha256(f"{VERSION}/{master}/{name}".encode()).digest()[:4], "big")
        % 2_000_000_011 + 1
        for name in STREAMS
    }  # fmt: skip


def digest(value):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def output_root(path=ROOT):
    """Resolve links first, then refuse every place that holds other results."""
    path = Path(path).resolve()
    runs = RUNS.resolve()
    for kept in (DATA.resolve(), runs.parent / "map", runs / "concert5"):
        _need(path != kept and kept not in path.parents and path not in kept.parents, f"보존할 경로 {path}")
    if runs in path.parents:
        _need(path == runs / "forecast_lab" or runs / "forecast_lab" in path.parents, f"기존 실행 폴더 {path}")
    return path
