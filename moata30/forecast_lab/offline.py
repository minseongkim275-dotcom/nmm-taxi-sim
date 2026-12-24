"""SUMO 없이 쓰는 E 명령 모음.

    python3 -m moata_e_kit replay --inputs train --output predictions.jsonl
    python3 -m moata_e_kit replay --inputs train --model my_model:predict --output mine.jsonl
    python3 -m moata_e_kit score --labels train --predictions mine.jsonl --output scores.csv
"""

import argparse
import os
from pathlib import Path
import sys

from . import baseline, contract, evaluate, replay


def _replay(args):
    if args.model:
        sys.path.insert(0, os.getcwd())
    model = replay.load(args.model) if args.model else replay.baseline_model(args.inputs)
    rows = replay.run(args.inputs, model, args.output)
    print(f"예측 {len(rows)}행 → {args.output}")
    return 0


def _score(args):
    rows = evaluate.score(args.labels, replay.predictions(args.predictions))
    contract.write_csv(args.output, rows, evaluate.SCORES)
    for r in rows:
        if r["place"] == "ALL" and r["slice"] == "all":
            print(r["target"], f"{r['horizon_min']}분", "MAE", r["MAE"], "채점", r["n_scored"], "/", r["n_expected"])
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="moata_e_kit", description="모아타 E 단독 도구")
    commands = parser.add_subparsers(dest="command", required=True)
    baseline.options(commands.add_parser("predict", help="한 분의 01 기준선 예측"))
    p = commands.add_parser("replay", help="입력 폴더를 분 순서로 재생")
    p.add_argument("--inputs", type=Path, required=True)
    p.add_argument("--model", help="모듈:함수. 없으면 01 기준선")
    p.add_argument("--output", type=Path, required=True)
    p = commands.add_parser("score", help="정답과 비교")
    p.add_argument("--labels", type=Path, required=True)
    p.add_argument("--predictions", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    return dict(predict=baseline.command, replay=_replay, score=_score)[args.command](args)
