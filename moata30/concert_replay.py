"""Publish one completed 5 km concert run as the replay shown by concert.html.

    moata30/.venv/bin/python -B -m moata30.concert_replay <5km run folder>

live_replay.export_replay converts the trajectories into a private staging folder. The exit
(gate) of every call, which that format omits, and the scene times are then added from the
original events. The lane format cannot hold where a taxi is parked beside the road, so the
recorded x, y, angle and speed of every parked period go into events.json.gz as well.
data/concert5/manifest.json is replaced last, so any failure leaves the previously
published recording as it was. The 30 km recording in data/live is never touched.
"""

import argparse
import contextlib
import gzip
import hashlib
import io
import json
import math
from pathlib import Path
import shutil
from uuid import uuid4

from . import live_replay as replay
from .build_map import HERE, fingerprint
from .live_safety import read_events

WEB = HERE / "data" / "concert5"
VERSION = 2  # 2 adds parked positions, missing samples and the verdict
ZONES = ("A", "B", "C")
RADIUS_M = 5000
SLOTS = 2
EXIT_SHARE = 0.8  # calls made at exit A
NEAR_M = 60  # about half the height of the stand close-up in concert.mjs
REQUIRED = ("run.json", "events.jsonl", "metrics.json", "fleet.json", "curb_edges.json")
OPTIONAL = ("statistics.xml", "collisions.xml", "vehicles.add.xml", "summary.json")


def need(condition, message):
    if not condition:
        raise ValueError(message)


# Input checks --------------------------------------------------------------


def check_run(run):
    settings = run.get("settings") or {}
    need(run.get("policy") == "live", "실시간 배차(live) 실행 폴더가 아닙니다.")
    need(
        run.get("stage") == "completed" and run.get("simulated") is True,
        f"완료되지 않은 실행입니다. stage={run.get('stage')}",
    )
    need(not run.get("partial"), "계획한 종료 시각 전에 끝난 단축 실행은 공개하지 않습니다.")
    need(
        settings.get("radius_m") == RADIUS_M,
        f"반경 5km 실행만 변환합니다. radius_m={settings.get('radius_m')}",
    )
    need(settings.get("step_s") == 1, "시뮬레이션 간격이 1초인 실행만 변환합니다.")
    experiment = run.get("experiment")
    need(isinstance(experiment, dict), "공연 종료 실험(experiment) 설정이 없는 실행입니다.")
    need(
        experiment.get("teleport_s") in (-1, 300),
        f"강제 이동 설정은 -1 또는 300초여야 합니다. teleport_s={experiment.get('teleport_s')}",
    )
    end, warmup = run.get("end_s"), settings.get("warmup_s")
    need(
        all(isinstance(v, (int, float)) and math.isfinite(v) for v in (end, warmup))
        and 0 <= warmup < end,
        "공연 종료 시각(warmup_s) 또는 실행 종료 시각(end_s)이 올바르지 않습니다.",
    )
    seeds = run.get("seed"), settings.get("seed")
    need(
        None in seeds or seeds[0] == seeds[1],
        f"실행 시드와 설정의 시드가 다릅니다. {seeds[0]} / {seeds[1]}",
    )
    key = (run.get("network") or {}).get("key")
    if key is not None:
        radius = key.get("radius_m") if isinstance(key, dict) else None
        need(radius == RADIUS_M, f"반경 5km 도로망으로 주행한 실행이 아닙니다. radius_m={radius}")
    return settings


def prepared_inputs(run):
    """Hashes of all prepared files as concert.digest recorded them, checked as a whole.

    Runs prepared by live.py alone never had this record. Concert runs always do.
    """
    inputs = run.get("inputs")
    if inputs is None:
        need(run.get("scenario") != "concert5", "공연 실행 기록에 전체 입력 해시가 없습니다.")
        return {}
    files = inputs.get("files") if isinstance(inputs, dict) else None
    need(isinstance(files, dict) and files, "전체 입력 해시 기록의 형식이 다릅니다.")
    need(all(Path(name).name == name for name in files), "입력 파일 이름이 올바르지 않습니다.")
    absent = [name for name in ("fleet.json", "curb_edges.json") if name not in files]
    need(not absent, f"전체 입력 해시에 빠진 파일이 있습니다. {', '.join(absent)}")
    text = json.dumps(files, sort_keys=True)
    need(
        hashlib.sha256(text.encode()).hexdigest() == inputs.get("sha256"),
        "입력 파일 목록과 통합 해시가 다릅니다.",
    )
    return files


