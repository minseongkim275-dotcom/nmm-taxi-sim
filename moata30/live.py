"""잠실 반경 30km 실시간 배차를 SUMO에서 한 번 실행하고 웹 재생 파일을 만든다.

준비, 주행, 집계, 변환을 별도 프로세스로 차례로 실행해 도로망을 두 번 상주시키지 않는다.

Interfaces used from the other slices (paths are pathlib.Path):
  live_network.ensure_live_map(settings) -> (net_path, manifest with net_sha256)
  live_traffic.prepare_traffic(graph, settings, seed, level, folder, net_path)
      -> (rows with id/depart/route, summary); writes folder/traffic.add.xml whose output
      files are relative to the folder. ``graph`` is a roads.RoadGraph without geometry.
  live_traffic.traffic_summary(folder) -> dict, called after SUMO has closed. The run may
      end before settings["end_s"]; run.json end_s holds the actual end in seconds.
  live_replay.export_replay(folder, net_path, output_dir)
fcd.xml.gz has SUMO's FCD layout. Taxis also carry ``state`` and ``trip``, parked cars
``parked="1"``. Vehicle sizes are in vehicles.add.xml. Besides the required events,
events.jsonl contains passenger_arrived, approaching, assignment_cancelled, lost,
collision, teleport, emergency_stop and command_rejected.
"""

import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4
from xml.sax.saxutils import quoteattr

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"
WEB = HERE / "data" / "live"
FCD_WINDOW = (2100, 2400)
NEAR_S = 240  # free-flow distance from a curb within which road delay is observed
MAX_OBSERVED = 400
EXIT_M = 400

VEHICLE = dict(
    vClass="passenger",
    length="4.6",
    width="1.8",
    minGap="2.5",
    tau="1.3",
    accel="2.2",
    decel="4.5",
    speedFactor="normc(1,0.05,0.85,1.1)",
    jmTimegapMinor="2.0",
    jmAdvance="0",
    jmExtraGap="2.5",
)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def say(stage, text):
    print(f"[{stage}] {text}", flush=True)


def options(argv=None):
    p = argparse.ArgumentParser(description="잠실 30km 실시간 배차 SUMO 실행")
    p.add_argument("--until", type=int, help="이 시뮬레이션 초에서 조기 종료. 호출 시나리오는 동일")
    p.add_argument("--fcd-begin", type=int, default=FCD_WINDOW[0])
    p.add_argument("--fcd-end", type=int, default=FCD_WINDOW[1])
    p.add_argument("--prepare-only", action="store_true", help="입력만 만들고 SUMO는 실행하지 않음")
    p.add_argument("--resume", type=Path, metavar="RUN", help="이 실행 폴더의 남은 단계만 진행")
    p.add_argument("--no-export", action="store_true", help="웹 재생 파일을 만들지 않음")
    p.add_argument("--seed", type=int)
    p.add_argument("--pattern", choices=["concentrated", "uniform"], default="concentrated")
    p.add_argument("--supply", choices=["normal", "short"], default="normal")
    p.add_argument("--level", choices=["low", "normal", "high"], default="normal")
    p.add_argument("--settings", type=Path, default=HERE / "settings.json")
    p.add_argument("--stage", choices=["prepare", "simulate", "finish", "export"], help=argparse.SUPPRESS)
    p.add_argument("--run", type=Path, help=argparse.SUPPRESS)
    args = p.parse_args(argv)
    if not 0 <= args.fcd_begin < args.fcd_end:
        p.error("FCD 기록 구간의 시작은 0 이상이고 끝보다 빨라야 합니다.")
    if args.until is not None and args.until <= args.fcd_begin:
        p.error("--until은 FCD 기록 시작보다 늦어야 합니다.")
    if args.resume and args.prepare_only:
        p.error("--resume과 --prepare-only는 함께 쓸 수 없습니다.")
    return args


