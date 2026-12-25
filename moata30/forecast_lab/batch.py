"""계획 → 주행 → 표 → 릴리스. 끝난 것은 해시로 확인해 건너뛰고, 실패는 새 시도에 남긴다.

    python -m moata30.forecast_lab.batch calibrate
    python -m moata30.forecast_lab.batch plan smoke
    python -m moata30.forecast_lab.batch run smoke [--workers 2] [--limit 1]
    python -m moata30.forecast_lab.batch status|estimate|compare|release smoke
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import gzip
from itertools import product
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace

from . import baseline, collisions, config, congestion, contract, dataset, evaluate, mapping, policies, quality, registry, split, world
from .contract import write_csv
from .ledger import LedgerError
from .registry import sha256
from .run import code_hashes, read, simulate, write

ATTEMPTS = 3
LARGE = 48
FREE_BYTES = 3 * 2**30
IDS = ("scenario_id", "run_id", "show_id")
SPLITS = ["family_id", "episode_id", *IDS, "split", "fold", "demand_group_id", "pair_id", "policy_id", "new_target_weight"]
REPO = Path(__file__).resolve().parents[2]


class Stop(RuntimeError):
    """Going on would only repeat the same failure."""


# 계획 ----------------------------------------------------------------------


def preset(name):
    if name == "smoke":
        rows = [
            ("base", {}),
            ("closure", dict(closures=[dict(zone_id="A", from_s=2100, until_s=2700)], exit_pattern="skewed")),
            ("sensor", dict(sensor_gaps=[dict(entrance_id="B-IN-1", from_s=2400, until_s=2520)],
                            report_gaps=[dict(zone_id="C", from_s=2100, until_s=2160)], late_report_share=0.1)),
            ("scarce", dict(taxis=25, exit_pattern="second_wave")),
            ("zero", dict(attendance=0, exit_pattern="dispersed")),
        ]  # fmt: skip
        families = [dict(family=n, cell="smoke", settings=s) for n, s in rows]
        return dict(name=name, purpose="연동 확인", master_seed=7000, draws=1, policies=["P1"], families=families)
    if name == "policy":
        families = [dict(family="base", cell="policy", settings=dict(taxis=40))]
        return dict(name=name, purpose="정책 짝비교 확인", master_seed=7500, draws=10, policies=["P0", "P1", "P2"], families=families)
    if name == "scale":
        families = [dict(family=f"{s}", cell="scale", settings=dict(traffic_scale=s)) for s in (0.35, 0.4, 0.45, 0.5, 0.55, 0.6)]
        return dict(name=name, purpose="배율 고르기", master_seed=7200, draws=4, same_seeds=True, policies=["P1"], families=families)
    if name == "pilot48":
        families = [
            dict(family=f"{p}-{n}-{s}", cell="pilot", settings=dict(exit_pattern=p, taxis=n, traffic_scale=s))
            for p in ("dispersed", "concentrated", "skewed") for n in (40, 80) for s in (0.35, 0.6)
        ]  # fmt: skip
        return dict(name=name, purpose="소규모 검증", master_seed=8000, draws=4, policies=["P1"], families=families)
    if name == "first480":
        families = []
        for k, (people, p) in enumerate(product((5000, 10000, 15000), config.PATTERNS)):
            for i in range(10):
                s = dict(attendance=people, exit_pattern=p, taxis=(40, 60, 80, 100, 120)[(i + 2 * k) % 5],
                         traffic_scale=(0.35, 0.5, 0.65)[(2 * i + k + k // 3) % 3],
                         actual_end_offset_s=(0, 300, 0, 600)[(i + 2 * k) % 4],
                         usage_rate=(0.01, 0.015, 0.025)[(i + k + i // 3) % 3])  # fmt: skip
                families.append(dict(family=f"{people}-{p}-{i}", cell=f"{people}-{p}", settings=s))
        return dict(name=name, purpose="첫 학습 묶음", master_seed=20000, draws=4, policies=["P1"], families=families)
    raise ValueError(f"모르는 묶음 {name}")


def plan(spec):
    """Every run of the batch with fixed ids, seeds and splits. Drives nothing."""
    families, jobs = [], []
    for order, f in enumerate(spec["families"]):
        family_id = "F-" + config.digest([spec["name"], f["family"]])[:10]
        families.append(dict(family_id=family_id, cell=f["cell"], order=order))
    where = split.assign(families)
    number = spec["master_seed"]
    for f, made in zip(spec["families"], families):
        for draw in range(spec["draws"]):
            seed, number = spec["master_seed"] + draw if spec.get("same_seeds") else number, number + 1
            if seed == 11:
                raise ValueError("시드 11은 보존 회귀에만 씁니다.")
            c = config.scenario(**f["settings"], seed=seed)
            key = config.digest([made["family_id"], draw, c])
            for policy in spec["policies"]:
                policies.make(policy, c)
                jobs.append(
                    dict(
                        family_id=made["family_id"], split=where[made["family_id"]], policy_id=policy, seed=seed,
                        world_id="W-" + key[:12], show_id="SH-" + config.digest(["show", key])[:10],
                        scenario_id="S-" + config.digest({k: v for k, v in c.items() if k != "seed"})[:10],
                        episode_id="E-" + config.digest(["episode", key])[:10],
                        run_id="R-" + config.digest(["run", key, policy])[:12], settings=f["settings"],
                    )
                )  # fmt: skip
    return dict(version=config.VERSION, spec=spec, jobs=jobs)


def create(root, spec):
    folder = config.output_root(root) / "batches" / spec["name"]
    value = json.loads(json.dumps(plan(spec)))
    if (folder / "plan.json").is_file():
        if read(folder / "plan.json") != value:
            raise ValueError(f"같은 이름의 다른 계획이 이미 있습니다. {folder}")
        return folder
    folder.mkdir(parents=True)
    names = ["run_id", "family_id", "split", "policy_id", "world_id", "show_id", "scenario_id", "episode_id", "seed"]
    write_csv(folder / "jobs.csv", value["jobs"], names)
    write(folder / "plan.json", value)
    return folder


# 주행 ----------------------------------------------------------------------


def finished(folder, run_id):
    """The completion record, only while every file still has its recorded hash."""
    path = folder / "runs" / run_id / "done.json"
    if not path.is_file():
        return None
    done = read(path)
    base = path.parent / done["attempt"]
    good = all((base / n).is_file() and sha256(base / n) == h for n, h in done["files"].items())
    return done if good else None


def _attempts(folder, run_id):
    found = sorted((folder / "runs" / run_id).glob("attempt-*"), key=lambda p: int(p.name.split("-")[1]))
    return [(p, read(p / "attempt.json") if (p / "attempt.json").is_file() else None) for p in found]


def _given_up(folder, run_id):
    results = [r for _, r in _attempts(folder, run_id) if r]
    failed = [r["kind"] for r in results if r["status"] == "failed"]
    return "RUN" in failed or failed.count("TRANSIENT") >= ATTEMPTS


def status(folder):
    result = dict(done=[], failed=[], pending=[])
    for job in read(folder / "plan.json")["jobs"]:
        name = job["run_id"]
        kind = "done" if finished(folder, name) else "failed" if _given_up(folder, name) else "pending"
        result[kind].append(name)
    return result


def _one(folder, job, work):
    while not _given_up(folder, job["run_id"]):
        if shutil.disk_usage(folder).free < FREE_BYTES:
            raise Stop("남은 저장 공간이 3GiB보다 적습니다.")
        tried = _attempts(folder, job["run_id"])
        attempt = folder / "runs" / job["run_id"] / f"attempt-{len(tried) + 1}"
        result = work(folder, job, attempt)
        attempt.mkdir(parents=True, exist_ok=True)
        write(attempt / "attempt.json", result)
        if result["status"] == "done":
            files = {p.relative_to(attempt).as_posix(): sha256(p) for p in sorted(attempt.rglob("*")) if p.is_file()}
            write(attempt.parent / "done.json", dict(result, attempt=attempt.name, files=files))
            return
        if result["kind"] == "FATAL":
            raise Stop(f"{job['run_id']} {result['error']}")


def execute(folder, *, job=None, limit=None, workers=1, allow_large=False, log=lambda text: None):
    """Drive what is not finished. job(folder, row, attempt) returns the attempt's result."""
    jobs = read(folder / "plan.json")["jobs"]
    if len(jobs) > LARGE and not allow_large:
        raise ValueError(f"{len(jobs)}회 계획입니다. 비용을 확인하고 --allow-large를 주세요.")
    left = [j for j in jobs if not finished(folder, j["run_id"]) and not _given_up(folder, j["run_id"])][:limit]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        waiting = {pool.submit(_one, folder, j, job or spawn): j["run_id"] for j in left}
        try:
            for k, future in enumerate(as_completed(waiting), 1):
                future.result()
                log(f"{k}/{len(left)} {waiting[future]}")
        except BaseException:
            for future in waiting:
                future.cancel()
            raise
    return status(folder)