def input_files(folder, run):
    """Every file the replay depends on. Prepared inputs must still have their hashes."""
    absent = [name for name in REQUIRED if not (folder / name).is_file()]
    need(not absent, f"실행 폴더에 필요한 파일이 없습니다. {', '.join(absent)}")
    recorded = run.get("files") or {}
    need("fleet.json" in recorded, "실행 기록에 fleet.json 해시가 없습니다.")
    prepared = prepared_inputs(run)
    differ = [name for name in recorded if prepared.get(name, recorded[name]) != recorded[name]]
    need(not differ, f"실행 기록의 두 입력 해시가 서로 다릅니다. {', '.join(differ)}")
    recorded = {**recorded, **prepared}
    for name, digest in recorded.items():
        path = folder / name
        need(path.is_file(), f"실행 입력 파일이 없습니다. {name}")
        need(fingerprint(path) == digest, f"실행 이후 입력이 바뀌었습니다. {name}")
    optional = [name for name in OPTIONAL if (folder / name).is_file()]
    paths = [folder / name for name in dict.fromkeys((*REQUIRED, *recorded, *optional))]
    return [*paths, replay.fcd_path(folder)]


def check_curbs(curbs):
    need(set(curbs) == set(ZONES), "A, B, C 세 승차대가 있는 실행이어야 합니다.")
    for zone, curb in curbs.items():
        need(curb.get("slots") == SLOTS, f"{zone} 승차대가 {SLOTS}칸이 아닙니다.")


def check_events(events, fleet, metrics, end):
    """Compare the original events with the inputs and the closing account.

    Returns {request id: exit} for every published call.
    """
    calls = {r["request_id"]: r for r in fleet["requests"]}
    need(calls and len(calls) == len(fleet["requests"]), "호출 ID가 없거나 중복되었습니다.")
    share = sum(r["gate"] == "A" for r in calls.values()) / len(calls)
    need(
        abs(share - EXIT_SHARE) <= 0.02,
        f"A 출구 호출 비율이 80%가 아닙니다. {share:.1%}",
    )
    gates, zones, boarded, dropped = {}, {}, set(), set()
    before = 0
    for e in events:
        t, name, request, zone = e["t"], e["event"], e.get("request_id"), e.get("zone")
        need(before <= t <= end, f"배차 사건의 시각 순서가 올바르지 않습니다. {t}초 {name}")
        before = t
        if name == "requested":
            row = calls.get(request)
            need(row is not None and request not in gates, f"알 수 없거나 중복된 호출 {request}")
            need(e.get("gate") in ZONES, f"호출 {request}의 출구 기록이 없습니다.")
            need(e["gate"] == row["gate"], f"호출 {request}의 출구가 입력과 다릅니다.")
            need(0 <= t - row["request_s"] <= 1, f"호출 {request}의 시각이 입력과 다릅니다.")
            gates[request] = e["gate"]
        elif name == "assigned":
            need(request in gates and zone in ZONES, f"배정 기록이 올바르지 않습니다. {request}")
            need(zones.setdefault(request, zone) == zone, f"호출 {request}의 승차대가 도중에 바뀌었습니다.")
        elif name == "boarded":
            need(
                request in zones and zones[request] == zone and request not in boarded,
                f"탑승 기록이 배정과 다릅니다. {request}",
            )
            boarded.add(request)
        elif name == "dropped":
            need(
                request in boarded and request not in dropped,
                f"하차 기록이 탑승과 다릅니다. {request}",
            )
            dropped.add(request)
    totals = dict(
        requests=len(calls), released=len(gates), boarded=len(boarded), dropped=len(dropped)
    )
    for key, value in totals.items():
        need(
            metrics.get(key) == value,
            f"결과 요약과 배차 사건이 다릅니다. {key} {metrics.get(key)} / {value}",
        )
    need(boarded, "탑승 기록이 없어 시연 장면을 정할 수 없습니다.")
    return gates