def remaining(run):
    """Stages still needed for this folder. A finished simulation is never overwritten."""
    if run.get("policy") != "live":
        raise ValueError("실시간 배차 실행 폴더가 아닙니다.")
    if run["stage"] == "completed":
        return ["export"]
    if run.get("simulated"):
        return ["finish", "export"]
    return ["simulate", "finish", "export"]


# Preparation ---------------------------------------------------------------


def write_routes(path, rows, taxi_ids):
    seen = set(taxi_ids)
    with path.open("w", encoding="utf-8") as out:
        out.write("<routes>\n")
        for row in sorted(rows, key=lambda r: r["depart"]):
            name, depart, route = row["id"], row["depart"], row["route"]
            if name in seen or not route or isinstance(route, str):
                raise ValueError(f"일반차 ID 중복 또는 경로 누락 {name}")
            if not math.isfinite(depart) or depart < 0:
                raise ValueError(f"일반차 출발 시각 오류 {name}")
            pos = row.get("pos", 0)
            if not math.isfinite(pos) or pos < 0:
                raise ValueError(f"일반차 출발 위치 오류 {name}")
            seen.add(name)
            place = f'departPos="{pos}" ' if pos else ""
            out.write(
                f'<vehicle id={quoteattr(name)} type="background" depart="{depart}" {place}'
                f'departLane="best" departSpeed="max"><route edges={quoteattr(" ".join(route))}/>'
                "</vehicle>\n"
            )
        out.write("</routes>\n")
    return len(seen) - len(set(taxi_ids))


def write_vehicle_types(path):
    lines = ["<additional>"]
    for name in ("taxi", "background"):
        values = " ".join(f"{k}={quoteattr(v)}" for k, v in VEHICLE.items())
        lines.append(f'<vType id="{name}" {values}/>')
    path.write_text("\n".join([*lines, "</additional>\n"]), encoding="utf-8")


def drop_stop(graph, settings, road, band):
    """Stop far enough back to change lanes afterwards, but inside the same distance band."""
    from .demand import distance_band
    from .roads import point_at

    for back in (60, 40, 20):
        pos = road.length - back
        if pos >= 10 and distance_band(settings, graph.radius(point_at(road, pos))) == band:
            break
    else:
        pos = max(road.length / 2, road.length - 5)
    return dict(
        edge=road.key,
        lane=int(road.lane.rsplit("_", 1)[1]),
        pos=round(pos, 2),
        distance_m=round(graph.radius(point_at(road, pos)), 1),
    )


def common_exit(plan, zone, destinations):
    """Roads every service trip from this curb shares, up to EXIT_M."""
    shared = None
    for i in destinations:
        path = plan.from_curb(zone, i)
        if path is None:
            raise ValueError(f"{zone} 승차장에서 도달할 수 없는 하차지")
        path = path[1:]
        if shared is None:
            shared = path
        else:
            n = next((k for k, (a, b) in enumerate(zip(shared, path)) if a != b), None)
            shared = shared[: min(len(shared), len(path)) if n is None else n]
    kept, metres = [], 0
    for i in shared or []:
        if metres >= EXIT_M:
            break
        kept.append(plan.keys[i])
        metres += float(plan.length[i])
    return kept


def observed_edges(plan, starts, exits):
    """Approach roads that taxis can actually use near a curb, then exits and curbs."""
    near = {}
    for zone in plan.curbs:
        cost = plan.cost[zone]
        for i in set(starts):
            for j in plan.to_curb(i, zone) or []:
                if cost[j] <= NEAR_S:
                    near[j] = min(near.get(j, math.inf), float(cost[j]))
    chosen = [plan.keys[j] for j in sorted(near, key=lambda j: (near[j], j))[:MAX_OBSERVED]]
    always = [c["edge"] for c in plan.curbs.values()] + [e for row in exits.values() for e in row]
    return list(dict.fromkeys(always + chosen))


