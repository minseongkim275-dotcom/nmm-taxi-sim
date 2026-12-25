"""당시 알 수 있던 관측인지, 정답으로 써도 되는지, 물리 실행이 온전한지를 따로 판정한다."""

from collections import Counter
import gzip
import re

from .collisions import PER_1000
from .contract import median_seconds

RESYNC_S = 60  # 감지가 돌아온 뒤 구간 내 차량을 다시 세는 데 걸리는 시간. 가정값
WINDOW_S = 300
LONG_STOP_S = 600
PHYSICAL = ("collision", "teleport", "vehicle_lost", "emergency_stop")


def road_rows(book, entrances, clock, t, gaps, ids):
    """entrance_inputs rows known at t. book: PassageBook with everything seen so far."""
    result = []
    for road in entrances:
        name = road["entrance_id"]
        mine = [g for g in gaps if g["entrance_id"] == name]
        lost = sum(max(0, min(t, g["until_s"]) - max(t - WINDOW_S, g["from_s"])) for g in mine)
        blind = any(g["from_s"] < t < g["until_s"] + RESYNC_S for g in mine)
        seen = [r for r in book.rows if r["entrance_id"] == name and r["entered_s"] <= t]
        done = [r for r in seen if r["exited_s"] is not None and r["exited_s"] <= t]
        recent = [r["exited_s"] - r["entered_s"] for r in done if r["exited_s"] > t - WINDOW_S]
        told = [
            r["exited_s"] for r in done if not any(g["from_s"] < r["exited_s"] <= g["until_s"] for g in mine)
        ]
        result.append(
            dict(
                scenario_id=ids["scenario_id"],
                run_id=ids["run_id"],
                show_id=ids["show_id"],
                zone_id=road["zone_id"],
                entrance_id=name,
                bucket_at=clock.at(t),
                free_flow_seconds=road["free_flow_seconds"],
                entering_vehicle_count=None if blind else sum(r["closed_s"] is None or r["closed_s"] > t for r in seen),
                observed_travel_seconds=None if lost else median_seconds(recent),
                completed_count_5m=None if lost else len(recent),
                last_observation_age_s=t - max(told) if told else None,
                coverage_ratio=round(1 - lost / min(WINDOW_S, t), 3),
                reason="SENSOR_GAP" if lost or blind else None if recent else "NO_COMPLETIONS",
            )
        )
    return result


def background(path):
    """Other cars that really departed, and those still stuck at the end."""
    cars = unfinished = stuck = 0
    with gzip.open(path, "rt", encoding="utf-8") as source:
        for line in source:
            if "<tripinfo " not in line:
                continue
            a = dict(re.findall(r'(\w+)="([^"]*)"', line))
            if a["vType"] == "taxi" or float(a["depart"]) < 0:
                continue
            cars += 1
            if float(a["arrival"]) < 0:
                unfinished += 1
                stuck += float(a["waitingTime"]) > LONG_STOP_S
    return dict(cars=cars, unfinished=unfinished, long_stop=stuck, long_stop_rate=stuck / cars if cars else 0.0)


def judge(meta, events, hits=None, cars=0):
    """Three separate verdicts. Bad service is data, a broken simulation is not."""
    count = Counter(e["event_type"] for e in events)
    issues = [k.upper() for k in PHYSICAL if count[k]]
    if meta["mismatches"]:
        issues.append("STATE_MISMATCH")
    if meta["balance_errors"]:
        issues.append("BALANCE")
    if meta["end_s"] < meta["planned_end_s"]:
        issues.append("STOPPED_EARLY")
    crashed = [i for i in issues if i != "COLLISION"]
    if hits is None:
        crashed = issues
    elif any(r["taxi"] for r in hits):
        crashed.append("TAXI_COLLISION")
    elif len(hits) * 1000 > PER_1000 * cars:
        crashed.append("COLLISION_LIMIT")
    near = sum(bool(r["near"]) and not r["light"] for r in hits or ())
    return dict(
        physical_ok=not issues,
        train_ok=not crashed,
        policy_ok=not crashed and not near,
        issues=issues,
        train_issues=crashed,
        near_collisions=near,
        counts={k: count[k] for k in (*PHYSICAL, "command_rejected")},
        note="미배차·취소·통제·긴 대기는 결함으로 세지 않음.",
    )
