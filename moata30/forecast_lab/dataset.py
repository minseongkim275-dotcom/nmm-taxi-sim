"""한 실행의 원장 → E 입력, 정답, 품질 표. 입력은 당시 알려진 사건으로만 만든다."""

import random

from . import collisions, config, minutes, quality, targets
from .contract import CSV_COLUMNS, HORIZONS, KEY, MINUTE
from .registry import BAYS, ENTRANCES

ZONE_KEY = KEY + ["bucket_at"]
ROAD_KEY = KEY + ["entrance_id", "bucket_at"]
COLUMNS = {
    **CSV_COLUMNS,
    "zone_inputs.csv": MINUTE + ["new_people_5m", "new_people_15m", "boarded_people_5m"],
    "entrance_inputs.csv": ROAD_KEY + [
        "free_flow_seconds", "entering_vehicle_count", "observed_travel_seconds",
        "completed_count_5m", "last_observation_age_s", "coverage_ratio",
    ],
    "context.csv": ZONE_KEY + [
        "feature_name", "value", "unit", "observed_at", "issued_at", "valid_at", "available_at",
        "age_s", "source_id", "revision_id", "quality_flag",
    ],
    "input_quality.csv": ZONE_KEY + ["entrance_id", "field", "observed", "available_at", "reason"],
    "label_quality.csv": ZONE_KEY + [
        "entrance_id", "target", "horizon_min", "valid", "reason", "n_entered", "n_completed", "label_ready_at",
    ],
    "labels/zone.csv": ZONE_KEY + [f"y_{k}_people_{h}m" for k in ("new", "waiting") for h in HORIZONS],
    "labels/entrance.csv": ROAD_KEY + [f"y_travel_seconds_{h}m" for h in HORIZONS],
}  # fmt: skip
INPUTS = ("zone_inputs.csv", "entrance_inputs.csv", "context.csv", "input_quality.csv")
LABELS = ("labels/zone.csv", "labels/entrance.csv", "label_quality.csv")
FRESH_S = dict(area_population_min=600, area_population_max=600, queue_m=120)


class _Rows:
    """The stored passage table with the few fields road_rows needs."""

    def __init__(self, table, clock):
        at = lambda v: None if v is None else clock.sim(v)
        self.rows = [
            dict(entrance_id=r["entrance_id"], entered_s=at(r["entered_at"]), exited_s=at(r["exited_at"]), closed_s=at(r["closed_at"]))
            for r in table
        ]


def build(run):
    """{file: rows}. run: events, passages, config, end_s, entrances, ids and folk or None."""
    from .contract import Clock

    c, ids, clock = run.config, run.ids, Clock(run.config["epoch_utc"])
    meta = dict(ids, notices=config.notices(c))
    fact = minutes.build(run.events, clock, BAYS, run.end_s, meta)
    known = minutes.build(run.events, clock, BAYS, run.end_s, meta, known=True)
    hits = getattr(run, "collisions", ())
    index = {z: targets.by_minute(fact, z) for z in BAYS}
    scored = [t for t in config.scored_minutes(c)]
    tables = {name: [] for name in COLUMNS}
    tables["zone_minutes.csv"] = fact
    for zone in BAYS:
        for t in scored:
            at = clock.at(t)
            key = dict(ids, zone_id=zone, bucket_at=at)
            labels = targets.zone_labels(index[zone], at)
            hurt = {h: collisions.touches(hits, None, t - collisions.INPUT_S, t + 60 * h) for h in HORIZONS}
            for h in HORIZONS:
                if hurt[h]:
                    labels[f"y_waiting_people_{h}m"] = None
            tables["zone_targets.csv"].append(dict(key, **targets.zone_inputs(index[zone], at), **labels))
            tables["labels/zone.csv"].append(dict(key, **labels))
            for kind in ("new", "waiting"):
                for h in HORIZONS:
                    value = labels[f"y_{kind}_people_{h}m"]
                    seen = t + 60 * h <= run.end_s
                    tables["label_quality.csv"].append(
                        dict(
                            key, entrance_id=None, target=f"{kind}_people", horizon_min=h, valid=int(value is not None),
                            reason=None if value is not None else "RIGHT_CENSORED" if not seen
                            else "COLLISION" if kind == "waiting" and hurt[h] else "INCOMPLETE_LEDGER",
                            n_entered=None, n_completed=None,
                            label_ready_at=clock.at(t + 60 * h) if value is not None else None,
                        )
                    )  # fmt: skip
    _zone_inputs(tables, known, c, clock, ids)
    _roads(tables, run, clock, scored)
    _context(tables, run, clock)
    return tables