def prepare(folder, args, *, network=None):
    from .build_map import fingerprint
    from .demand import generate, load_settings
    from .dispatch import RoutePlan
    from .live_network import ensure_live_map
    from .live_traffic import prepare_traffic
    from .plans import Router, map_rows
    from .roads import RoadGraph
    from .scenario import _xml, _zones

    settings = load_settings(args.settings)
    if settings["end_s"] != sum(settings[k] for k in ("warmup_s", "demand_s", "drain_s")):
        raise ValueError("end_s는 준비, 호출, 잔여 운행 시간의 합이어야 합니다.")
    if args.fcd_begin >= settings["end_s"]:
        raise ValueError("FCD 기록 구간이 시뮬레이션 종료 뒤에 있습니다.")
    seed = settings["seed"] if args.seed is None else args.seed
    folder.mkdir(parents=True, exist_ok=False)
    meta = dict(
        run_id=folder.name,
        policy="live",
        mode="live",
        stage="preparing",
        seed=seed,
        pattern=args.pattern,
        supply=args.supply,
        level=args.level,
        settings=settings,
        fcd_window=[args.fcd_begin, args.fcd_end],
        until=args.until,
        created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    write(folder / "run.json", meta)
    requests, taxis = generate(settings, seed, args.pattern, args.supply, folder)
    say("준비 1/4", "실시간 배차용 도로망 확인")
    net, manifest = network if network is not None else ensure_live_map(settings)
    net = Path(net).resolve()
    say("준비 2/4", "방향성 도로 연결망 읽기")
    graph = RoadGraph(net, settings)
    curbs = graph.curbs(settings)
    router = Router(graph, curbs)
    origins, destinations = map_rows(router, settings, requests, taxis)
    say("준비 3/4", "승차장 경로와 관측 구간 계산")
    plan = RoutePlan.from_router(router, settings)
    del router
    plan.save(folder)
    exits = {z: common_exit(plan, z, set(destinations.values())) for z in curbs}
    # The preassigned taxi of the fixed plans is deliberately left out here.
    fleet = dict(
        taxis=[
            dict(
                taxi_id=x["taxi_id"],
                edge=graph.roads[origins[x["taxi_id"]]].key,
                radius_m=round(graph.radius(graph.roads[origins[x["taxi_id"]]].shape[0]), 1),
            )
            for x in taxis
        ],
        requests=[
            dict(
                request_id=r["request_id"],
                request_s=r["request_s"],
                gate=r["gate"],
                band=r["band"],
                walks={z: r[f"walk_{z}_s"] for z in curbs},
                destination=drop_stop(
                    graph, settings, graph.roads[destinations[r["request_id"]]], r["band"]
                ),
            )
            for r in requests
        ],
        exits=exits,
        observed=observed_edges(plan, [*origins.values(), *destinations.values()], exits),
    )
    write(folder / "fleet.json", fleet)
    write(folder / "curb_edges.json", curbs)
    _xml(folder / "zones.add.xml", _zones(settings, curbs))
    write_vehicle_types(folder / "vehicles.add.xml")
    del plan
    say("준비 4/4", "일반차 교통량과 검지기 작성")
    rows, traffic = prepare_traffic(graph, settings, seed, args.level, folder, net)
    if not (folder / "traffic.add.xml").is_file():
        raise ValueError("traffic.add.xml이 생성되지 않았습니다.")
    count = write_routes(folder / "routes.rou.xml", rows, [x["taxi_id"] for x in taxis])
    names = ("fleet.json", "routes.npz", "edges.txt", "routes.rou.xml", "traffic.add.xml")
    meta.update(
        stage="prepared",
        network=manifest,
        network_path=str(net),
        graph=graph.summary,
        traffic=traffic,
        background_count=count,
        files={name: fingerprint(folder / name) for name in names},
    )
    write(folder / "run.json", meta)
    say("준비 완료", f"택시 {len(taxis)}대 · 호출 {len(requests)}건 · 일반차 {count}대")


# Simulation ----------------------------------------------------------------


def drive(controller, session, end_s, log, monitor=None):
    """Step to end_s. Returns the simulated time actually reached."""
    from .fleet import AVAILABLE

    started = time.monotonic()
    t = 0
    while t < end_s:
        obs = session.step()
        if obs.time <= t:
            raise RuntimeError(f"SUMO 시각이 {t}초에서 진행하지 않습니다.")
        t = obs.time
        controller.step(obs)
        if monitor is not None:
            monitor.observe(obs, controller)
        session.record(t, controller.fleet)
        if t % 60 == 0 or t >= end_s:
            fleet = controller.fleet
            busy = sum(x.state not in (*AVAILABLE, "lost") for x in fleet.taxis.values())
            dropped = sum(r.status == "dropped" for r in fleet.requests.values())
            log(
                f"{t}/{end_s}초 · 공개 호출 {fleet.released} · 대기 {len(fleet.waiting())} · "
                f"탑승 누적 {len(fleet.boardings)} · 하차 {dropped} · 운행 배정 {busy}대 · "
                f"경과 {time.monotonic() - started:.0f}초"
            )
    return t


def simulate(folder):
    from .build_map import fingerprint
    from .dispatch import RoutePlan
    from .live_control import Controller
    from .live_session import FcdWriter, open_session

    meta = read(folder / "run.json")
    if meta.get("simulated") or meta["stage"] not in ("prepared", "running", "failed"):
        raise ValueError("이미 주행을 마쳤거나 준비되지 않은 폴더입니다.")
    if "network" not in meta:
        raise ValueError("입력 준비가 끝나지 않은 폴더입니다. 새로 실행하세요.")
    net = Path(meta["network_path"])
    if fingerprint(net) != meta["network"]["net_sha256"]:
        raise ValueError("준비 이후 도로망이 바뀌었습니다. 새로 준비하세요.")
    for name, digest in meta["files"].items():
        if fingerprint(folder / name) != digest:
            raise ValueError(f"준비 이후 입력이 바뀌었습니다. {name}")
    settings = meta["settings"]
    end_s = min(settings["end_s"], meta["until"] or settings["end_s"])
    begin, stop = meta["fcd_window"]
    fleet = read(folder / "fleet.json")
    curbs = read(folder / "curb_edges.json")
    plan = RoutePlan.load(folder, curbs)
    meta.pop("error", None)
    meta.update(stage="running", started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    write(folder / "run.json", meta)
    fcd = FcdWriter(folder / "fcd.xml.gz", begin, min(stop, end_s))
    experiment = meta.get("experiment")
    monitor = None
    if experiment is not None:
        from .lab_monitor import Monitor
        monitor = Monitor(experiment, settings)
    say("주행", f"SUMO 시작 · 종료 {end_s}초 · 궤적 기록 {begin}~{fcd.end}초")
    try:
        with (folder / "events.jsonl").open("w", encoding="utf-8") as events, (
            folder / "progress.log"
        ).open("w", encoding="utf-8") as progress:

            def emit(event):
                events.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")

            def log(text):
                say("주행", text)
                progress.write(text + "\n")
                progress.flush()
                events.flush()

            with open_session(
                folder,
                net,
                meta["seed"],
                settings["step_s"],
                end_s,
                [x["taxi_id"] for x in fleet["taxis"]],
                fleet["observed"],
                list(curbs),
                fcd,
                experiment,
            ) as session:
                controller = Controller(
                    settings, plan, fleet["taxis"], fleet["requests"], fleet["exits"], session, emit
                )
                reached = drive(controller, session, end_s, log, monitor)
        fcd.close()
        if monitor is not None:
            write(folder / "observations.json", monitor.result())
        metrics = controller.metrics()
        if not fcd.steps:
            raise RuntimeError("궤적 기록 구간에 저장된 시점이 없습니다.")
    except BaseException as error:
        fcd.close()
        meta.update(stage="failed", error=str(error) or type(error).__name__)
        write(folder / "run.json", meta)
        raise
    write(
        folder / "metrics.json",
        dict(
            policy="live",
            seed=meta["seed"],
            end_s=reached,
            planned_end_s=settings["end_s"],
            partial=reached < settings["end_s"],
            **metrics,
            traffic=None,
        ),
    )
    meta.update(
        simulated=True,
        end_s=reached,
        planned_end_s=settings["end_s"],
        partial=reached < settings["end_s"],
        fcd=fcd.summary(),
        ended_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    write(folder / "run.json", meta)


def warnings(path):
    with path.open(encoding="utf-8", errors="replace") as source:
        found = [line.strip() for line in source if line.startswith(("Warning", "Error"))]
    return dict(count=len(found), examples=found[:20], file=path.name)


def finish(folder):
    from . import live_safety as safety
    from .live_traffic import traffic_summary

    meta = read(folder / "run.json")
    if not meta.get("simulated"):
        raise ValueError("주행이 끝나지 않은 폴더입니다.")
    say("집계", "검지기 교통량과 SUMO 경고 정리")
    metrics = read(folder / "metrics.json")
    metrics.update(
        traffic=traffic_summary(folder),
        sumo=safety.read_statistics(folder / "statistics.xml"),
        warnings=warnings(folder / "sumo.log"),
    )
    account = safety.analyse(folder, meta, metrics)
    metrics = safety.overlay(metrics, account)
    write(folder / "metrics.json", metrics)
    write(folder / "run.json", dict(meta, stage="completed"))
    wait = metrics["pickup_wait_s"]
    say(
        "집계",
        f"탑승 {metrics['boarded']}/{metrics['released']}건 · 하차 {metrics['dropped']}건 · "
        f"대기 중앙값 {wait['median']}초 · p95 {wait['p95']}초 · "
        f"재사용 운행 {metrics['reused_trips']}건",
    )
    for line in safety.lines(account):
        say("안전", line)
    if not metrics["reused_trips"]:
        say("집계", "하차 후 다시 승객을 태운 택시가 없습니다.")
    if metrics["partial"]:
        say("집계", f"전체 {metrics['planned_end_s']}초 중 {metrics['end_s']}초까지의 단축 기록입니다.")


def export(folder):
    from .live_replay import export_replay

    say("변환", "웹 재생 파일 작성")
    export_replay(folder, Path(read(folder / "run.json")["network_path"]), WEB)


# Entry point ---------------------------------------------------------------


def run_key(seed, pattern):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"{stamp}_{seed}_{pattern}_{uuid4().hex[:8]}_live"


def child(stage, folder, argv):
    """Each stage is a fresh process, so its road network leaves memory with it."""
    command = [sys.executable, "-B", "-m", "moata30.live", *argv, "--stage", stage]
    return subprocess.run([*command, "--run", str(folder)], cwd=HERE.parent).returncode


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = options(argv)
    if args.stage:
        folder = args.run.resolve()
        if args.stage == "prepare":
            prepare(folder, args)
        else:
            dict(simulate=simulate, finish=finish, export=export)[args.stage](folder)
        return 0
    if args.resume:
        folder = args.resume.resolve()
        meta = read(folder / "run.json")
        stages = remaining(meta)
        if args.until is not None:
            if stages[0] != "simulate":
                raise ValueError("이미 주행을 마친 기록의 종료 시각은 바꿀 수 없습니다.")
            write(folder / "run.json", dict(meta, until=args.until))
        argv = []
    else:
        seed = read(args.settings)["seed"] if args.seed is None else args.seed
        folder = RUNS / run_key(seed, args.pattern)
        argv += ["--settings", str(args.settings.resolve())]
        stages = ["prepare"] if args.prepare_only else ["prepare", "simulate", "finish", "export"]
    if args.no_export:
        stages = [x for x in stages if x != "export"]
    say("실행 폴더", folder)
    for stage in stages:
        code = child(stage, folder, argv)
        if code:
            say("중단", f"{stage} 단계 실패(종료 코드 {code}). 웹 재생 파일은 이전 상태 그대로입니다.")
            if stage != "prepare":
                say("재개", f'make moata30-live-resume RUN="{folder}"')
            return 1
    if args.prepare_only:
        say("다음", f'make moata30-live-resume RUN="{folder}"')
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(f"실시간 배차 실행 실패: {error}")
