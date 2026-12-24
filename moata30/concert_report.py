"""Judge and summarise concert runs from their events and SUMO's own output files.

Nothing here changes a simulation result. A value that no file supplies is None, never
zero, and a run with such a value is not offered for training. Written per run folder:
  requests.json  one row per released call with the time of every step
  minutes.json   60 second rows with taxis, curbs, sampled traffic and incidents
  summary.json   status, issues, training eligibility and totals
"""

import gzip
import json
from statistics import median
from xml.etree import ElementTree as ET
from xml.parsers import expat
import zlib

from . import live
from .fleet import p95
from .lab_monitor import DEADLOCK_S, STALL_S, STILL_MPS, level

FORMAT = 1
STAMPS = dict(
    assigned="assigned_s",
    approaching="approach_s",
    passenger_arrived="passenger_curb_s",
    at_curb="taxi_curb_s",
    boarded="boarded_s",
    departed="departed_s",
    dropped="dropped_s",
)
CURB_EVENTS = ("assigned", "approaching", "at_curb", "boarded", "departed", "dropped")
INCIDENTS = ("collision", "teleport", "emergency_stop", "lost")
COUNTED = ("requested", *CURB_EVENTS, "assignment_cancelled", "command_rejected", *INCIDENTS)
# Any of these keeps a run out of the training set.
ISSUES = dict(
    collisions="SUMO 충돌",
    teleports="SUMO 강제 이동",
    emergency_stops="비상 정지",
    lost="도로망에서 사라진 택시",
    missing_stands="접근·도착·탑승·하차 중 빠진 단계가 있는 승차대",
    stop_mismatch="SUMO 정차 횟수와 택시 도착 기록이 다른 승차대",
    missed_curb="승차대를 지나쳐 취소된 배정",
    not_released="공개되지 않은 호출",
    not_boarded="탑승하지 못한 호출",
    not_dropped="탑승 후 하차하지 못한 호출",
    # The keys keep their old names. Standing still does not prove a circular wait.
    deadlocks="택시 종료 시 장기 정지(교착 의심, 순환 대기 증명 아님)",
    stalls_open="종료 시점까지 이어졌으나 장기 정지 기준에는 못 미친 택시 정지",
    background_deadlocks="일반차 종료 시 장기 정지(교착 의심, 순환 대기 증명 아님)",
    missing_frames="빠진 택시 궤적 시점",
    changed_inputs="준비 이후 바뀐 입력 파일",
    incomplete_files="없거나 끝까지 읽지 못한 기록 파일",
    safety_notes="안전 자료 유효성 경고",
)
STALL_NOTE = (
    "confirmed는 호환용 이름이며 종료 시 장기 정지(교착 의심)를 뜻함. "
    "정지 시간만으로 판정하므로 순환 대기를 증명한 것이 아님."
)
WARNINGS = dict(
    stalls_ended="종료 전에 풀린 택시 장기 정지",
    background_stalls="일반차 장기 정지 의심",
    emergency_braking="급제동",
    cancelled="배정 취소",
    rejected="SUMO가 거절한 차량 명령",
    waiting_insertion="종료 시점에 도로로 들어오지 못한 차량",
    missing_samples="위치를 관측하지 못한 택시 표본(대·초)",
)


# Files --------------------------------------------------------------------


def read_events(path, notes):
    """All complete lines. A crashed run may end inside a line."""
    rows = []
    if not path.is_file():
        notes.append(f"{path.name} 파일이 없습니다.")
        return rows
    with path.open(encoding="utf-8", errors="replace") as source:
        for number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                notes.append(f"{path.name} {number}번째 줄에서 기록이 끊겼습니다.")
                break
    return rows


def read_optional(path, notes):
    """A JSON object, or None with a note when it is absent or damaged."""
    if not path.is_file():
        notes.append(f"{path.name} 파일이 없습니다.")
        return None
    try:
        return live.read(path)
    except ValueError as error:
        notes.append(f"{path.name}을 끝까지 읽지 못했습니다. {type(error).__name__}")
        return None


