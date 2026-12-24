"""Safety account of one run, read from SUMO's own output files. Nothing is written here.

statistics.xml and collisions.xml are authoritative. The controller's TraCI contact events
use another definition (a pair that separates and touches again counts again), so they are
only reported as ``contacts``. A value that no file supplies is None, never zero.

SUMO stamps a collision with the time at which its step began. The controller, events.jsonl
and the FCD see the result of that step one step length later. Window counts use their clock.
"""

import json
import math
from statistics import median
from xml.etree import ElementTree as ET

INCIDENTS = (
    "collisions",
    "taxi_collisions",
    "teleports",
    "taxi_teleports",
    "emergency_stops",
    "taxi_emergency_stops",
)
CONTACT_NOTE = "제어기가 1초마다 확인한 접촉입니다. 떨어졌다 다시 닿은 차량 쌍은 다시 셉니다."


def read_statistics(path):
    """SUMO's own totals and warnings, kept separate from the controller's counts."""
    root = ET.parse(path).getroot()
    return {
        name: dict(root.find(name).attrib)
        for name in ("vehicles", "teleports", "safety")
        if root.find(name) is not None
    }


def read_collisions(path):
    """One (time, type, involves a taxi, vehicle pair) per recorded collision."""
    rows = []
    for _, node in ET.iterparse(path):
        if node.tag != "collision":
            continue
        a = node.attrib
        names = a["collider"], a["victim"]
        kinds = [a.get(k + "Type") or name for k, name in zip(("collider", "victim"), names)]
        taxi = any(k.startswith("taxi") for k in kinds)
        rows.append((float(a["time"]), a.get("type", "unknown"), taxi, tuple(sorted(names))))
        node.clear()
    return rows


def read_events(path):
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def _load(folder, name, reader, notes):
    try:
        return reader(folder / name)
    except FileNotFoundError:
        notes.append(f"{name} 파일이 없습니다.")
    except (ET.ParseError, ValueError, KeyError) as error:
        notes.append(f"{name} 파일을 끝까지 읽지 못했습니다. {error}")
    return None


def _count(table, group, key):
    try:
        return int(table[group][key])
    except (KeyError, TypeError, ValueError):
        return None


def _group(rows, key):
    """rows: per-request records. ``key`` is None on those that never finished the leg."""
    times = sorted(r[key] for r in rows if r[key] is not None)
    return dict(
        total=len(rows),
        completed=len(times),
        unfinished=len(rows) - len(times),
        median_s=median(times) if times else None,
        p95_s=times[math.ceil(0.95 * len(times)) - 1] if times else None,
    )


def _split(rows, leg, key):
    hit = [r for r in rows if r[leg]]
    return dict(
        denominator=len(rows),
        affected=len(hit),
        ratio=round(len(hit) / len(rows), 4) if rows else None,
        with_teleport=_group(hit, key),
        without_teleport=_group([r for r in rows if not r[leg]], key),
    )


def trip_effects(events):
    """Requests whose own taxi was teleported, split at boarding. Every request is kept.

    The engine logs a forced move before that second's boarding, so file order decides.
    A forced move under an assignment that was later cancelled still delayed the passenger.
    """
    trips = {}
    empty = 0
    for e in events:
        name, request, t = e["event"], e.get("request_id"), e["t"]
        if name == "requested":
            trips.setdefault(
                request,
                dict(request_id=request, asked=t, before_boarding=0, on_trip=0, wait_s=None, ride_s=None),
            )
        if name == "teleport" and e.get("taxi_id") is not None and request is None:
            empty += 1
        trip = trips.get(request)
        if trip is None:
            continue
        if name == "boarded" and trip["wait_s"] is None:
            trip["wait_s"] = t - trip["asked"]
        elif name == "dropped" and trip["wait_s"] is not None and trip["ride_s"] is None:
            trip["ride_s"] = t - trip["asked"] - trip["wait_s"]
        elif name == "teleport":
            trip["before_boarding" if trip["wait_s"] is None else "on_trip"] += 1
    rows = list(trips.values())
    affected = [r for r in rows if r["before_boarding"] or r["on_trip"]]
    return dict(
        requests=len(rows),
        affected_any=len(affected),
        before_boarding=_split(rows, "before_boarding", "wait_s"),
        on_trip=_split([r for r in rows if r["wait_s"] is not None], "on_trip", "ride_s"),
        empty_taxi_teleports=empty,
        affected=[{k: v for k, v in r.items() if k != "asked"} for r in affected],
    )