def read_quality(folder, run):
    """The verdict of concert_report for the web page, or None without summary.json."""
    path = folder / "summary.json"
    if not path.is_file():
        return None
    summary = replay._load(path)
    need(
        all(summary.get(key) == run.get(key) for key in ("run_id", "seed", "end_s")),
        "summary.json이 이 실행의 요약이 아닙니다.",
    )
    status = summary.get("status")
    need(status in ("normal", "abnormal"), f"공개할 수 없는 실행 판정입니다. {status}")
    stalls, stands = summary.get("stalls") or {}, summary.get("stands")

    def listed(key):
        return [{k: item.get(k) for k in ("code", "count", "text")} for item in summary.get(key) or ()]

    return dict(
        status=status,
        issues=listed("issues"),
        warnings=listed("warnings"),
        teleports=(summary.get("safety") or {}).get("teleports"),
        missed_curbs=(summary.get("missed_curbs") or {}).get("count"),
        incomplete_stands=None
        if stands is None
        else [zone for zone, row in stands.items() if not row.get("complete")],
        # Still standing at the end of the run, and long standstills that were not.
        taxi_deadlocks=stalls.get("taxi_confirmed"),
        taxi_stalls=stalls.get("taxi_suspected"),
        background_deadlocks=stalls.get("background_confirmed"),
        background_stalls=stalls.get("background_suspected"),
    )


# Parked positions ------------------------------------------------------------


class Parked:
    """Recorded poses of taxis standing beside the road, as [first, last, x, y, angle, speed].

    A run covers consecutive samples with identical values. A missing second always ends
    it, so no position is claimed for a time that was not observed. x and y are the front
    bumper, angle is in SUMO's degrees, clockwise from north, and speed is in m/s.

    ``gaps`` counts every absence of a taxi between two of its own samples, parked or not.
    live_replay counts them within a chunk and misses those that span a chunk boundary.
    """

    def __init__(self):
        self.before = self.t = None
        self.runs = {}
        self.samples = 0
        self.seen = {}  # taxi -> its latest recorded second
        self.gaps = 0
        self.gap_seconds = 0  # taxi-seconds without a position inside those gaps

    def step(self, t):
        self.before, self.t = self.t, t

    def vehicle(self, a):
        if not a.get("lane"):
            return
        away = self.t - self.seen.get(a["id"], self.t)
        self.seen[a["id"]] = self.t
        if away > 1 + 1e-6:  # check_run accepts only recordings with one sample per second
            self.gaps += 1
            self.gap_seconds += round(away) - 1
        if a.get("parked") != "1":
            return
        pose = [float(a[k]) for k in ("x", "y", "angle", "speed")]
        need(all(map(math.isfinite, pose)), f"주차 기록이 올바르지 않습니다. {a['id']} {self.t}초")
        self.samples += 1
        runs = self.runs.setdefault(a["id"], [])
        if runs and runs[-1][1] == self.before and runs[-1][2:] == pose:
            runs[-1][1] = self.t
        else:
            runs.append([self.t, self.t, *pose])


# Scenes ----------------------------------------------------------------------


class Crowd:
    """Finds the recorded second with the most taxis gathered at a working stand.

    A taxi counts from ``approaching`` until ``departed`` while its recorded position is
    within NEAR_M of its own stand. Passing taxis with another purpose do not count.
    """

    def __init__(self, events, curbs):
        self.events, self.curbs = events, curbs
        self.used = 0
        self.t = None
        self.bound, self.boarding, self.present = {}, {}, {}
        self.near = dict.fromkeys(curbs, 0)
        self.best = None

    def step(self, t):
        self.close()
        self.t = t
        self.near = dict.fromkeys(self.curbs, 0)
        while self.used < len(self.events) and self.events[self.used]["t"] <= t:
            self._apply(self.events[self.used])
            self.used += 1

    def _apply(self, e):
        name, taxi, request, zone = e["event"], e.get("taxi_id"), e.get("request_id"), e.get("zone")
        if name == "approaching":
            self.bound[taxi] = zone
        elif name == "passenger_arrived":
            self.present[request] = zone
        elif name == "boarded":
            self.present.pop(request, None)
            self.boarding[taxi] = zone
        elif name in ("departed", "assignment_cancelled", "lost"):
            self.bound.pop(taxi, None)
            self.boarding.pop(taxi, None)

    def vehicle(self, a):
        zone = self.bound.get(a["id"])
        if zone is None or not a.get("lane"):
            return
        curb = self.curbs[zone]
        if math.dist((float(a["x"]), float(a["y"])), (curb["x"], curb["y"])) <= NEAR_M:
            self.near[zone] += 1

    def close(self):
        """Account for the finished second. Ties go to the earlier one."""
        if self.t is None:
            return
        boarding, waiting = list(self.boarding.values()), list(self.present.values())
        for zone, near in self.near.items():
            key = near, boarding.count(zone), waiting.count(zone)
            if near and key[1] and (self.best is None or key > self.best[0]):
                self.best = key, self.t, zone