def _zone_inputs(tables, known, c, clock, ids):
    shown = []
    for row in known:
        lost = minutes.reported_gap(c["report_gaps"], row["zone_id"], clock.sim(row["bucket_at"]))
        if not lost:
            shown.append(row)
    index = {z: targets.by_minute(shown, z) for z in BAYS}
    for row in known:
        zone, at = row["zone_id"], row["bucket_at"]
        there = at in index[zone]
        blank = {k: None for k in MINUTE[7:]}
        values = targets.zone_inputs(index[zone], at)
        tables["zone_inputs.csv"].append({**row, **({} if there else blank), **values})
        early = clock.sim(at)
        for field, present in (("zone_minute", there), *((k, v is not None) for k, v in values.items())):
            short = field.endswith("5m") and early < (900 if "15m" in field else 300)
            tables["input_quality.csv"].append(
                dict(ids, zone_id=zone, bucket_at=at, entrance_id=None, field=field, observed=int(present),
                     available_at=at if present else None,
                     reason=None if present else "MISSING_HISTORY" if short else "INCOMPLETE_LEDGER")
            )  # fmt: skip


def _roads(tables, run, clock, scored):
    hits = getattr(run, "collisions", ())
    book = _Rows(run.passages, clock)
    gaps = run.config["sensor_gaps"]
    for t in range(60, run.end_s + 1, 60):
        for row in quality.road_rows(book, run.entrances, clock, t, gaps, run.ids):
            tables["entrance_inputs.csv"].append(row)
            for field in ("entering_vehicle_count", "observed_travel_seconds"):
                there = row[field] is not None
                tables["input_quality.csv"].append(
                    dict(run.ids, zone_id=row["zone_id"], bucket_at=row["bucket_at"], entrance_id=row["entrance_id"],
                         field=field, observed=int(there), available_at=row["bucket_at"] if there else None,
                         reason=None if there else row["reason"])
                )  # fmt: skip
    seen = {(r["entrance_id"], r["bucket_at"]): r for r in tables["entrance_inputs.csv"]}
    by_road = {}
    for r in run.passages:
        by_road.setdefault(r["entrance_id"], []).append(r)
    for road in run.entrances:
        name = road["entrance_id"]
        for t in scored:
            at = clock.at(t)
            key = dict(run.ids, zone_id=road["zone_id"], entrance_id=name, bucket_at=at)
            values = {}
            for h in HORIZONS:
                u = t + 60 * h
                label = targets.travel_label(by_road.get(name, []), name, clock.at(u))
                if u + 60 > run.end_s:
                    label.update(value=None, reason="RIGHT_CENSORED", ready_at=None)
                elif label["value"] is not None:
                    done = clock.sim(label["ready_at"])
                    if collisions.touches(hits, name, t - collisions.INPUT_S, done):
                        label.update(value=None, reason="COLLISION", ready_at=None)
                values[f"y_travel_seconds_{h}m"] = label["value"]
                tables["label_quality.csv"].append(
                    dict(key, target="travel_seconds", horizon_min=h, valid=int(label["value"] is not None),
                         reason=label["reason"], n_entered=label["n_entered"], n_completed=label["n_completed"],
                         label_ready_at=label["ready_at"])
                )  # fmt: skip
            tables["labels/entrance.csv"].append(dict(key, **values))
            now = seen.get((name, at), dict(entering_vehicle_count=None, observed_travel_seconds=None))
            tables["entrance_targets.csv"].append(
                dict(key, free_flow_seconds=road["free_flow_seconds"],
                     entering_vehicle_count=now["entering_vehicle_count"],
                     observed_travel_seconds=now["observed_travel_seconds"], **values)
            )  # fmt: skip
    registered = {r["entrance_id"] for r in run.entrances}
    tables["entrance_passages.csv"] = [dict(run.ids, **r) for r in run.passages if r["entrance_id"] in registered]