def parking_stops(path, zones, notes):
    """Stops SUMO really started per parking area, independent of the controller."""
    counts = dict.fromkeys(zones, 0)
    try:
        for _, node in ET.iterparse(path):
            if node.tag == "stopinfo":
                zone = node.get("parkingArea")
                if zone in counts and float(node.get("started", "-1")) >= 0:
                    counts[zone] += 1
                node.clear()
    except (OSError, ET.ParseError, ValueError) as error:
        notes.append(f"{path.name}을 끝까지 읽지 못했습니다. {type(error).__name__}")
        return None
    return counts


def traffic_samples(path, notes, stall_s=STALL_S, deadlock_s=DEADLOCK_S):
    """Background cars in SUMO's periodic samples: one row per sample, and standing cars.

    These cars have no planned stops. Standing at one spot in consecutive samples can hide
    a short move in between, so durations carry the resolution of the sampling period.
    """
    rows, still, stalls, seen = [], {}, [], set()
    now = None

    def close(name, still_open):
        lane, pos, start, last = still.pop(name)
        if last - start >= stall_s:
            stalls.append(
                dict(
                    vehicle_id=name,
                    lane=lane,
                    pos=pos,
                    start_s=start,
                    last_s=last,
                    duration_s=last - start,
                    open=still_open,
                    level=level(last - start, still_open, deadlock_s),
                )
            )

    def leave():
        for name in [k for k in still if k not in seen]:
            close(name, False)
        seen.clear()

    def handle(tag, a):
        nonlocal now
        if tag == "timestep":
            if now is not None:
                leave()
            now = float(a["time"])
            rows.append(dict(t=now, vehicles=0, halted=0, speed=0.0))
        elif tag == "vehicle" and a.get("lane") and not a["id"].startswith("taxi_"):
            name, lane = a["id"], a["lane"]
            pos, speed = float(a["pos"]), float(a["speed"])
            row = rows[-1]
            row["vehicles"] += 1
            row["speed"] += speed
            row["halted"] += speed < STILL_MPS
            seen.add(name)
            before = still.get(name)
            here = before and before[0] == lane and abs(before[1] - pos) < 0.5
            if speed < STILL_MPS and here:
                before[3] = now
                return
            if before:
                close(name, False)
            if speed < STILL_MPS:
                still[name] = [lane, pos, now, now]

    reader = expat.ParserCreate()
    reader.StartElementHandler = handle
    try:
        with gzip.open(path, "rb") as source:
            reader.ParseFile(source)
    except (OSError, EOFError, zlib.error, expat.ExpatError, KeyError, ValueError) as error:
        notes.append(f"{path.name}을 끝까지 읽지 못했습니다. {type(error).__name__}")
        return dict(complete=False, rows=[], stalls=[])
    leave()
    for name in list(still):
        close(name, True)
    for row in rows:
        speed = row.pop("speed")
        row["speed_kmh"] = round(3.6 * speed / row["vehicles"], 2) if row["vehicles"] else None
    stalls.sort(key=lambda s: (-s["duration_s"], s["vehicle_id"]))
    return dict(complete=bool(rows), rows=rows, stalls=stalls)


# Accounts -----------------------------------------------------------------


def request_table(events):
    rows = {}
    for e in events:
        name, key = e["event"], e.get("request_id")
        if name == "requested":
            rows[key] = dict(
                request_id=key,
                gate=e.get("gate"),
                zone=None,
                taxi_id=None,
                trip_no=None,
                request_s=e["t"],
                **dict.fromkeys(STAMPS.values()),
                cancelled=0,
            )
        row = rows.get(key)
        if row is None:
            continue
        if name == "assigned":
            row.update({k: e.get(k) for k in ("zone", "taxi_id", "trip_no")})
        elif name == "assignment_cancelled":
            row["cancelled"] += 1
            row["approach_s"] = None
        field = STAMPS.get(name)
        # The first assignment starts the walk. Later steps belong to the final taxi.
        if field and (name != "assigned" or row[field] is None):
            row[field] = e["t"]
    for row in rows.values():
        boarded, dropped = row["boarded_s"], row["dropped_s"]
        row["wait_s"] = None if boarded is None else boarded - row["request_s"]
        row["ride_s"] = None if dropped is None or boarded is None else dropped - boarded
    return list(rows.values())


