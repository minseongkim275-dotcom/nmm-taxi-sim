"""잠실 공연 종료 뒤 반경 5km 택시 배차를 SUMO에서 주행한다.

    moata30/.venv/bin/python -B -m moata30.concert          # 강제 이동 없음(-1)
    moata30/.venv/bin/python -B -m moata30.concert --pair   # 같은 입력으로 300초 비교군까지
    moata30/.venv/bin/python -B -m moata30.concert --export # 완료한 strict를 웹 재생으로 변환까지

호출, 택시, 보행 시간과 승차대는 합성 가정이다. 일반차는 TOPIS 저녁 평균을 축소한 표본과
합성 통행이며 공연 당일 실측이 아니다. 실행마다 새 폴더를 만들고 30km 실행 기록과
data/live에는 쓰지 않는다.

    runs/concert5/<실행>/scenario.json    조건, 출처, 입력 해시
    runs/concert5/<실행>/input/           한 번만 만든 입력 원본
    runs/concert5/<실행>/strict, control  복제한 입력과 주행 결과
    runs/concert5/<실행>/comparison.json  --pair일 때의 비교
"""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

from . import concert_report as report
from . import live
from .demand import load_settings
from .lab_monitor import DEADLOCK_S, STALL_S

ROOT = live.RUNS / "concert5"
RADIUS_M = 5000
TELEPORT_S = dict(strict=-1, control=300)
# live_traffic and live_replay both fix simulation second 0 at 21:30.
ORIGIN_CLOCK = "21:30"
TRAFFIC_SCALE = 0.35
BACKGROUND_VPH = 900
BASIS = (
    "합성 시연 시나리오. 호출·목적지·택시 위치·보행 시간·승차대는 가정이고 일반차는 "
    "2025년 7·8월 주말 저녁 TOPIS 평균에 축소 배율을 적용한 표본과 합성 통행. 공연 당일 실측이 아님."
)
CODE = (
    "concert.py", "concert_forks.py", "concert_map.py", "concert_report.py",
    "lab_monitor.py", "live.py", "live_session.py",
    "live_control.py", "live_motion.py", "live_traffic.py", "dispatch.py", "fleet.py",
    "trip_safety.py", "plans.py", "roads.py", "demand.py",
)  # fmt: skip


def options(argv=None):
    p = argparse.ArgumentParser(description="잠실 공연 종료 5km 배차 주행")
    p.add_argument("--pair", action="store_true", help="같은 입력으로 강제 이동 300초 비교군도 주행")
    p.add_argument("--seed", type=int, default=11)
    p.add_argument("--until", type=int, help="이 시뮬레이션 초에서 조기 종료. 부분 실행으로 표시")
    p.add_argument(
        "--traffic-scale", type=float, default=TRAFFIC_SCALE, help="TOPIS 교통량 배율(0 초과 1 이하)"
    )
    p.add_argument("--background-vph", type=int, default=BACKGROUND_VPH, help="합성 일반차 대/시")
    p.add_argument(
        "--summarize", type=Path, metavar="GROUP", help="SUMO 없이 기존 실행 묶음의 요약만 다시 계산"
    )
    p.add_argument(
        "--export", action="store_true", help="새 주행이 끝나면 strict 기록을 5km 웹 재생으로 공개"
    )
    args = p.parse_args(argv)
    if args.until is not None and args.until < 1:
        p.error("--until은 1초 이상이어야 합니다.")
    if args.export and args.until is not None:
        p.error("--until로 단축한 주행은 --export로 공개할 수 없습니다.")
    if args.export and args.summarize:
        p.error("--export는 새 주행에만 쓸 수 있습니다. --summarize와 함께 쓸 수 없습니다.")
    if not 0 < args.traffic_scale <= 1 or args.background_vph < 0:
        p.error("교통량 배율은 0 초과 1 이하, 합성 일반차는 0 이상이어야 합니다.")
    return args


def concert_settings(seed=11, traffic_scale=TRAFFIC_SCALE, background_vph=BACKGROUND_VPH):
    """The 30 km settings file supplies the centre, curbs and walks. The rest is replaced."""
    settings = load_settings()
    for name in ("pilot_seeds", "holdout_seeds"):
        settings.pop(name, None)
    settings.update(
        radius_m=RADIUS_M,
        seed=seed,
        patterns=["concentrated"],
        supplies={"normal": 80},
        taxi_range_m=[1000, 3000],
        background_vph={"normal": background_vph},
        background_local_radius_m=2500,
        # One scale for every station, so no sudden drop appears inside the small area.
        live_traffic=dict(
            core_radius_m=RADIUS_M, core_scale=traffic_scale, outer_scale=traffic_scale
        ),
        warmup_s=300,
        demand_s=600,
        drain_s=2700,
        end_s=3600,
        # Four windows of 150 s, busiest directly after the end of the show.
        gate_counts={
            "concentrated": {"A": [20, 16, 12, 8], "B": [2, 2, 2, 1], "C": [2, 2, 2, 1]}
        },
        distance_bands={
            "near": [1200, 2500, 25],
            "mid": [2500, 4000, 28],
            "far": [4000, RADIUS_M, 17],
        },
    )
    return settings


