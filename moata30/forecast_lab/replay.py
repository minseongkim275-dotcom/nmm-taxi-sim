"""입력 전용 폴더를 분 순서로 다시 읽는다. 정답 파일은 열지 않는다. 표준 라이브러리만 쓴다."""

import hashlib
import importlib
import json
from pathlib import Path

from . import baseline, contract

FIRST = "0" * 64


def steps(folder):
    """Yield (as_of, current b_to_e, zone history, road history) per run and minute."""
    folder = Path(folder)
    runs = {}
    for name, slot in (("zone_inputs.csv", 0), ("entrance_inputs.csv", 1)):
        for row in contract.read_csv(folder / name):
            if any(k.startswith("y_") for k in row):
                raise ValueError(f"입력에 정답 열이 있습니다. {name}")
            runs.setdefault(row["run_id"], ([], []))[slot].append(row)
    for _, (zones, roads) in sorted(runs.items()):
        for as_of in sorted({r["bucket_at"] for r in zones}):
            known = [r for r in zones if r["bucket_at"] <= as_of and r["waiting_people"] is not None]
            current = [r for r in known if r["bucket_at"] == as_of]
            if current:
                yield as_of, contract.b_to_e(current), known, [r for r in roads if r["bucket_at"] <= as_of]


def baseline_model(folder):
    entrances = contract.read_csv(Path(folder) / "entrances.csv")

    def predict(current, history, roads, as_of):
        return baseline.predict(current, history, [], as_of, entrances=entrances, observations=roads)

    return predict


def load(text):
    """"package.module:function" of an E model with the same four arguments."""
    module, _, name = text.partition(":")
    return getattr(importlib.import_module(module), name or "predict")


def run(folder, predict, output=None):
    """Predictions in time order. Each line of output seals everything before it."""
    result, before = [], FIRST
    out = open(output, "w", encoding="utf-8") if output else None
    try:
        for as_of, current, history, roads in steps(folder):
            rows = predict(current, history, roads, as_of)
            if rows:
                problem = contract.problem_e_to_b(rows)
                if problem:
                    raise ValueError(f"{as_of} 예측 형식 오류: {problem}")
                if any(r["as_of"] != as_of for r in rows):
                    raise ValueError(f"{as_of} 예측의 기준 시각이 다릅니다.")
            result += rows
            if out:
                text = contract.dumps(rows)
                before = hashlib.sha256((before + text).encode()).hexdigest()
                out.write(contract.dumps(dict(as_of=as_of, rows=rows, seal=before)) + "\n")
    finally:
        if out:
            out.close()
    return result


def sealed(path):
    before = FIRST
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            return False
        before = hashlib.sha256((before + contract.dumps(row["rows"])).encode()).hexdigest()
        if before != row["seal"]:
            return False
    return True


def predictions(path):
    if not sealed(path):
        raise ValueError("예측 파일의 봉인이 맞지 않습니다.")
    return [r for line in Path(path).read_text(encoding="utf-8").splitlines() for r in json.loads(line)["rows"]]