def missed_curb(event):
    return event["event"] == "assignment_cancelled" and event.get("reason") == "missed_curb"


def missed_curbs(events):
    """Every pass of a berth, also when a later taxi served the same call."""
    keys = ("t", "request_id", "taxi_id", "trip_no", "zone", "reason")
    return [{k: e.get(k) for k in keys} for e in events if missed_curb(e)]


def stand_table(events, zones, stops=None):
    """stops_match is None and the stand is not complete while SUMO's stops are unknown."""
    counts = {z: dict.fromkeys(CURB_EVENTS, 0) for z in zones}
    for e in events:
        if e["event"] in CURB_EVENTS and e.get("zone") in counts:
            counts[e["zone"]][e["event"]] += 1
    for zone, row in counts.items():
        seen = None if stops is None else stops.get(zone)
        steps = all(row[k] for k in CURB_EVENTS)
        row["sumo_parking_stops"] = seen
        row["stops_match"] = None if seen is None else seen == row["at_curb"]
        row["complete"] = steps and row["stops_match"] is True
    return counts


def times(values):
    values = [v for v in values if v is not None]
    return dict(median=median(values) if values else None, p95=p95(values), samples=len(values))


def judge(facts):
    """facts: counts by the names of ISSUES and WARNINGS, plus stage, simulated and partial.

    Returns status, issues, warnings and training. A missing count is an issue by itself.
    """
    issues, unknown = [], []
    failed = not facts.get("simulated") or facts.get("stage") != "completed"
    if failed:
        issues.append(
            dict(
                code="run_failed",
                count=1,
                text=f"주행 또는 집계 미완료. {facts.get('error') or facts.get('stage')}",
            )
        )
    elif facts.get("partial"):
        issues.append(dict(code="partial_run", count=1, text="계획한 종료 시각 전에 끝낸 단축 실행"))
    for code, text in ISSUES.items():
        value = facts.get(code)
        if value is None:
            unknown.append(code)
        elif value:
            issues.append(dict(code=code, count=value, text=f"{text} {value}건"))
    if unknown:
        issues.append(
            dict(
                code="unverified",
                count=len(unknown),
                text="자료가 없어 확인하지 못한 항목: " + ", ".join(ISSUES[k] for k in unknown),
            )
        )
    warnings = [
        dict(code=code, count=facts[code], text=f"{text} {facts[code]}건")
        for code, text in WARNINGS.items()
        if facts.get(code)
    ]
    status = (
        "failed" if failed else "partial" if facts.get("partial") else "abnormal" if issues else "normal"
    )
    reasons = [i["code"] for i in issues]
    if facts.get("condition") == "control":
        reasons.append("control_run")
    return dict(
        status=status,
        issues=issues,
        warnings=warnings,
        training=dict(eligible=not reasons, excluded_because=reasons),
    )