def clock(second):
    hour, minute = map(int, ORIGIN_CLOCK.split(":"))
    total = hour * 60 + minute + second // 60
    return f"{total // 60 % 24:02d}:{total % 60:02d}"


# Inputs -------------------------------------------------------------------


def digest(folder):
    """Every prepared file except run.json, which differs between the conditions."""
    from .build_map import fingerprint

    files = {
        p.name: fingerprint(p)
        for p in sorted(folder.iterdir())
        if p.is_file() and p.name != "run.json"
    }
    text = json.dumps(files, sort_keys=True)
    return dict(sha256=hashlib.sha256(text.encode()).hexdigest(), files=files)


def label_boundary(folder):
    """demand.generate names every boundary after 30 km. The contents already hold 5 km."""
    old, new = folder / "radius30km.geojson", folder / "radius5km.geojson"
    radius = live.read(old)["properties"]["radius_m"]
    if radius != RADIUS_M or new.exists():
        raise ValueError(f"5km 경계 파일이 아닙니다. 반경 {radius}m")
    old.rename(new)


def check_inputs(folder, settings):
    """The prepared roads, not only the drawn points, must satisfy the scenario."""
    fleet = live.read(folder / "fleet.json")
    curbs = live.read(folder / "curb_edges.json")
    requests, taxis = fleet["requests"], fleet["taxis"]
    gates = Counter(r["gate"] for r in requests)
    begin = settings["warmup_s"]
    problems = []
    if not 60 <= len(requests) <= 90 or gates["A"] / max(1, len(requests)) != 0.8:
        problems.append(f"호출 {len(requests)}건, 출구별 {dict(gates)}")
    if any(not begin <= r["request_s"] < begin + settings["demand_s"] for r in requests):
        problems.append("집중 수요 시간 밖의 호출")
    if any(r["destination"]["distance_m"] > RADIUS_M for r in requests):
        problems.append("반경 5km 밖의 하차지")
    if any(x["radius_m"] > RADIUS_M for x in taxis):
        problems.append("반경 5km 밖의 택시 출발지")
    if set(curbs) != {"A", "B", "C"} or any(c["slots"] != 2 for c in curbs.values()):
        problems.append("승차대는 A·B·C 각 2칸이어야 함")
    if problems:
        raise ValueError("5km 시나리오 입력 오류: " + "; ".join(problems))
    return dict(requests=len(requests), gates=dict(sorted(gates.items())), taxis=len(taxis))


def prepare(group, args):
    from . import live_replay, live_traffic
    from .build_map import fingerprint
    from .concert_forks import district

    if live_traffic.CLOCK_START != 1800 or live_replay.ORIGIN_CLOCK != ORIGIN_CLOCK:
        raise ValueError("교통량 또는 재생 모듈의 시작 시각이 21:30이 아닙니다.")
    settings = concert_settings(args.seed, args.traffic_scale, args.background_vph)
    live.write(group / "settings.json", settings)
    folder = group / "input"
    live.prepare(
        folder,
        argparse.Namespace(
            settings=group / "settings.json",
            seed=args.seed,
            pattern="concentrated",
            supply="normal",
            level="normal",
            fcd_begin=0,
            fcd_end=settings["end_s"],
            until=args.until,
        ),
        network=district(settings),
    )
    label_boundary(folder)
    counts = check_inputs(folder, settings)
    inputs = digest(folder)
    meta = live.read(folder / "run.json")
    network, traffic = meta["network"], meta["traffic"]
    scenario = dict(
        format=report.FORMAT,
        scenario="concert5",
        group=group.name,
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        synthetic=True,
        basis=BASIS,
        seed=args.seed,
        arguments=dict(
            pair=args.pair,
            until=args.until,
            traffic_scale=args.traffic_scale,
            background_vph=args.background_vph,
        ),
        clock=dict(
            origin=ORIGIN_CLOCK,
            show_end=clock(settings["warmup_s"]),
            end=clock(settings["end_s"]),
            note="가정한 시각. 일반차는 1800초 전까지 TOPIS 21시대, 이후 22시대 평균을 축소해 사용.",
        ),
        conditions={
            name: TELEPORT_S[name] for name in (("strict", "control") if args.pair else ("strict",))
        },
        counts=dict(counts, background=meta["background_count"]),
        settings=settings,
        curbs=live.read(folder / "curb_edges.json"),
        inputs=inputs,
        sources=dict(
            roads=dict(
                provider=network["provider"],
                license=network["license"],
                osm_sha256=network["osm_sha256"],
                net_sha256=network["net_sha256"],
            ),
            traffic=dict(source=traffic["source"], sha256=traffic["source_sha256"]),
        ),
        code={name: fingerprint(live.HERE / name) for name in CODE},
    )
    live.write(group / "scenario.json", scenario)
    return inputs