def spawn(folder, job, attempt):
    """One run in its own process, so memory and crashes stay its own."""
    line = [sys.executable, "-B", "-m", __name__ if __name__ != "__main__" else "moata30.forecast_lab.batch",
            "_job", str(folder), job["run_id"], str(attempt)]  # fmt: skip
    attempt.mkdir(parents=True)
    with (attempt / "job.log").open("w", encoding="utf-8") as out:
        code = subprocess.run(line, stdout=out, stderr=subprocess.STDOUT, cwd=REPO).returncode
    if (attempt / "result.json").is_file():
        return read(attempt / "result.json")
    return dict(status="failed", kind="TRANSIENT", error=f"작업 프로세스 종료 코드 {code}")


def _world(folder, job, c, map_folder):
    target = folder / "worlds" / job["world_id"]
    if not (target / "inputs.json").is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".", dir=target.parent) as keep:
            world.prepare(Path(keep) / "w", c, map_folder)
            try:
                (Path(keep) / "w").rename(target)
            except OSError:
                if not (target / "inputs.json").is_file():
                    raise
    return target


def _drive(folder, run_id, attempt):
    job = next(j for j in read(folder / "plan.json")["jobs"] if j["run_id"] == run_id)
    c = config.scenario(**job["settings"], seed=job["seed"])
    map_folder = mapping.ensure(folder.parents[1])
    if not (map_folder / "free_flow.json").is_file():
        raise ValueError("평시 통과 초가 없습니다. 먼저 batch calibrate를 실행하세요.")
    source = _world(folder, job, c, map_folder)
    ids = {k: job[k] for k in (*IDS, "episode_id")}
    meta = simulate(attempt / "run", source, map_folder, ids, job["policy_id"], c, log=lambda t: print(t, flush=True))
    return job, summarize(attempt, source, map_folder, meta)


