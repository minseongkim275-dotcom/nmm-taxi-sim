"""01 기준선. 학습 모델이 아니다. 최근 값만 이어 붙이며 표준 라이브러리만 쓴다.

    python3 -m moata_e_kit predict --input b_to_e.json --as-of 2026-12-24T13:00:00Z \\
        --history zone_minutes.csv --passages entrance_passages.csv --output result.json
"""

import argparse
import json
from pathlib import Path
import shutil
import sys

from . import contract, targets

MODEL = "BASELINE-01"
KIT = ("contract.py", "targets.py", "baseline.py", "offline.py", "replay.py", "evaluate.py")
# 01 예시 전용 평시 초. 실제 등록표(entrances.csv)를 주면 쓰지 않는다.
EXAMPLE = [dict(zone_id=z, entrance_id=f"{z}-IN-1", free_flow_seconds=60) for z in contract.ZONES]


def history(current, minutes, as_of):
    """Rows up to as_of. The current minute counts once and must agree with the JSON."""
    rows = [r for r in minutes if r["bucket_at"] <= as_of]
    zones = {}
    for now in current:
        index = targets.by_minute(rows, now["zone_id"])
        same = index.get(as_of)
        if same is not None:
            for name in contract.COUNTS:
                if same[name] != now[name]:
                    raise ValueError(f"현재 분 자료 불일치 {now['zone_id']} {name}")
        index[as_of] = now
        zones[now["zone_id"]] = index
    return zones


def capacity(index, as_of):
    """People boarded per minute while a queue persisted for five known minutes."""
    rows = [index.get(contract.shift(as_of, -60 * k)) for k in range(5)]
    if any(r is None or not r["waiting_people"] for r in rows):
        return None  # 능력을 볼 수 없는 시간. 0으로 쓰지 않는다.
    q = sum(r["boarded_people"] for r in rows) / 5
    return int(q) if q == int(q) else q


def predict(current, minutes, passages, as_of, *, entrances=None, observations=None, model=MODEL):
    """current: b_to_e objects. observations: entrance_inputs rows, preferred over passages."""
    problem = contract.problem_b_to_e(current)
    if problem:
        raise ValueError(f"B 입력 오류: {problem}")
    if any(r["bucket_at"] != as_of for r in current):
        raise ValueError("입력 시각이 기준 시각과 다릅니다.")
    known = {
        r["entrance_id"]: r for r in observations or () if r["bucket_at"] == as_of
    }  # fmt: skip
    result = []
    for zone, index in history(current, minutes, as_of).items():
        now = index[as_of]
        recent = targets.total(index, as_of, 5, "new_people")
        q = capacity(index, as_of)
        wait, left, grade = contract.pressure(now["waiting_people"], q)
        roads, travel = [], []
        for road in entrances if entrances is not None else EXAMPLE:
            if road["zone_id"] != zone:
                continue
            name, free = road["entrance_id"], road["free_flow_seconds"]
            if observations is not None:
                seen = known.get(name, {})
            else:
                has = any(p["entrance_id"] == name for p in passages)
                seen = targets.road_inputs(passages, name, as_of, sensor=has)
            count, seconds = seen.get("entering_vehicle_count"), seen.get("observed_travel_seconds")
            roads.append(
                dict(
                    entrance_id=name,
                    free_flow_seconds=free,
                    entering_vehicle_count=count,
                    observed_travel_seconds=seconds,
                )
            )
            late, level = contract.delay(seconds, free)
            travel.append(
                dict(entrance_id=name, travel_seconds=seconds, delay_seconds=late, congestion_level=level)
            )
        result.append(
            dict(
                contract_version=contract.VERSION,
                forecast_id=f"{model}-{now['show_id']}-{zone}-{as_of}",
                show_id=now["show_id"],
                zone_id=zone,
                as_of=as_of,
                valid_until=contract.shift(as_of, contract.VALID_S),
                source="SIMULATION",
                model_version=model,
                entrance_observations=roads,
                forecasts=[
                    dict(
                        horizon_min=h,
                        target_at=contract.shift(as_of, 60 * h),
                        new_request_people=None if recent is None else recent * h // 5,
                        waiting_people=now["waiting_people"],
                        capacity_people_per_min=q,
                        wait_seconds=wait,
                        remaining_capacity_people=left,
                        congestion_level=grade,
                        inbound_vehicles=now["inbound_vehicles"],
                        free_bays=now["free_bays"],
                        entrances=[dict(row) for row in travel],
                    )
                    for h in contract.HORIZONS
                ],
            )
        )
    problem = contract.problem_e_to_b(result)
    if problem:
        raise ValueError(f"기준선 출력 오류: {problem}")
    return result


def copy_kit(folder):
    """The part E needs, importable without this repository."""
    target = Path(folder) / "moata_e_kit"
    target.mkdir(parents=True, exist_ok=True)
    here = Path(__file__).resolve().parent
    for name in KIT:
        shutil.copyfile(here / name, target / name)
    (target / "__init__.py").write_text('"""모아타 E 담당용 단독 묶음. SUMO와 서버가 필요 없다."""\n', encoding="utf-8")
    (target / "__main__.py").write_text(
        "import sys\n\nfrom .offline import main\n\nsys.exit(main())\n", encoding="utf-8"
    )


def options(parser):
    parser.add_argument("--input", type=Path, required=True, help="b_to_e.json")
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--history", type=Path, required=True, help="zone_minutes.csv 또는 zone_inputs.csv")
    parser.add_argument("--passages", type=Path, help="entrance_passages.csv")
    parser.add_argument("--observations", type=Path, help="entrance_inputs.csv. 있으면 passages보다 우선")
    parser.add_argument("--entrances", type=Path, help="entrances.csv. 없으면 01 예시 등록값")
    parser.add_argument("--output", type=Path, required=True)


def command(args):
    if args.entrances is None:
        print("알림: 진입로 등록표가 없어 01 예시의 평시 60초를 씁니다.", file=sys.stderr)
    rows = predict(
        json.loads(args.input.read_text(encoding="utf-8")),
        contract.read_csv(args.history),
        contract.read_csv(args.passages) if args.passages else [],
        args.as_of,
        entrances=contract.read_csv(args.entrances) if args.entrances else None,
        observations=contract.read_csv(args.observations) if args.observations else None,
    )
    temporary = args.output.with_name(args.output.name + ".tmp")
    temporary.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(args.output)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="01 기준선 예측")
    options(parser)
    return command(parser.parse_args(argv))