# 보조 문맥 ------------------------------------------------------------------


def context_at(observations, t):
    """Newest received value per feature at t. A stale value is unknown, not repeated."""
    best = {}
    for row in observations:
        if row["available_s"] <= t and row["observed_s"] <= t:
            old = best.get(row["feature_name"])
            if old is None or row["observed_s"] > old["observed_s"]:
                best[row["feature_name"]] = row
    result = []
    for name, row in sorted(best.items()):
        age = t - row["observed_s"]
        stale = age >= FRESH_S.get(name, 600)
        result.append(dict(row, value=None if stale else row["value"], age_s=age, quality_flag="STALE" if stale else "SIMULATED"))
    return result


def population(folk, c):
    """A simulated five-minute crowd sensor: 130 s late, a range of ±5 %, some gaps."""
    rng = random.Random(folk["seeds"]["context"])
    leave = sorted((g["start_s"] + 60 * m, n) for g in folk["gates"].values() for m, n in enumerate(g["passed"]) if n)
    base, attended = 6000, folk["show"]["attended"]
    rows = []
    for t in range(0, c["end_s"] + 1, 300):
        # 출구를 지난 사람은 평균 12분 더 이 지역에 남는다고 가정한다.
        gone = sum(n * min(1.0, max(0.0, (t - at) / 1440)) for at, n in leave)
        value = (base + attended - gone) * rng.gauss(1, 0.02)
        if rng.random() < 0.03:
            continue
        for name, share in (("area_population_min", 0.95), ("area_population_max", 1.05)):
            rows.append(dict(feature_name=name, value=round(value * share), unit="명", observed_s=t, available_s=t + 130,
                             source_id="SIM_POPULATION_5MIN", revision_id="1"))  # fmt: skip
    return rows


def _context(tables, run, clock):
    if run.folk is None:
        return
    rows = population(run.folk, run.config)
    queues = getattr(run, "queues", {})
    for t in range(60, run.end_s + 1, 60):
        for zone in BAYS:
            own = [r for r in queues.get(zone, ()) if r["observed_s"] == t]
            for r in context_at(rows + own, t):
                tables["context.csv"].append(
                    dict(run.ids, zone_id=zone, bucket_at=clock.at(t), feature_name=r["feature_name"], value=r["value"],
                         unit=r["unit"], observed_at=clock.at(r["observed_s"]), issued_at=clock.at(r["observed_s"]),
                         valid_at=clock.at(r["observed_s"]), available_at=clock.at(r["available_s"]), age_s=r["age_s"],
                         source_id=r["source_id"], revision_id=r["revision_id"], quality_flag=r["quality_flag"])
                )  # fmt: skip


def coverage(tables):
    """Expected = valid + missing, for every target, horizon and place."""
    from collections import Counter

    groups = {}
    for r in tables["label_quality.csv"]:
        key = r["target"], r["horizon_min"], r["entrance_id"] or r["zone_id"]
        groups.setdefault(key, []).append(r)
    return [
        dict(target=k[0], horizon_min=k[1], place=k[2], expected=len(rows), valid=sum(r["valid"] for r in rows),
             missing=dict(Counter(r["reason"] for r in rows if not r["valid"])))
        for k, rows in sorted(groups.items())
    ]  # fmt: skip


def entrance_table(free_flow, net_hash, mapping_version):
    """entrances.csv: only scored entrances with a calibrated free-flow time."""
    rows = []
    for name, e in ENTRANCES.items():
        if e["scored"] and name in free_flow:
            f = free_flow[name]
            rows.append(dict(entrance_id=name, zone_id=e["zone_id"], direction=e["direction"], distance_m=f["distance_m"],
                             free_flow_seconds=f["seconds"], calibration_source=f["source"], calibration_n=f["n"],
                             vehicle_scope="ALL", mapping_version=mapping_version, net_hash=net_hash))  # fmt: skip
    return rows