def events_of(folder):
    with gzip.open(Path(folder) / "events.jsonl.gz", "rt", encoding="utf-8") as source:
        return [json.loads(line) for line in source]


def write_tables(folder, tables):
    for name, rows in tables.items():
        write_csv(Path(folder) / name, rows, dataset.COLUMNS[name])


def summarize(attempt, source, map_folder, meta):
    """Tables, verdicts and scores of one finished drive."""
    events, c = events_of(attempt / "run"), meta["config"]
    free = read(map_folder / "free_flow.json")["entrances"]
    table = dataset.entrance_table(free, meta["net_sha256"], registry.MAPPING)
    folk = read(source / "world.json")
    hits = collisions.read(attempt / "run/collisions.xml", collisions.shapes(registry.NET), events, meta["end_s"], meta.get("settled_contacts", ()))
    cars = quality.background(attempt / "run/trips.xml.gz")
    run = SimpleNamespace(
        events=events, collisions=hits, passages=contract.read_csv(attempt / "run/passages.csv"), config=c, end_s=meta["end_s"],
        entrances=table, ids={k: meta[k] for k in IDS}, folk=folk,
    )  # fmt: skip
    tables = dataset.build(run)
    write_tables(attempt / "data", tables)
    write_csv(attempt / "data/entrances.csv", table, list(table[0]))
    write_csv(attempt / "data/collisions.csv", collisions.table(hits), collisions.COLUMNS)
    verdict = quality.judge(meta, events, hits, cars["cars"])
    plain = {n: [[r[k] for k in dataset.COLUMNS[n] if k not in IDS] for r in rows] for n, rows in tables.items()}
    normalized = config.digest([meta["physical_sha256"], meta["trips_sha256"], meta["passages_sha256"], plain])
    return dict(
        status="done", **verdict, background=dict(cars, standing_600s=meta.get("standing_600s")), normalized_sha256=normalized, pair_id=meta["pair_id"], wall_s=meta["wall_s"],
        demand_group_id=meta["demand_group_id"], memory_mb=meta["memory_mb"], coverage=dataset.coverage(tables),
        metrics=evaluate.dispatch(events, c, meta["end_s"], meta["metres"]),
    )  # fmt: skip