def clone(group, condition, inputs):
    """Copy the prepared inputs byte for byte. Only run.json names the condition."""
    folder = group / condition
    shutil.copytree(group / "input", folder)
    if digest(folder) != inputs:
        raise ValueError(f"{condition} 입력 사본이 원본과 다릅니다.")
    meta = live.read(folder / "run.json")
    meta.update(
        run_id=f"concert5_{group.name}_{condition}",
        scenario="concert5",
        condition=condition,
        synthetic=True,
        basis=BASIS,
        origin_clock=ORIGIN_CLOCK,
        experiment=dict(teleport_s=TELEPORT_S[condition], stall_s=STALL_S, deadlock_s=DEADLOCK_S),
        inputs=inputs,
    )
    live.write(folder / "run.json", meta)
    return folder


# Runs ---------------------------------------------------------------------


def drive(folder):
    """Simulate and account in separate processes. A failure stays visible in the summary."""
    for stage in ("simulate", "finish"):
        code = live.child(stage, folder, [])
        if code:
            live.say("중단", f"{folder.name} {stage} 단계 실패(종료 코드 {code})")
            return


def summarize(group):
    """Write the derived files of every run in the group. Returns whether all completed."""
    found = [n for n in TELEPORT_S if (group / n / "run.json").is_file()]
    if not found:
        raise ValueError(f"5km 공연 실행 묶음이 아닙니다. {group}")
    completed = True
    for name in found:
        summary = report.write_run(group / name)
        completed &= summary["status"] != "failed"
        for line in report.lines(summary):
            live.say("요약", line)
    if len(found) == 2:
        result = report.write_pair(group)
        apart = result["first_event_difference_s"]
        live.say(
            "비교",
            f"입력 일치 {'예' if result['inputs_match'] else '아니오'} · 비교 가능 "
            f"{'예' if result['comparable'] else '아니오'} · 첫 사건 차이 "
            f"{'없음' if apart is None else f'{apart}초'}",
        )
    return completed


def export(group):
    """Publish the strict run of this group for concert.html. Returns whether it was."""
    folder = group / "strict"
    status = live.read(folder / "summary.json")["status"]
    if status not in ("normal", "abnormal"):
        live.say("변환", f"strict 판정이 {status}라서 공개하지 않습니다. 기존 재생 기록은 그대로입니다.")
        return False
    from . import concert_replay

    try:
        concert_replay.publish(folder)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        live.say("변환", f"재생 변환 실패. 기존 재생 기록은 그대로입니다. {error!r}")
        live.say(
            "다시 변환",
            f'moata30/.venv/bin/python -B -m moata30.concert_replay "{folder}"',
        )
        return False
    live.say("재생", "moata30/공연5km.command를 열면 바로 볼 수 있습니다.")
    return True


def main(argv=None):
    args = options(argv)
    if args.summarize:
        group = args.summarize.resolve()
        for name in TELEPORT_S:
            path = group / name / "run.json"
            if path.is_file():
                meta = live.read(path)
                if meta.get("simulated") and meta["stage"] != "completed":
                    live.child("finish", group / name, [])
        return 0 if summarize(group) else 1
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    group = ROOT / f"{stamp}_{args.seed}_{uuid4().hex[:8]}"
    group.mkdir(parents=True, exist_ok=False)
    live.say("실행 폴더", group)
    inputs = prepare(group, args)
    conditions = ("strict", "control") if args.pair else ("strict",)
    # Both copies exist before the first run, so neither can see the other's results.
    for folder in [clone(group, name, inputs) for name in conditions]:
        live.say("조건", f"{folder.name} · --time-to-teleport {TELEPORT_S[folder.name]}")
        drive(folder)
    completed = summarize(group)
    live.say("결과", group)
    if args.export:
        completed &= export(group)
    return 0 if completed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"5km 공연 배차 실행 실패: {error}")