def analyse(folder, run, metrics, *, window=None):
    """``window`` overrides the recorded FCD range, on the controller's clock."""
    notes = []
    stats, source = _load(folder, "statistics.xml", read_statistics, notes), "statistics.xml"
    if stats is None and metrics.get("sumo"):
        stats, source = metrics["sumo"], "metrics.json"
        notes.append("metrics.json에 저장된 SUMO 통계를 대신 사용했습니다.")
    raw = _load(folder, "collisions.xml", read_collisions, notes)
    events = _load(folder, "events.jsonl", read_events, notes)
    # overlay() moves the controller's counts, so a repeated finish finds them there.
    controller = metrics.get("controller_incidents") or {
        k: metrics[k] for k in INCIDENTS if k in metrics
    }

    collisions, collision_source = _count(stats, "safety", "collisions"), source
    if raw is not None:
        if collisions is None:
            collisions, collision_source = len(raw), "collisions.xml"
        elif collisions != len(raw):
            notes.append(
                f"SUMO 충돌 합계 {collisions}건과 collisions.xml 기록 {len(raw)}건이 다릅니다. "
                "택시 관련·재생 구간 수는 collisions.xml 기준입니다."
            )
    teleports = _count(stats, "teleports", "total")
    stops = _count(stats, "safety", "emergencyStops")
    named = {k: [] for k in ("collision", "teleport", "emergency_stop")}
    for e in events or ():
        if e["event"] in named:
            named[e["event"]].append(e)
    forced = named["teleport"]
    if events is not None:
        for label, total, seen in (
            ("강제 이동", teleports, len(forced)),
            ("비상 정지", stops, len(named["emergency_stop"])),
        ):
            if total is not None and total != seen:
                notes.append(f"SUMO {label} 합계 {total}건과 배차 사건 기록 {seen}건이 다릅니다.")

    def taxis(rows):
        return sum(e.get("taxi_id") is not None for e in rows)

    # Zero events only mean zero forced moves when some count confirms it.
    known = teleports if teleports is not None else controller.get("teleports")
    recorded = events is not None and (bool(forced) or known == 0)
    trips = None
    if recorded:
        complete = None if teleports is None else teleports == len(forced)
        trips = dict(trip_effects(events), complete=complete)
    elif events is not None:
        notes.append("강제 이동이 호출별로 기록되지 않아 영향받은 운행을 구분할 수 없습니다.")

    touch = named["collision"]
    pairs = None
    if touch and all(e.get("vehicles") for e in touch):
        pairs = len({tuple(sorted(e["vehicles"])) for e in touch})
    elif events is not None and controller.get("collisions") == 0:
        pairs = 0
    contacts = dict(
        total=controller.get("collisions", len(touch) if touch else None),
        taxi=controller.get("taxi_collisions", taxis(touch) if touch else None),
        pairs=pairs,
        repeated=None if pairs is None else len(touch) - pairs,
        note=CONTACT_NOTE,
    )

    fcd = run.get("fcd") or {}
    start, end = window or (fcd.get("begin_s"), fcd.get("end_s"))
    step = (run.get("settings") or {}).get("step_s")
    span = dict.fromkeys(
        ("collisions", "taxi_collisions", "contacts", "teleports", "taxi_teleports")
    )
    if start is not None and end is not None:
        if raw is not None and step:
            inside = [r for r in raw if start - 1e-6 <= r[0] + step <= end + 1e-6]
            span.update(collisions=len(inside), taxi_collisions=sum(r[2] for r in inside))
        elif raw is not None:
            notes.append("시뮬레이션 간격을 몰라 재생 구간의 충돌 수를 맞출 수 없습니다.")

        def within(rows):
            return [e for e in rows if start - 1e-6 <= e["t"] <= end + 1e-6]

        if recorded:
            span.update(teleports=len(within(forced)), taxi_teleports=taxis(within(forced)))
        if contacts["total"] is not None and events is not None:
            span["contacts"] = len(within(touch))

    by_type = {}
    for row in raw or ():
        by_type[row[1]] = by_type.get(row[1], 0) + 1
    values = dict(
        collisions=collisions,
        taxi_collisions=None if raw is None else sum(r[2] for r in raw),
        emergency_braking=_count(stats, "safety", "emergencyBraking"),
        emergency_stops=stops,
        teleports=teleports,
    )
    if stats is None and raw is None:
        status = "unavailable"
    else:
        status = "partial" if notes or None in values.values() else "ok"
    return dict(
        status=status,
        **values,
        taxi_teleports=taxis(forced) if recorded else None,
        collisions_by_type=None if raw is None else by_type,
        teleport_reasons={
            k: _count(stats, "teleports", k) for k in ("jam", "yield", "wrongLane")
        },
        contacts=contacts,
        window=dict(start=start, end=end, sumo_clock_offset_s=step, **span),
        trips=trips,
        sources=dict(
            collisions=None if collisions is None else collision_source,
            taxi_collisions=None if raw is None else "collisions.xml",
            braking_stops_teleports=None if stats is None else source,
            taxi_teleports="events.jsonl" if recorded else None,
        ),
        notes=notes,
    )