def _job(folder, run_id, attempt):
    try:
        result = _drive(folder, run_id, attempt)[1]
    except LedgerError as error:
        result = dict(status="failed", kind="RUN", error=f"LedgerError: {error}")
    except (ValueError, FileNotFoundError, PermissionError) as error:
        result = dict(status="failed", kind="FATAL", error=f"{type(error).__name__}: {error}")
    except Exception as error:
        lost = isinstance(error, ConnectionError) or "SUMO 연결 중단" in str(error)
        result = dict(status="failed", kind="TRANSIENT" if lost else "RUN", error=f"{type(error).__name__}: {error}"[:1500])
    write(attempt / "result.json", result)
    return 0 if result["status"] == "done" else 1


def calibrate(root):
    """Free-flow seconds of each scored entrance from one separate low-load drive."""
    map_folder = mapping.ensure(root)
    target = map_folder / "free_flow.json"
    if target.is_file():
        return read(target)
    change = dict(attendance=0, taxis=0, traffic_scale=0.25, background_vph=100, seed=5000)
    c = config.scenario(**change)
    work = Path(tempfile.mkdtemp(prefix="calibration_", dir=root))
    world.prepare(work / "world", c, map_folder)
    ids = dict(run_id="CALIBRATION", scenario_id="CALIBRATION", show_id="CALIBRATION", episode_id="CALIBRATION")
    simulate(work / "run", work / "world", map_folder, ids, "P0", c)
    rows, clock = contract.read_csv(work / "run/passages.csv"), contract.Clock(c["epoch_utc"])
    distance = registry.verify(registry.NET)["entrances"]
    found = {}
    for name, e in registry.ENTRANCES.items():
        times = [clock.sim(r["exited_at"]) - clock.sim(r["entered_at"]) for r in rows
                 if r["entrance_id"] == name and r["outcome"] == "COMPLETED"]  # fmt: skip
        if e["scored"] and len(times) < 30:
            raise ValueError(f"{name} 저부하 통과가 {len(times)}대라 평시 초를 정할 수 없습니다.")
        if e["scored"]:
            found[name] = dict(seconds=contract.median_seconds(times), n=len(times), distance_m=distance[name]["distance_m"],
                               source=f"SIM_LOW_LOAD scale={c['traffic_scale']} seed={c['seed']}")  # fmt: skip
    write(target, dict(entrances=found, settings=change, folder=work.name))
    return read(target)


# 릴리스 ---------------------------------------------------------------------


def demand(folder, row):
    return read(folder / "worlds" / row["world_id"] / "world.json")["calls"]


