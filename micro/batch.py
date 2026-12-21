"""Paired experiments in isolated SUMO processes. Run python3 -m micro.batch."""

import argparse
import json
import math
import subprocess
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from statistics import fmean, stdev
from tempfile import TemporaryDirectory

from . import run, stats, live
from .demand import BERTHS, NORTH_SHARE, PARAMS, PROFILE, WALK_S

# Holding passengers fixed, stress only changes external traffic on both axes.
SCENARIOS = {
    "A": ("A", 1.0),
    "B": ("B", 1.0),
    "C": ("C", 1.0),
    "stress": ("C", 1.5),
    "live": ("live", 1.0),
    "liveStress": ("live", 1.5),
}
CONTRASTS = {
    "BA": ("B", "A"),
    "CA": ("C", "A"),
    "CB": ("C", "B"),
    "stressC": ("stress", "C"),
    "liveC": ("live", "C"),
    "liveStressStress": ("liveStress", "stress"),
    "liveB": ("live", "B"),
    "liveStressLive": ("liveStress", "live"),
}
MIN_PAIRS = 30
BENEFIT_FIELDS = ("north_people", "person_wait_s", "pickup_s")
WIN_FIELDS = ("pickup_s", "north_people", "time_loss_s")
COUNTERS = (
    "teleports",
    "person_teleports",
    "collisions",
    "person_collision_warnings",
    "vehicle_person_warnings",
    "unfinished",
    "not_departed",
    "unfinished_persons",
)
METADATA = {"seed", "valid", "reasons", "error"}


def input_digests():
    files = (
        "micro/network/corridor.net.xml",
        "micro/demand.py",
        "micro/live.py",
        "micro/run.py",
        "micro/stats.py",
        "micro/batch.py",
        "data.js",
        "sumo/meta.js",
        "params/registry.yaml",
        "pedestrian/profile.json",
        "seoul/targets.json",
    )
    return {name: sha256((run.ROOT / name).read_bytes()).hexdigest() for name in files}


def interval(values):
    """Estimate a two-sided 95% Student interval over seed-level observations."""
    n = len(values)
    mean = fmean(values) if n else None
    half = None
    if n >= MIN_PAIRS:
        # As in lab/study.mjs. The t quantile expansion is used only for df >= 29.
        df, z = n - 1, 1.959963984540054
        critical = (
            z
            + (z**3 + z) / (4 * df)
            + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * df**2)
            + (3 * z**7 + 19 * z**5 + 17 * z**3 - 15 * z) / (384 * df**3)
            + (79 * z**9 + 776 * z**7 + 1482 * z**5 - 1920 * z**3 - 945 * z) / (92160 * df**4)
        )
        half = critical * stdev(values) / math.sqrt(n)
    return {
        "n": n,
        "mean": mean,
        "low": mean - half if half is not None else None,
        "high": mean + half if half is not None else None,
    }


def _one(job, scenarios=SCENARIOS):
    key, seed, people = job
    policy, scale = scenarios[key]
    with TemporaryDirectory(prefix=f"jamsil-{key}-{seed}-") as tmp:
        try:
            groups = run.simulate(Path(tmp), seed=seed, people=people, policy=policy, scale=scale)
            metrics = stats.analyze(tmp)
            metrics.update(
                taxi_trips=len(groups),
                pooled_people=sum(g["size"] for g in groups if len(g["parties"]) > 1),
                north_people=sum(g["size"] for g in groups if g["side"] == "N"),
                south_people=sum(g["size"] for g in groups if g["side"] == "S"),
                unfinished_persons=max(0, people - metrics["persons_arrived"]),
            )
            metrics.update(
                early_north_people=sum(
                    t < 900 for g in groups if g["side"] == "N" for t in g.get("departures", [])
                ),
                early_people=sum(t < 900 for g in groups for t in g.get("departures", [])),
            )
            if policy == "live":
                for signal in ("road", "queue"):
                    metrics[signal + "_switches"] = sum(
                        g["decision"]["without_" + signal] != g["side"]
                        for g in groups
                        if "decision" in g
                    )
            reasons = [name for name in COUNTERS if metrics[name] != 0]
            if metrics["persons"] != people or metrics["persons_arrived"] > people:
                reasons.append("person_count_mismatch")
            if metrics["end_s"] < 3600 or metrics["inbound"] is None or metrics["outbound"] is None:
                reasons.append("missing_traffic_observation")
            if metrics["pickup_s"] is None:
                reasons.append("missing_pickup")
            row = {"seed": seed, "valid": not reasons, "reasons": reasons, **metrics}
        except Exception as exc:
            # A single bad SUMO job must not hide the other seeds or their failures.
            error = str(exc).replace(tmp, "<run>")[:400]
            row = {
                "seed": seed,
                "valid": False,
                "reasons": ["execution_error"],
                "error": f"{type(exc).__name__}: {error}",
            }
    return key, row


def _values(left, right, field):
    """Subtract within each seed, never across unmatched observations."""
    values = []
    for seed, row in left.items():
        x = row.get(field)
        y = right.get(seed, {}).get(field) if right is not None else 0
        if x is not None and y is not None:
            values.append(x - y)
    return values


def _metrics(left, right=None):
    fields = sorted({k for row in left.values() for k in row if k not in METADATA})
    return {field: interval(_values(left, right, field)) for field in fields}


def _win_counts(left, right):
    counts = {}
    for field in WIN_FIELDS:
        values = _values(left, right, field)
        counts[field] = {
            "n": len(values),
            "wins": sum(v < 0 for v in values),
            "ties": sum(v == 0 for v in values),
            "losses": sum(v > 0 for v in values),
        }
    return counts


