"""시드 11 기준 실행을 원본 입력 그대로 별도 폴더에서 다시 주행하고 사건을 비교한다.

    moata30/.venv/bin/python -B -m moata30.forecast_lab.regression run      # 재주행 1회
    moata30/.venv/bin/python -B -m moata30.forecast_lab.regression compare FOLDER [FOLDER ...]

기존 runs/concert5는 읽기만 한다.
"""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
from uuid import uuid4

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "runs" / "forecast_lab"
REFERENCE = HERE.parent / "runs/concert5/20261224T085720_11_9baf4005"
FACTS = dict(
    requested=70, assigned=70, boarded=70, dropped=70, reused_trips=0,
    waiting={300: 0, 360: 11, 600: 41, 900: 51, 1200: 23},
    boarded_by_zone=dict(A=36, B=26, C=8),
)  # fmt: skip


def load_events(folder):
    with (Path(folder) / "events.jsonl").open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def facts(events):
    """Counts and end-of-second waiting calls, recomputed from the event ledger only."""
    count = Counter(e["event"] for e in events)
    first = {}
    for e in events:
        if e["event"] in ("requested", "boarded"):
            first.setdefault((e["event"], e["request_id"]), e["t"])

    def waiting(t):
        return sum(k == "requested" and at <= t for (k, _), at in first.items()) - sum(
            k == "boarded" and at <= t for (k, _), at in first.items()
        )

    taxis = Counter(e["taxi_id"] for e in events if e["event"] == "boarded")
    return dict(
        requested=count["requested"], assigned=count["assigned"], boarded=count["boarded"],
        dropped=count["dropped"], reused_trips=sum(n - 1 for n in taxis.values()),
        waiting={t: waiting(t) for t in FACTS["waiting"]},
        boarded_by_zone=dict(
            sorted(Counter(e["zone"] for e in events if e["event"] == "boarded").items())
        ),
    )  # fmt: skip


def events_sha(events):
    text = "\n".join(json.dumps(e, ensure_ascii=False, sort_keys=True) for e in events)
    return hashlib.sha256(text.encode()).hexdigest()


def run(reference=REFERENCE):
    from .. import concert, live

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    group = ROOT / "regression" / f"{stamp}_{uuid4().hex[:8]}"
    group.mkdir(parents=True)
    shutil.copytree(reference / "input", group / "input")
    inputs = live.read(reference / "strict/run.json")["inputs"]
    folder = concert.clone(group, "strict", inputs)  # refuses when a single byte differs
    code = live.child("simulate", folder, [])
    if code:
        raise RuntimeError(f"재주행 실패(종료 코드 {code})")
    return folder


def compare(folders, reference=REFERENCE):
    want = load_events(reference / "strict")
    rows = [dict(folder=str(reference / "strict"), sha256=events_sha(want), facts=facts(want))]
    for folder in folders:
        got = load_events(folder)
        rows.append(dict(folder=str(folder), sha256=events_sha(got), facts=facts(got)))
    for row in rows:
        row["matches_expected"] = row["facts"] == FACTS
        row["identical_events"] = row["sha256"] == rows[0]["sha256"]
    return rows


def main(argv=None):
    p = argparse.ArgumentParser(description="시드 11 회귀")
    p.add_argument("stage", choices=["run", "compare"])
    p.add_argument("folders", nargs="*", type=Path)
    args = p.parse_args(argv)
    folders = args.folders or [run()]
    rows = compare(folders)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0 if all(r["matches_expected"] and r["identical_events"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