def _join(target, sources):
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="") as out:
        for k, path in enumerate(sources):
            with path.open(encoding="utf-8", newline="") as source:
                header = source.readline()
                if not k:
                    out.write(header)
                shutil.copyfileobj(source, out)


def release(folder):
    """Publish checked runs. The completion mark is written last, and never twice."""
    rows, excluded = [], []
    jobs = read(folder / "plan.json")["jobs"]
    for job in jobs:
        done = finished(folder, job["run_id"])
        if not done or not done.get("train_ok", done["physical_ok"]):
            issues = done.get("train_issues", done["issues"]) if done else ["FAILED" if _given_up(folder, job["run_id"]) else "NOT_RUN"]
            excluded.append(dict(run_id=job["run_id"], split=job["split"], policy_id=job["policy_id"], issues=issues,
                                 collisions=done["counts"]["collision"] if done else None))  # fmt: skip
            continue
        rows.append(dict(job, demand_group_id=done["demand_group_id"], pair_id=done["pair_id"], fold=None, collisions=done["counts"]["collision"],
                         data=folder / "runs" / job["run_id"] / done["attempt"] / "data", hash=done["normalized_sha256"]))  # fmt: skip
    if not rows:
        raise ValueError("내보낼 정상 실행이 없습니다.")
    groups = {r["demand_group_id"]: (r["split"], demand(folder, r)) for r in rows}
    problems = split.leaks(rows) + split.near_copies(groups)
    if problems:
        raise ValueError(f"분할 사이 누출: {problems[:3]}")
    code = code_hashes()
    release_id = "REL-" + config.digest([[r["run_id"], r["split"], r["hash"]] for r in rows] + [code])[:12]
    out = folder / "releases" / release_id
    if out.exists():
        raise ValueError(f"이미 있는 릴리스입니다. {out}")
    weight = split.weights(rows)
    for r in rows:
        r["new_target_weight"] = weight[r["run_id"]]
    temporary = Path(tempfile.mkdtemp(prefix=".", dir=_made(folder / "releases")))
    try:
        for name, sub in (("train", "train"), ("validation", "validation"), ("test", "evaluation_private")):
            _part(temporary / sub, [r for r in rows if r["split"] == name], name == "train")
        first = [r for r in rows if r["split"] == "train"][:1]
        _part(temporary / "example", first, True)
        baseline.copy_kit(temporary)
        write_csv(temporary / "splits.csv", rows, SPLITS)
        write(temporary / "schema.json", dataset.COLUMNS)
        (temporary / "README.md").write_text(README, encoding="utf-8")
        write(
            temporary / "manifest.json",
            dict(
                dataset_version=release_id, contract_version=contract.VERSION, generator_version=config.VERSION,
                source="SIMULATION", clock="UTC 초, 1분 구간 (t-60초, t]", map_version=registry.MAPPING,
                net_sha256=registry.NET_SHA256, code=code, schema_hash=config.digest(dataset.COLUMNS),
                policy_versions=sorted({r["policy_id"] for r in rows}), planned_runs=len(jobs), released_runs=len(rows),
                runs_by_split=dict(Counter(r["split"] for r in rows)), excluded_runs=excluded,
                collision_rule=collisions.ASSUMED, collisions={r["run_id"]: r["collisions"] for r in rows if r["collisions"]},
                note="수요·행동·공급은 가정값, 교통은 TOPIS 평균에 배율을 곱한 합성값. 현장 실측이 아님.",
            ),
        )  # fmt: skip
        files = []
        for p in sorted(temporary.rglob("*")):
            if p.is_file():
                lines = p.read_bytes().count(b"\n") - 1 if p.suffix == ".csv" else None
                files.append(dict(path=p.relative_to(temporary).as_posix(), bytes=p.stat().st_size, sha256=sha256(p), rows=lines))
        write_csv(temporary / "files.csv", files, ["path", "bytes", "sha256", "rows"])
        write(temporary / "COMPLETE.json", dict(release_id=release_id, files_sha256=sha256(temporary / "files.csv")))
        temporary.rename(out)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    return out


