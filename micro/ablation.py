"""Paired C+ sensor ablations at baseline traffic. Run python3 -m micro.ablation."""

import argparse
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from hashlib import sha256
from pathlib import Path

from . import batch
from .run import ROOT, STEP

SCENARIOS = {arm: (arm, 1.0) for arm in ("history", "queue", "live")}
CONTRASTS = {
    "liveHistory": ("live", "history"),
    "liveQueue": ("live", "queue"),
    "queueHistory": ("queue", "history"),
}
FIELDS = (
    "pickup_s",
    "peak_north_waiters",
    "walk_s",
    "north_people",
    "time_loss_s",
    "person_wait_s",
)


def input_digests():
    source = "micro/ablation.py"
    return {
        **batch.input_digests(),
        source: sha256((ROOT / source).read_bytes()).hexdigest(),
    }


def summarize(runs):
    """Use the same validity checks and paired intervals as the main experiment."""
    valid, summary = {}, {}
    for arm in SCENARIOS:
        rows = runs[arm]
        if len({r["seed"] for r in rows}) != len(rows):
            raise ValueError(f"Duplicate seed in {arm}")
        valid[arm] = {r["seed"]: r for r in rows if r["valid"]}
        summary[arm] = {
            "valid": len(valid[arm]),
            "invalid": len(rows) - len(valid[arm]),
            "failed": sum("error" in r for r in rows),
            "valid_metrics": {
                f: batch.interval(batch._values(valid[arm], None, f)) for f in FIELDS
            },
        }
    differences, wins = {}, {}
    for key, (left, right) in CONTRASTS.items():
        differences[key], wins[key] = {}, {}
        for field in FIELDS:
            values = batch._values(valid[left], valid[right], field)
            differences[key][field] = batch.interval(values)
            wins[key][field] = {
                "n": len(values),
                "wins": sum(v < 0 for v in values),
                "ties": sum(v == 0 for v in values),
                "losses": sum(v > 0 for v in values),
            }
    return {"summary": summary, "valid_differences": differences, "valid_wins": wins}


def study(seeds=30, workers=3, people=500):
    """Rerun every policy independently, including live, with matched seeds."""
    if min(seeds, workers, people) < 1:
        raise ValueError("seeds, workers and people must be positive")
    inputs = input_digests()
    version = subprocess.check_output(["sumo", "--version"], text=True).splitlines()[0]
    jobs = [(a, s, people) for s in range(1, seeds + 1) for a in SCENARIOS]
    runs = {arm: [] for arm in SCENARIOS}
    one = partial(batch._one, scenarios=SCENARIOS)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, (arm, row) in enumerate(pool.map(one, jobs), 1):
            runs[arm].append(row)
            if i % len(SCENARIOS) == 0:
                print(f"SUMO {i}/{len(jobs)}", flush=True)
    if inputs != input_digests():
        raise RuntimeError("Simulation inputs changed during the study")
    return {
        "seeds": seeds,
        "people": people,
        "sumo_version": version,
        "inputs": inputs,
        "assumptions": {
            "seed_start": 1,
            "step_s": STEP,
            "policy_traffic_scale": SCENARIOS,
            "contrasts": CONTRASTS,
            "notes": (
                "기본 교통에서 C+ 배정식을 고정하고 관측 범위를 바꿔 각 조건을 처음부터 모의한다. "
                "history는 이전 배정 이력, queue는 이력과 승차장 관측, live는 여기에 접근로 속도까지 사용한다. "
                "같은 시드에서 승객 요청과 합승 조합을 맞추고 배정 이후 교통과 대기열은 조건별로 달라진다."
            ),
            "statistics": (
                "차이는 같은 시드에서 앞 조건 값에서 뒤 조건 값을 뺀다. "
                "두 조건 모두 유효하고 해당 지표가 있는 쌍만 집계한다. "
                "wins, ties, losses는 각각 감소, 동일, 증가한 시드 수다. "
                f"양측 95% Student t 구간은 관측이 {batch.MIN_PAIRS}개 이상일 때만 제시한다."
            ),
        },
        **summarize(runs),
        "runs": runs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=30)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--people", type=int, default=500)
    parser.add_argument("--output", type=Path, default=Path("street/ablation.json"))
    args = parser.parse_args()
    report = study(args.seeds, args.workers, args.people)
    content = json.dumps(
        report, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(content + "\n", encoding="utf-8")
    for arm, row in report["summary"].items():
        print(
            arm,
            "valid",
            row["valid"],
            "invalid",
            row["invalid"],
            "failed",
            row["failed"],
        )
    if any(row["failed"] for row in report["summary"].values()):
        raise SystemExit("SUMO job failed. Inspect the per-seed output for details.")


if __name__ == "__main__":
    main()