def overlay(metrics, safety):
    """Metrics whose shared names hold SUMO's values; the controller's counts move aside."""
    controller = metrics.get("controller_incidents") or {
        k: metrics[k] for k in INCIDENTS if k in metrics
    }
    names = ("collisions", "taxi_collisions", "teleports", "taxi_teleports",
             "emergency_stops", "emergency_braking")  # fmt: skip
    return dict(
        metrics,
        **{k: safety[k] for k in names},
        controller_incidents=controller,
        safety=safety,
    )


def for_web(safety):
    """The manifest carries the groups; the per-request list stays in metrics."""
    trips = safety["trips"]
    if trips:
        trips = {k: v for k, v in trips.items() if k != "affected"}
    return dict(safety, trips=trips)


def lines(safety):
    """Console summary in the same words as the web results."""

    def n(value, unit="건"):
        return "기록 없음" if value is None else f"{value:,}{unit}"

    def group(row):
        if not row["completed"]:
            return f"완료 0건(미완료 {row['unfinished']}건)"
        return (
            f"중앙값 {row['median_s']:g}초 · p95 {row['p95_s']:g}초"
            f"(완료 {row['completed']}건, 미완료 {row['unfinished']}건)"
        )

    s, window, contacts = safety, safety["window"], safety["contacts"]
    out = [
        f"SUMO 충돌 {n(s['collisions'])}(택시 관련 {n(s['taxi_collisions'])}, "
        f"재생 구간 {n(window['collisions'])}) · 급제동 {n(s['emergency_braking'])} · "
        f"비상 정지 {n(s['emergency_stops'])} · 강제 이동 {n(s['teleports'])}"
        f"(택시 {n(s['taxi_teleports'])})",
        f"제어기 접촉 감지 {n(contacts['total'], '회')}(택시 관련 {n(contacts['taxi'], '회')}). "
        "반복 접촉을 다시 세므로 충돌 건수가 아닙니다.",
    ]
    if s["trips"]:
        for label, leg in (("탑승 전", "before_boarding"), ("탑승 후", "on_trip")):
            row = s["trips"][leg]
            share = "" if row["ratio"] is None else f"({row['ratio']:.1%})"
            time = "호출~탑승" if leg == "before_boarding" else "탑승~하차"
            out.append(
                f"{label} 강제 이동 {row['affected']}/{row['denominator']}건{share} · {time} "
                f"있음 {group(row['with_teleport'])}, 없음 {group(row['without_teleport'])}"
            )
        if s["trips"]["complete"] is False:
            out.append("강제 이동 기록이 SUMO 합계와 달라 운행 구분이 완전하지 않습니다.")
    return out + [f"안전 자료 확인 필요: {note}" for note in s["notes"]]