def _made(path):
    path.mkdir(parents=True, exist_ok=True)
    return path


def _part(target, rows, together):
    """Training keeps inputs, labels and the four compatible tables side by side."""
    if not rows:
        return
    names = list(dataset.COLUMNS) if together else [*dataset.INPUTS, *dataset.LABELS]
    for name in names:
        sub = "" if together or name in dataset.LABELS else "inputs"
        _join(target / sub / name, [r["data"] / name for r in rows])
    shutil.copyfile(rows[0]["data"] / "entrances.csv", _made(target / ("" if together else "inputs")) / "entrances.csv")


README = """# 모아타 E 학습 자료

전부 시뮬레이션 자료다. SUMO와 서버 없이 Python 표준 라이브러리만으로 읽고 채점한다.

- `train/` 입력, 정답(`labels/`), 정답 품질, 01 호환 CSV 4종
- `validation/inputs/` 입력만. 정답은 `validation/labels/`에 있고 모델 입력으로 쓰지 않는다.
- `evaluation_private/` 최종 시험. 평가자만 보관한다. 모델 개발자에게 넘기기 전에 이 폴더를 뺀다.
- `example/` 학습 실행 하나
- 빈칸은 미상이고 0이 아니다. 이유는 `input_quality.csv`, `label_quality.csv`에 있다.
- `splits.csv`는 조인과 가중용이다. ID, 분할, 가중치를 모델 입력으로 쓰지 않는다.

```
python3 -m moata_e_kit replay --inputs validation/inputs --output base.jsonl
python3 -m moata_e_kit replay --inputs validation/inputs --model my_model:predict --output mine.jsonl
python3 -m moata_e_kit score --labels validation --predictions mine.jsonl --output scores.csv
```

`predict(current, history, roads, as_of)`는 `be-forecast.v0.1`의 e_to_b 목록을 돌려준다.
"""


# 요약 ----------------------------------------------------------------------


def estimate(folder):
    done = [(j, finished(folder, j["run_id"])) for j in read(folder / "plan.json")["jobs"]]
    done = [(j, d) for j, d in done if d]
    if not done:
        raise ValueError("측정한 실행이 없습니다.")
    size = lambda path: sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    walls = [d["wall_s"] for _, d in done]
    sizes = [size(folder / "runs" / j["run_id"] / d["attempt"]) for j, d in done]
    worlds = [size(folder / "worlds" / w) for w in {j["world_id"] for j, _ in done}]
    mean = lambda v: sum(v) / len(v)
    per = mean(sizes), mean(worlds)
    return dict(
        measured_runs=len(done), wall_s=dict(mean=round(mean(walls), 1), max=max(walls)),
        run_mb=round(per[0] / 1e6, 1), world_mb=round(per[1] / 1e6, 1),
        memory_mb={
            k: max((d["memory_mb"][k] for _, d in done if d["memory_mb"][k] is not None), default=None) for k in ("python", "sumo")
        },
        projection={
            n: dict(hours_one_worker=round(n * mean(walls) / 3600, 1), gb=round((n * per[0] + 480 * per[1]) / 1e9, 1))
            for n in (480, 768, 1056)
        },
        note="준비·집계·재시도 시간 제외. 혼잡 조건이 섞이면 늘어난다.",
    )  # fmt: skip


def compare(folder):
    rows = []
    for j in read(folder / "plan.json")["jobs"]:
        done = finished(folder, j["run_id"])
        rows.append(dict(j, pair_id=j["world_id"], physical_ok=bool(done and done["physical_ok"]),
                         policy_ok=bool(done and done.get("policy_ok", done["physical_ok"])), metrics=done and done["metrics"],
                         issues=done and done["issues"]))  # fmt: skip
    names = ["unmatched_rate", "boarded_15m_rate", "limited_wait_s", "wait_p95_s", "empty_km_per_person"]
    ran = {r["policy_id"] for r in rows}
    result = dict(
        runs=[{k: r[k] for k in ("run_id", "family_id", "pair_id", "policy_id", "physical_ok", "policy_ok", "issues", "metrics")} for r in rows],
        differences={f"{a}-{b}": evaluate.pairs(rows, a, b, names) for a, b in (("P1", "P0"), ("P2", "P1")) if {a, b} <= ran},
        P3="미실행. 학습된 E 예측기가 없음.",
    )  # fmt: skip
    write(folder / "comparison.json", result)
    return result