def busiest_calls(events):
    """Second at which most calls were still waiting to board."""
    open_calls, best = set(), (0, None)
    for i, e in enumerate(events):
        if e["event"] == "requested":
            open_calls.add(e["request_id"])
        elif e["event"] == "boarded":
            open_calls.discard(e["request_id"])
        last = i + 1 == len(events) or events[i + 1]["t"] != e["t"]
        if last and len(open_calls) > best[0]:
            best = len(open_calls), e["t"]
    return dict(t=best[1], calls=best[0])


def find_scenes(events, fcd, curbs, show_end, end, parked):
    """Scene times. ``parked`` is filled during the same pass over the trajectories."""
    crowd = Crowd(events, curbs)

    def step(t):
        crowd.step(t)
        parked.step(t)

    def vehicle(a):
        crowd.vehicle(a)
        parked.vehicle(a)

    replay.read_fcd(fcd, None, None, step, vehicle)
    crowd.close()
    need(crowd.best, "승차대에서 탑승 중인 택시의 주행 위치를 찾지 못했습니다.")
    (near, boarding, waiting), t, zone = crowd.best
    return dict(
        show_end=dict(t=show_end),
        first_boarding=dict(t=next(e["t"] for e in events if e["event"] == "boarded")),
        calls=busiest_calls(events),
        peak=dict(t=t, zone=zone, taxis=near, boarding=boarding, waiting=waiting, near_m=NEAR_M),
        end=dict(t=end),
    )


# Publication -------------------------------------------------------------------


def check_export(manifest, staging, events, run):
    """The converted recording must cover the whole run and hold the same calls.

    Returns the converted events part.
    """
    window = manifest["window"]
    need(
        window["start"] <= 1 and window["end"] == run["end_s"] and window["step"] == 1,
        f"주행 기록이 1초부터 {run['end_s']}초까지 1초 간격이 아닙니다. {window}",
    )
    need(not window["gaps"], "주행 기록에 빠진 시각이 있습니다.")
    need(manifest["counts"]["background"] == 0, "택시만 담긴 주행 기록이어야 합니다.")
    part = json.loads(gzip.decompress((staging / manifest["files"]["events"]).read_bytes()))
    copied = [row[:6] for row in part["events"]]
    keys = ("t", "event", "taxi_id", "request_id", "trip_no", "zone")
    need(
        copied == [[e.get(k) for k in keys] for e in events],
        "변환된 배차 사건이 원본과 다릅니다.",
    )
    return part


def convert(folder, network, staging):
    """Run the shared converter and repeat its log without its closing count of breaks.

    That count misses gaps across chunk boundaries; publish() prints the corrected one.
    After a failure the whole log is shown and the error goes on unchanged.
    """
    log, done = io.StringIO(), False
    try:
        with contextlib.redirect_stdout(log):
            manifest = replay.export_replay(folder, network, staging)
        done = True
        return manifest
    finally:
        for line in log.getvalue().splitlines():
            if not (done and line.startswith("재생 ") and "끊긴 이동" in line):
                print(line, flush=True)


def counts_line(manifest):
    """Final numbers, with the taxis on the map apart from the cars SUMO also simulated."""
    window, counts = manifest["window"], manifest["counts"]
    breaks, cars = counts["breaks"], counts.get("background_total")
    return (
        f"재생 {window['start']:g}~{window['end']:g}초 · 지도에 표시하는 택시 {counts['taxi']}대 · "
        f"SUMO가 함께 모의한 일반차 {'기록 없음' if cars is None else f'{cars}대'} · "
        f"끊긴 이동 {sum(breaks.values())}건(그중 위치 공백 {breaks['gap']}건)"
    )