def minutes(width, events, observations, metrics, samples, eligible, step_s=1):
    """Join all sources on int(t // width) * width. Absent sources stay None.

    complete  every step was observed for all taxis and stands, and background cars were sampled
    clean     no incident, missed curb or long standstill touches the row
    training  the run is eligible and the row is both
    The first row of a run lacks second 0 and the last one holds only the end, so neither is full.
    """
    rows, stand_samples = {}, {}
    zones = (metrics or {}).get("zones") or {}
    full = round(width / step_s)

    def row(t):
        start = int(t // width) * width
        if start not in rows:
            rows[start] = dict(
                start_s=start,
                end_s=start + width,
                samples=0,
                taxis=None,
                stands={},
                background=None,
                events=dict.fromkeys(COUNTED, 0),
                missed_curbs=0,
                stalled_taxis=0,
                stalled_background=0,
            )
        return rows[start]

    def mark(stalls, key):
        for stall in stalls:
            first = int(stall["start_s"] // width) * width
            for start in range(first, int(stall["last_s"]) + 1, width):
                row(start)[key] += 1

    for item in (observations or {}).get("intervals", ()):
        values = dict(item)
        target = row(values.pop("start_s"))
        target["samples"] = values.pop("samples")
        target["taxis"] = values
    for zone, data in zones.items():
        for item in data["by_interval"]:
            stand_samples[item["start_s"], zone] = item.get("samples")
            row(item["start_s"])["stands"][zone] = {
                k: v for k, v in item.items() if k not in ("start_s", "samples")
            }
    for item in samples["rows"]:
        row(item["t"])["background"] = dict(item)
    for e in events:
        if e["event"] in COUNTED:
            row(e["t"])["events"][e["event"]] += 1
        if missed_curb(e):
            row(e["t"])["missed_curbs"] += 1
    mark((observations or {}).get("stalls", ()), "stalled_taxis")
    mark(samples.get("stalls", ()), "stalled_background")
    result = [rows[k] for k in sorted(rows)]
    for item in result:
        item["complete"] = bool(
            item["samples"] == full
            and item["taxis"].get("taxi_missing_samples") == 0
            and zones
            and all(stand_samples.get((item["start_s"], z)) == full for z in zones)
            and item["background"]
            and item["background"]["vehicles"] > 0
        )
        item["clean"] = not (
            item["stalled_taxis"]
            or item["stalled_background"]
            or item["missed_curbs"]
            or any(item["events"][k] for k in INCIDENTS)
        )
        item["training"] = bool(eligible and item["complete"] and item["clean"])
    return result


# Reports ------------------------------------------------------------------


def changed_inputs(folder, run):
    from .build_map import fingerprint

    files = (run.get("inputs") or {}).get("files")
    if not files:
        return None
    return sum(
        not (folder / name).is_file() or fingerprint(folder / name) != digest
        for name, digest in files.items()
    )


def missing_frames(run):
    fcd, step = run.get("fcd"), run["settings"]["step_s"]
    if not fcd or run.get("end_s") is None:
        return None
    # The first state exists one step after the start.
    return max(0, int((run["end_s"] - run["fcd_window"][0]) / step) - fcd["steps"])


def write_run(folder):
    notes = []
    run = live.read(folder / "run.json")
    settings, experiment = run["settings"], run["experiment"]
    metrics = read_optional(folder / "metrics.json", notes)
    observations = read_optional(folder / "observations.json", notes)
    events = read_events(folder / "events.jsonl", notes)
    table = request_table(events)
    stops = parking_stops(folder / "stops.xml", settings["curbs"], notes)
    stands = stand_table(events, settings["curbs"], stops)
    samples = traffic_samples(
        folder / "traffic-samples.xml.gz", notes, experiment["stall_s"], experiment["deadlock_s"]
    )
    if not (folder / "fcd.xml.gz").is_file():
        notes.append("fcd.xml.gz 파일이 없습니다.")
    unread = len(notes)
    safety = (metrics or {}).get("safety") or {}
    sumo = (metrics or {}).get("sumo") or {}
    notes.extend(safety.get("notes", ()))
    missed = missed_curbs(events)
    expected = sum(band[2] for band in settings["distance_bands"].values())
    boarded = sum(r["boarded_s"] is not None for r in table)
    dropped = sum(r["dropped_s"] is not None for r in table)
    stalls = None if observations is None else observations["stalls"]

    def stalled(test):
        return None if stalls is None else sum(map(test, stalls))

    def background(name):
        return sum(s["level"] == name for s in samples["stalls"]) if samples["complete"] else None

    def count(name):
        return sum(e["event"] == name for e in events) if events else None

    facts = dict(
        condition=run["condition"],
        stage=run["stage"],
        error=run.get("error"),
        simulated=run.get("simulated"),
        partial=run.get("partial"),
        collisions=safety.get("collisions"),
        teleports=safety.get("teleports"),
        emergency_stops=safety.get("emergency_stops"),
        emergency_braking=safety.get("emergency_braking"),
        lost=count("lost"),
        missing_stands=sum(not all(row[k] for k in CURB_EVENTS) for row in stands.values()),
        stop_mismatch=None
        if stops is None
        else sum(not row["stops_match"] for row in stands.values()),
        missed_curb=len(missed) if events else None,
        not_released=expected - len(table),
        not_boarded=len(table) - boarded,
        not_dropped=boarded - dropped,
        deadlocks=stalled(lambda s: s["level"] == "confirmed"),
        stalls_open=stalled(lambda s: s["level"] == "suspected" and s["ended_by"] is None),
        stalls_ended=stalled(lambda s: s["ended_by"] is not None),
        background_deadlocks=background("confirmed"),
        background_stalls=background("suspected"),
        missing_frames=missing_frames(run),
        changed_inputs=changed_inputs(folder, run),
        incomplete_files=unread,
        safety_notes=len(safety["notes"]) if "notes" in safety else None,
        cancelled=count("assignment_cancelled"),
        rejected=count("command_rejected"),
        waiting_insertion=int((sumo.get("vehicles") or {}).get("waiting", 0)),
        missing_samples=None
        if observations is None
        else sum(row["taxi_missing_samples"] for row in observations["intervals"]),
    )
    verdict = judge(facts)
    skip = ("trips", "notes")
    summary = dict(
        format=FORMAT,
        run_id=run["run_id"],
        scenario=run["scenario"],
        condition=run["condition"],
        teleport_s=experiment["teleport_s"],
        seed=run["seed"],
        synthetic=True,
        basis=run["basis"],
        origin_clock=run["origin_clock"],
        end_s=run.get("end_s"),
        planned_end_s=settings["end_s"],
        inputs_sha256=run["inputs"]["sha256"],
        changed_inputs=facts["changed_inputs"],
        net_sha256=run["network"]["net_sha256"],
        **verdict,
        requests=dict(
            planned=expected,
            released=len(table),
            boarded=boarded,
            dropped=dropped,
            by_gate={
                g: sum(r["gate"] == g for r in table) for g in settings["gate_counts"][run["pattern"]]
            },
            wait_s=times(r["wait_s"] for r in table),
            ride_s=times(r["ride_s"] for r in table),
        ),
        stands=stands,
        missed_curbs=dict(count=facts["missed_curb"], rows=missed),
        stalls=dict(
            note=STALL_NOTE,
            definition=None if observations is None else observations["definition"],
            taxi_suspected=stalled(lambda s: s["level"] == "suspected"),
            taxi_confirmed=facts["deadlocks"],
            taxi=stalls,
            background_suspected=facts["background_stalls"],
            background_confirmed=facts["background_deadlocks"],
            background_longest=samples["stalls"][:20],
        ),
        sumo=sumo or None,
        safety={k: v for k, v in safety.items() if k not in skip} or None,
        reused_trips=(metrics or {}).get("reused_trips"),
        distance_m=(metrics or {}).get("distance_m"),
        traffic={
            k: v for k, v in ((metrics or {}).get("traffic") or {}).items() if k != "sites"
        }
        or None,
        background_count=run.get("background_count"),
        fcd=run.get("fcd"),
        notes=notes,
    )
    head = dict(format=FORMAT, run_id=run["run_id"], status=verdict["status"])
    rows = minutes(
        settings["interval_s"], events, observations, metrics, samples,
        verdict["training"]["eligible"], settings["step_s"],
    )  # fmt: skip
    live.write(folder / "requests.json", dict(head, requests=table))
    live.write(
        folder / "minutes.json", dict(head, interval_s=settings["interval_s"], intervals=rows)
    )
    live.write(folder / "summary.json", summary)
    return summary


def figures(summary):
    wait, ride = summary["requests"]["wait_s"], summary["requests"]["ride_s"]
    safety, stalls = summary["safety"] or {}, summary["stalls"]
    return dict(
        released=summary["requests"]["released"],
        boarded=summary["requests"]["boarded"],
        dropped=summary["requests"]["dropped"],
        wait_median_s=wait["median"],
        wait_p95_s=wait["p95"],
        ride_median_s=ride["median"],
        collisions=safety.get("collisions"),
        teleports=safety.get("teleports"),
        taxi_teleports=safety.get("taxi_teleports"),
        emergency_stops=safety.get("emergency_stops"),
        emergency_braking=safety.get("emergency_braking"),
        taxi_stalls_suspected=stalls["taxi_suspected"],
        taxi_deadlocks_confirmed=stalls["taxi_confirmed"],
        background_stalls_suspected=stalls["background_suspected"],
        background_deadlocks_confirmed=stalls["background_confirmed"],
        **{f"boarded_{z}": row["boarded"] for z, row in summary["stands"].items()},
    )


def first_difference(a, b):
    """Time of the first event at which two runs part, or None if all events agree."""
    for left, right in zip(a, b):
        if left != right:
            return min(left["t"], right["t"])
    if len(a) != len(b):
        return (a if len(a) > len(b) else b)[min(len(a), len(b))]["t"]
    return None


def intact(summary):
    """The recorded hashes only describe the inputs while the files still have them."""
    if "changed_inputs" in summary:
        return summary["changed_inputs"] == 0
    return not has_issue(summary, "changed_inputs")  # written before the field existed


def has_issue(summary, code):
    return any(i["code"] == code for i in summary.get("issues", ()))


def compare(strict, control, strict_events, control_events):
    values = {s["condition"]: figures(s) for s in (strict, control)}
    first, second = values["strict"], values["control"]
    keys = ("inputs_sha256", "net_sha256", "seed", "planned_end_s")
    unchanged = {s["condition"]: intact(s) for s in (strict, control)}
    matched = all(strict[k] == control[k] for k in keys) and all(unchanged.values())
    comparable = (
        matched
        and not any(has_issue(s, "incomplete_files") for s in (strict, control))
        and strict["end_s"] == control["end_s"]
        and all(s["status"] in ("normal", "abnormal") for s in (strict, control))
    )
    return dict(
        format=FORMAT,
        only_difference="--time-to-teleport",
        teleport_s={s["condition"]: s["teleport_s"] for s in (strict, control)},
        inputs_match=matched,
        inputs_unchanged=unchanged,
        inputs_sha256={s["condition"]: s["inputs_sha256"] for s in (strict, control)},
        comparable=comparable,
        status={s["condition"]: s["status"] for s in (strict, control)},
        strict=first,
        control=second,
        control_minus_strict={
            k: None if None in (first[k], second[k]) else round(second[k] - first[k], 3)
            for k in first
        }
        if comparable
        else None,
        first_event_difference_s=first_difference(strict_events, control_events),
        note=(
            "동일한 합성 입력과 시드 하나를 비교한 결과이며 통계적 효과나 실측이 아님. "
            "차이는 비교군에서 기본 조건을 뺀 값. 미완료 호출은 대기·승차 시간 표본에서 빠지므로 "
            "표본 수와 함께 해석해야 함."
        ),
    )


def write_pair(group):
    summaries = [live.read(group / n / "summary.json") for n in ("strict", "control")]
    events = [read_events(group / n / "events.jsonl", []) for n in ("strict", "control")]
    result = compare(*summaries, *events)
    live.write(group / "comparison.json", result)
    return result


def lines(summary):
    def n(value, unit=""):
        return "없음" if value is None else f"{value:g}{unit}"

    r, wait = summary["requests"], summary["requests"]["wait_s"]
    yield (
        f"{summary['condition']} · 판정 {summary['status']} · 학습용 "
        f"{'가능' if summary['training']['eligible'] else '제외'}"
    )
    yield (
        f"호출 {r['released']}/{r['planned']} · 탑승 {r['boarded']} · 하차 {r['dropped']} · "
        f"대기 중앙값 {n(wait['median'], '초')} · p95 {n(wait['p95'], '초')}"
    )
    yield "승차대 탑승 " + " · ".join(f"{z} {v['boarded']}" for z, v in summary["stands"].items())
    for item in summary["issues"]:
        yield "이상: " + item["text"]
    for item in summary["warnings"]:
        yield "주의: " + item["text"]