def congest(folder):
    runs, scored = [], {n for n, e in registry.ENTRANCES.items() if e["scored"]}
    for j in read(folder / "plan.json")["jobs"]:
        done = finished(folder, j["run_id"])
        if done:
            good = done.get("train_ok", done["physical_ok"])
            data = folder / "runs" / j["run_id"] / done["attempt"] / "data"
            metres = {r["entrance_id"]: r["distance_m"] for r in contract.read_csv(data / "entrances.csv")}
            found, cars = congestion.check(contract.read_csv(data / "entrance_targets.csv"), metres, contract.read_csv(data / "label_quality.csv")), done.get("background")
            cars = cars or quality.background(data.parent / "run/trips.xml.gz")
            sites = read(folder / "worlds" / j["world_id"] / "traffic_plan.json")["sites"]
            counted = congestion.volumes(data.parent / "run/traffic.xml", sites)
            flows = cars["long_stop_rate"] <= congestion.LONG_STOP and counted["ok"]
            runs.append(dict(run_id=j["run_id"], seed=j["seed"], settings=j["settings"], train_ok=good, issues=done["issues"],
                             collisions=done["counts"]["collision"], near_collisions=done.get("near_collisions"), background=cars, volumes=counted, entrances=found,
                             ok=good and flows and set(found) == scored and all(e["ok"] for e in found.values())))  # fmt: skip
    return dict(limits=dict(congestion.LIMITS, least=congestion.LEAST, smooth_kmh=congestion.SMOOTH_KMH, jam_kmh=congestion.JAM_KMH, long_stop=congestion.LONG_STOP, geh=congestion.GEH, geh_share=congestion.GEH_SHARE), runs=runs,
                passed=sum(r["ok"] for r in runs))  # fmt: skip


def main(argv=None):
    parser = argparse.ArgumentParser(description="모아타 E 학습 자료 묶음")
    parser.add_argument("--root", type=Path, default=config.ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("calibrate")
    for name in ("plan", "run", "status", "estimate", "compare", "congest", "release"):
        p = commands.add_parser(name)
        p.add_argument("batch")
        if name == "plan":
            p.add_argument("--spec", type=Path, help="직접 쓴 계획 JSON. 없으면 준비된 묶음")
        if name == "run":
            p.add_argument("--workers", type=int, default=1)
            p.add_argument("--limit", type=int)
            p.add_argument("--allow-large", action="store_true")
    p = commands.add_parser("_job")
    p.add_argument("folder", type=Path)
    p.add_argument("run_id")
    p.add_argument("attempt", type=Path)
    a = parser.parse_args(argv)
    if a.command == "_job":
        return _job(a.folder, a.run_id, a.attempt)
    root = config.output_root(a.root)
    if a.command == "calibrate":
        result = calibrate(root)
    elif a.command == "plan":
        spec = read(a.spec) if a.spec else preset(a.batch)
        folder = create(root, spec)
        jobs = read(folder / "plan.json")["jobs"]
        result = dict(folder=str(folder), runs=len(jobs), splits=dict(Counter(j["split"] for j in jobs)))
    else:
        folder = root / "batches" / a.batch
        if a.command == "run":
            say = lambda text: print(text, flush=True)
            result = execute(folder, limit=a.limit, workers=a.workers, allow_large=a.allow_large, log=say)
        elif a.command == "release":
            result = str(release(folder))
        else:
            result = dict(status=status, estimate=estimate, compare=compare, congest=congest)[a.command](folder)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