def publish(folder, output=WEB):
    folder, output = Path(folder).resolve(), Path(output).resolve()
    need((folder / "run.json").is_file(), f"실행 폴더에 run.json이 없습니다. {folder}")
    protected = (HERE / "data" / "live").resolve()
    need(
        output != protected and protected not in output.parents,
        "30km 재생 폴더에는 공개할 수 없습니다.",
    )
    before = fingerprint(folder / "run.json")
    run = replay._load(folder / "run.json")
    settings = check_run(run)
    print("[공연 1/3] 완료 상태, 입력 해시와 원본 사건 확인", flush=True)
    paths = input_files(folder, run)
    network = Path(replay.find_network(folder, HERE / "map"))
    paths.append(network)
    hashes = {path: fingerprint(path) for path in paths}
    need(hashes[folder / "run.json"] == before, "확인하는 동안 run.json이 바뀌었습니다.")
    need(hashes[network] == run["network"]["net_sha256"], "실행한 도로망과 해시가 다릅니다.")

    events = read_events(folder / "events.jsonl")
    fleet = replay._load(folder / "fleet.json")
    metrics = replay._load(folder / "metrics.json")
    curbs = replay._load(folder / "curb_edges.json")
    need(
        metrics.get("end_s") == run["end_s"] and metrics.get("seed") == run.get("seed"),
        "metrics.json이 이 실행의 결과가 아닙니다.",
    )
    check_curbs(curbs)
    gates = check_events(events, fleet, metrics, run["end_s"])
    quality = read_quality(folder, run)

    print("[공연 2/3] 배차·대기·탑승 기록에서 시연 장면과 주차 위치 확인", flush=True)
    parked = Parked()
    scenes = find_scenes(
        events, replay.fcd_path(folder), curbs, settings["warmup_s"], run["end_s"], parked
    )

    print("[공연 3/3] 주행 기록 변환", flush=True)
    output.mkdir(parents=True, exist_ok=True)
    staging = output / f".staging-{uuid4().hex[:8]}"
    staging.mkdir()
    final = pending = None
    try:
        manifest = convert(folder, network, staging)
        part = check_export(manifest, staging, events, run)
        part["parked"] = dict(step=manifest["window"]["step"], runs=parked.runs)
        replay._pack(staging / manifest["files"]["events"], part)
        manifest["counts"]["breaks"]["gap"] = parked.gaps
        manifest["concert"] = dict(
            version=VERSION,
            synthetic=True,
            radius_m=RADIUS_M,
            teleport_s=run["experiment"]["teleport_s"],
            show_end_s=settings["warmup_s"],
            fleet_taxis=len(fleet["taxis"]),
            gates=gates,
            exit_totals={z: list(gates.values()).count(z) for z in ZONES},
            scenes=scenes,
            records=dict(
                off_network_samples=(run.get("fcd") or {}).get("off_network_samples"),
                gap_taxi_seconds=parked.gap_seconds,
                parked_samples=parked.samples,
                parked_runs=sum(map(len, parked.runs.values())),
            ),
            quality=quality,
            inputs={path.name: digest for path, digest in hashes.items()},
        )
        payload = replay._dumps(manifest)
        changed = [p.name for p in paths if not p.is_file() or fingerprint(p) != hashes[p]]
        need(not changed, f"변환하는 동안 원본이 바뀌었습니다. {', '.join(changed)}")

        name = Path(manifest["files"]["roads"]).parts[0]
        need(not (output / name).exists(), f"이미 있는 공개 폴더입니다. {name}")
        pending = output / f".manifest-{name}.tmp"
        pending.write_text(payload, encoding="utf-8")
        final = output / name
        (staging / name).rename(final)
        pending.replace(output / "manifest.json")  # the only step that changes the web page
    except BaseException:
        if final is not None and final.exists():
            shutil.rmtree(final)
        if pending is not None:
            pending.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    peak = scenes["peak"]
    print(
        f"{counts_line(manifest)}\n"
        f"공개 완료 {output / 'manifest.json'}\n"
        f"첫 화면 {peak['t']:g}초 · {peak['zone']} 승차대 반경 {NEAR_M}m에 택시 {peak['taxis']}대 · "
        f"탑승 중 {peak['boarding']}대 · 도착 대기 {peak['waiting']}명",
        flush=True,
    )
    return manifest


def main(argv=None):
    p = argparse.ArgumentParser(
        description="완료된 5km 공연 종료 실행을 concert.html 재생 자료로 공개합니다."
    )
    p.add_argument("run", type=Path, help="moata30.live로 완료한 5km 실행 폴더")
    args = p.parse_args(argv)
    try:
        publish(args.run)
    except (KeyError, TypeError, AttributeError) as error:
        p.exit(1, f"공연 재생 변환 실패: 실행 기록의 형식이 다릅니다. {error!r}\n")
    except (OSError, ValueError) as error:
        p.exit(1, f"공연 재생 변환 실패: {error}\n")


if __name__ == "__main__":
    main()
