"""한 세계와 한 정책의 주행 한 번. 결과는 새 시도 폴더에만 쓴다."""

import gzip
import json
import os
from pathlib import Path
import platform
import shutil
import sys
import time

try:
    import resource
except ImportError:
    resource = None

from . import baseline, config, contract, mapping, minutes, policies, quality, registry, session, world
from .control import LabController, physical
from .ledger import Ledger

CODE = sorted(p.name for p in Path(__file__).resolve().parent.glob("*.py"))
SIM_CODE = ("live_session.py", "live_control.py", "live_traffic.py", "live_motion.py", "dispatch.py",
            "trip_safety.py", "plans.py", "roads.py", "live.py", "demand.py", "concert.py")  # fmt: skip


def code_hashes():
    here = Path(__file__).resolve().parent
    return {**{n: registry.sha256(here / n) for n in CODE}, **{f"../{n}": registry.sha256(here.parent / n) for n in SIM_CODE}}


def write(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def baseline_predictor(entrances):
    def predict(current, history, roads, as_of):
        return baseline.predict(current, history, [], as_of, entrances=entrances, observations=roads)

    return predict


def simulate(folder, world_folder, map_folder, ids, policy_name, c, *, model=None, verify=False, until=None, log=None):
    """ids: run_id, scenario_id, show_id, episode_id. c: full settings of this run."""
    from ..dispatch import RoutePlan
    from .. import live

    folder, world_folder, map_folder = (Path(p).resolve() for p in (folder, world_folder, map_folder))
    inputs = read(world_folder / "inputs.json")
    for name, digest in inputs["files"].items():
        if registry.sha256(world_folder / name) != digest:
            raise ValueError(f"공통 입력이 바뀌었습니다. {name}")
    roads = read(map_folder / "map.json")
    if registry.sha256(registry.NET) != roads["registry"]["net_sha256"]:
        raise ValueError("도로망이 지도 산출물과 다릅니다.")
    policy = policies.make(policy_name, c, model)
    folder.mkdir(parents=True, exist_ok=False)
    for name in session.ADDITIONAL:
        shutil.copyfile(world_folder / name, folder / name)
    folk = read(world_folder / "world.json")
    plan = RoutePlan.load(map_folder, live.read(map_folder / "curb_edges.json"))
    clock = contract.Clock(c["epoch_utc"])
    end_s = until or c["end_s"]
    scored = [dict(e, entrance_id=n) for n, e in registry.ENTRANCES.items() if e["scored"]]
    free_flow = read(map_folder / "free_flow.json") if (map_folder / "free_flow.json").is_file() else {}
    entrances = [
        dict(zone_id=e["zone_id"], entrance_id=e["entrance_id"], free_flow_seconds=free_flow["entrances"][e["entrance_id"]]["seconds"])
        for e in scored
    ] if free_flow else []  # fmt: skip
    started, cpu = time.time(), time.monotonic()
    meta = dict(
        ids, policy=policy_name, policy_name=policy.name, stage="running", pair_id=inputs["pair_id"],
        demand_group_id=inputs["demand_group_id"], world_sha256=inputs["sha256"], map_key=map_folder.name,
        net_sha256=roads["registry"]["net_sha256"], config=c, config_origin=config.origins(c),
        seeds=inputs["seeds"], counts=inputs["counts"], traffic=inputs["traffic"],
        adapters=dict(policies.SOURCES, B=policy.name), started_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        environment=_environment(), code=code_hashes(), free_flow=free_flow.get("entrances"),
    )  # fmt: skip
    write(folder / "run.json", meta)
    try:
        with gzip.open(folder / "events.jsonl.gz", "wt", encoding="utf-8", compresslevel=5) as events:
            book = Ledger(ids["run_id"], ids["episode_id"], ids["show_id"], clock, registry.BAYS, events.write)
            with session.open_session(
                folder, registry.NET, world_folder / "routes.rou.xml.gz", inputs["seeds"]["sumo"], end_s,
                [x["taxi_id"] for x in folk["taxis"]], roads["observed"], verify, c["junction_blocker_s"], c["reroute_period_s"],
            ) as sim:  # fmt: skip

                def observe(t):
                    return quality.road_rows(sim.passages, entrances, clock, t, c["sensor_gaps"], ids)

                control = LabController(
                    c, plan, folk, roads, sim, book, pair_id=inputs["pair_id"], paths=mapping.Paths(plan),
                    policy=policy, clock=clock, observe_roads=observe if entrances else None,
                    predictor=model or baseline_predictor(entrances),
                )  # fmt: skip
                t = 0
                while t < end_s:
                    obs = sim.step()
                    if obs.time != t + 1:
                        raise RuntimeError(f"SUMO 시각이 {t}초 다음에 {obs.time}초입니다.")
                    t = obs.time
                    control.step(obs)
                    if log and t % 600 == 0:
                        a = book.accounts
                        log(f"{t}/{end_s}초 접수 {len(a.calls)} 탑승 {a.endings['boarded']}명 경과 {time.monotonic() - cpu:.0f}초")
                passages, offset, settled, standing = sim.passages, sim.raw_offset, sim.settled, sim.standing()
    except BaseException as error:
        write(folder / "run.json", dict(meta, stage="failed", error=f"{type(error).__name__}: {error}"[:1500]))
        raise
    contract.write_csv(folder / "passages.csv", passages.table(clock), PASSAGES)
    with gzip.open(folder / "published.jsonl.gz", "wt", encoding="utf-8") as out:
        for at, rows, seen in control.published:
            out.write(contract.dumps(dict(t=at, zones=rows, entrances=seen)) + "\n")
    if policy.recommends:
        with gzip.open(folder / "predictions.jsonl.gz", "wt", encoding="utf-8") as out:
            for row in control.predictions:
                out.write(contract.dumps(row) + "\n")
    (folder / "traffic.add.xml").unlink()
    meta.update(
        stage="simulated", end_s=t, planned_end_s=c["end_s"], wall_s=round(time.monotonic() - cpu, 1),
        memory_mb=_memory(), exit_only=passages.exit_only, raw_offset_s=offset, settled_contacts=settled, standing_600s=standing, mismatches=control.mismatches,
        metres={k: round(sum(x.metres[k] for x in control.taxis.values()), 1) for k in ("approach", "occupied", "returning", "staging")},
        physical_sha256=config.digest(physical(book.events)), trips_sha256=trips_digest(folder / "trips.xml.gz"),
        passages_sha256=registry.sha256(folder / "passages.csv"),
        forecast_log=control.cache.log if policy.recommends else None,
        balance_errors=minutes.balance_errors(book.events, clock, registry.BAYS, t),
    )  # fmt: skip
    files = {p.name: registry.sha256(p) for p in sorted(folder.iterdir()) if p.name != "run.json"}
    write(folder / "run.json", dict(meta, files=files))
    return read(folder / "run.json")


PASSAGES = [
    "zone_id", "entrance_id", "vehicle_id", "traversal_no", "entered_at", "exited_at", "closed_at", "outcome",
    "entered_raw_s", "exited_raw_s",
]  # fmt: skip


def trips_digest(path):
    """Every vehicle's own journey, without the time stamps and paths in SUMO's header."""
    import hashlib

    digest = hashlib.sha256()
    with gzip.open(path, "rt", encoding="utf-8") as source:
        for line in source:
            if "<tripinfo " in line:
                digest.update(line.strip().encode())
    return digest.hexdigest()


def _memory():
    if resource is None:
        return dict(python=None, sumo=None)
    unit = 1e6 if sys.platform == "darwin" else 1e3
    return dict(
        python=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / unit),
        sumo=round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / unit),
    )


def _environment():
    from importlib.metadata import version

    return dict(
        python=platform.python_version(), os=platform.platform(), cpu_count=os.cpu_count(),
        sumo=version("eclipse-sumo"), traci=version("traci"), numpy=version("numpy"), scipy=version("scipy"),
    )  # fmt: skip