def _live_benefit(valid_differences):
    """Require evidence of all three reductions at both matched traffic levels."""
    conditions = {}
    for contrast in ("liveC", "liveStressStress"):
        flags = {}
        for field in BENEFIT_FIELDS:
            ci = valid_differences[contrast].get(field)
            flags[field] = ci is not None and ci["n"] >= MIN_PAIRS and ci["high"] < 0
        conditions[contrast] = {"passed": all(flags.values()), "metrics": flags}
    return {
        "passed": all(v["passed"] for v in conditions.values()),
        "minimum_pairs": MIN_PAIRS,
        "conditions": conditions,
    }


def summarize(runs):
    all_rows, valid_rows, summary = {}, {}, {}
    for key, rows in runs.items():
        indexed = {r["seed"]: r for r in rows}
        if len(indexed) != len(rows):
            raise ValueError(f"duplicate seed in {key}")
        all_rows[key] = indexed
        valid_rows[key] = {s: r for s, r in indexed.items() if r["valid"]}
        valid = len(valid_rows[key])
        summary[key] = {
            "valid": valid,
            "invalid": len(rows) - valid,
            "failed": sum("error" in r for r in rows),
            **{field: sum(r.get(field) or 0 for r in rows) for field in COUNTERS},
            "metrics": _metrics(indexed),
            "valid_metrics": _metrics(valid_rows[key]),
        }
    valid_differences = {
        key: _metrics(valid_rows[x], valid_rows[y]) for key, (x, y) in CONTRASTS.items()
    }
    return {
        "summary": summary,
        "differences": {
            key: _metrics(all_rows[x], all_rows[y]) for key, (x, y) in CONTRASTS.items()
        },
        "valid_differences": valid_differences,
        "valid_wins": {
            key: _win_counts(valid_rows[x], valid_rows[y]) for key, (x, y) in CONTRASTS.items()
        },
        "live_benefit": _live_benefit(valid_differences),
    }


def batch(seeds=30, workers=4, people=500):
    if min(seeds, workers, people) < 1:
        raise ValueError("seeds, workers and people must be positive")
    inputs = input_digests()
    version = subprocess.check_output(["sumo", "--version"], text=True).splitlines()[0]
    jobs = [(k, seed, people) for seed in range(1, seeds + 1) for k in SCENARIOS]
    runs = {k: [] for k in SCENARIOS}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, (key, row) in enumerate(pool.map(_one, jobs), start=1):
            runs[key].append(row)
            if index % len(SCENARIOS) == 0:
                print(f"SUMO {index}/{len(jobs)}", flush=True)
    if inputs != input_digests():
        raise RuntimeError("Inputs changed during the experiment")
    return {
        "seeds": seeds,
        "people": people,
        "sumo_version": version,
        "inputs": inputs,
        "assumptions": {
            "seed_start": 1,
            "step_s": run.STEP,
            "policy_traffic_scale": SCENARIOS,
            "north_preference": NORTH_SHARE,
            "walk_estimate_s": WALK_S,
            "berths_per_side": BERTHS,
            "live_headway_s": live.HEADWAY,
            "live_people_per_cab": live.PEOPLE_PER_CAB,
            "insertion": "TraCI",
            "early_window_s": 900,
            "board_s": PARAMS["board_s"],
            "board_extra_s": PARAMS["board_extra_s"],
            "pool_window_s": PARAMS["pool_window_s"],
            "optin": PARAMS["optin"],
            "olympic_road_veh_per_h": PARAMS["bg_veh_per_h"],
            "station_proxy": PROFILE["source"],
            "road_station": run.TARGETS["station"],
            "notes": (
                "승차까지의 국소 모형으로 역 승차량에서 출발 분포를 추정한다. "
                "C는 기존 예약 기반 배정, C+(live)는 TraCI 관측을 반영한 배정이다. "
                "stress와 liveStress는 승객 수요를 고정하고 각각 C와 C+의 양축 일반 차량 유입을 1.5배로 높인다."
            ),
            "statistics": (
                "시드별 관측값의 평균과 양측 95% Student t 구간을 구한다. 30개 미만이면 구간을 생략한다. "
                "metrics와 differences는 무효 실행도 포함한 진단값이다. "
                "valid_metrics와 valid_differences는 유효한 관측만 집계한다. "
                "차이는 같은 시드에서 앞 정책의 관측값에서 뒤 정책의 관측값을 뺀다. "
                "valid_wins는 양쪽 모두 유효한 쌍 중 값이 작아진 횟수, 같았던 횟수, 커진 횟수를 구분한다."
            ),
            "live_benefit": (
                "기본 교통과 1.5배 교통 각각에서 C+와 C를 같은 시드로 비교한다. "
                "북측 배정 인원, 승객 대기 시간, 승차까지 걸린 시간 모두 유효한 쌍이 30개 이상이고 "
                "각 차이의 95% 신뢰구간 상한이 0보다 작아야 통과한다. B와의 비교는 별도로 보고한다."
            ),
        },
        **summarize(runs),
        "runs": runs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=30)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--people", type=int, default=500)
    parser.add_argument("--output", type=Path, default=Path("street/results.json"))
    args = parser.parse_args()
    result = batch(args.seeds, args.workers, args.people)
    data = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(data + "\n", encoding="utf-8")
    for key, s in result["summary"].items():
        print(key, "valid", s["valid"], "invalid", s["invalid"], "failed", s["failed"])
    if any(s["failed"] for s in result["summary"].values()):
        raise SystemExit("One or more runs failed. See the output for details.")


if __name__ == "__main__":
    main()
