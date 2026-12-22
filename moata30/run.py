"""Prepare or run the paired fixed-dispatch scenarios from the Moata design."""

import argparse
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4

from .build_map import HERE, ensure_map, executable, fingerprint
from .demand import generate, boundary, load_settings
from .plans import Router, background, make_pair
from .roads import RoadGraph
from .scenario import write_scenario, simulate, comparison


def options(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--generate-only", action="store_true", help="Write both plans without launching SUMO"
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--pilot", action="store_true")
    mode.add_argument("--seed", type=int)
    p.add_argument("--pattern", choices=["uniform", "concentrated"], default="concentrated")
    p.add_argument("--supply", choices=["normal", "short"], default="normal")
    p.add_argument("--level", choices=["low", "normal", "high"], default="normal")
    p.add_argument("--settings", type=Path, default=HERE / "settings.json")
    p.add_argument("--rebuild-map", action="store_true")
    p.add_argument(
        "--export-web", action="store_true", help="Publish this pair to the local plan viewer"
    )
    args = p.parse_args(argv)
    if args.pilot and args.export_web:
        p.error("Choose one seed for the plan viewer")
    return args


def cases(s, args):
    if args.pilot:
        return [(seed, pattern) for seed in s["pilot_seeds"] for pattern in s["patterns"]]
    return [(s["seed"] if args.seed is None else args.seed, args.pattern)]


def folder_key(seed, pattern):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"{stamp}_{seed}_{pattern}_{uuid4().hex[:8]}"


def write_json(path, obj):
    path.write_text(
        json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8"
    )


def pack(path, obj):
    temporary = path.with_suffix(".tmp")
    with temporary.open("wb") as f:
        with gzip.GzipFile(filename="", fileobj=f, mode="wb", compresslevel=5, mtime=0) as out:
            out.write(
                json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
            )
    temporary.replace(path)


def compact(point):
    return [round(v, 1) for v in point]


def web_trip(graph, row):
    points = []

    def add(p):
        pos = compact(p)
        if not points or points[-1] != pos:
            points.append(pos)

    previous = None
    for edge in row["route"]:
        i = graph.index[edge]
        if previous is not None and graph.turn_shapes is not None:
            turn = graph.turn_shapes.get(previous * len(graph.roads) + i)
            if turn is None:
                raise ValueError(f"Missing turn to {edge}")
            for p in turn.split():
                add(map(float, p.split(",")[:2]))
        for p in graph.roads[i].shape:
            add(p)
        previous = i
    return dict(
        id=row["taxi_id"],
        request=row["request_id"],
        zone=row["zone"],
        gate=row["gate"],
        walk_s=row["walk_s"],
        requested=row["request_s"],
        depart=row["depart_s"],
        pickup=row["reserved_s"],
        distance_m=row["destination_m"],
        origin=points[0],
        destination=points[-1],
        path=points,
    )


def local_turns(graph, radius):
    """Show actual junction links on the detailed taxi approach map."""
    n = len(graph.roads)
    for i in graph.active:
        before = graph.roads[i]
        if graph.radius(before.shape[-1]) > radius:
            continue
        for j in graph.matrix.indices[graph.matrix.indptr[i] : graph.matrix.indptr[i + 1]]:
            after = graph.roads[j]
            shape = graph.turn_shapes.get(i * n + int(j))
            if not after.usable or not shape:
                continue
            line = [3, *compact(before.shape[-1])]
            for token in shape.split():
                pair = compact(map(float, token.split(",")[:2]))
                if line[-2:] != pair:
                    line.extend(pair)
            end = compact(after.shape[0])
            if end != line[-2:]:
                line.extend(end)
            if len(line) >= 5:
                yield line


def export(router, s, plans, meta, manifest):
    data = HERE / "data"
    data.mkdir(exist_ok=True)
    g = router.graph
    ring = boundary(s)["geometry"]["coordinates"][0]
    roads = []
    for i in g.active:
        r = g.roads[i]
        line = [r.rank]
        for p in r.shape:
            line.extend(compact(p))
        roads.append(line)
    roads.extend(local_turns(g, s["taxi_range_m"][1]))
    pack(
        data / "roads.json.gz",
        dict(
            center=compact(g.center),
            boundary=[compact(g.xy(*p)) for p in ring],
            roads=roads,
            edge_count=len(g.active),
            source="© OpenStreetMap contributors · Geofabrik",
            net_sha256=manifest["net_sha256"],
        ),
    )
    del roads
    policies = {
        k: [web_trip(g, r) for r in rows if r["status"] == "assigned"] for k, rows in plans.items()
    }
    pack(
        data / "plan.json.gz",
        dict(
            **meta,
            curbs=router.curbs,
            policies=policies,
            background=s["background_vph"][meta["level"]],
            net_sha256=manifest["net_sha256"],
        ),
    )
    write_json(
        data / "source.json", dict(**manifest, graph=g.summary, curbs=router.curbs, plan=meta)
    )


def run():
    args = options()
    s = load_settings(args.settings)
    if s["end_s"] != sum(s[k] for k in ("warmup_s", "demand_s", "drain_s")):
        raise ValueError("end_s must include warmup, request and drain periods")
    path, manifest = ensure_map(s, args.rebuild_map)
    print("Loading the directed road network", flush=True)
    graph = RoadGraph(path, s, geometry=args.export_web)
    print(graph.summary, flush=True)
    curbs = graph.curbs(s)
    print("Curbs", curbs, flush=True)
    router = Router(graph, curbs)
    inputs = HERE / "inputs"
    runs = HERE / "runs"
    sumo = executable("sumo")
    version = subprocess.check_output([sumo, "--version"], text=True).splitlines()[0]
    for seed, pattern in cases(s, args):
        key = folder_key(seed, pattern)
        common = dict(seed=seed, pattern=pattern, supply=args.supply, level=args.level)
        requests, taxis = generate(s, seed, pattern, args.supply, inputs)
        plans = make_pair(router, s, requests, taxis)
        traffic = background(graph, s, seed, args.level)
        paired = {}
        for policy, rows in plans.items():
            folder = runs / (key + "_" + policy)
            folder.mkdir(parents=True, exist_ok=False)
            for name in ("taxis.csv", "requests.csv", "radius30km.geojson"):
                shutil.copy2(inputs / name, folder / name)
            write_scenario(folder, s, seed, path, curbs, rows, traffic)
            files = {p.name: fingerprint(p) for p in sorted(folder.iterdir()) if p.is_file()}
            meta = dict(
                **common,
                run_id=folder.name,
                policy=policy,
                settings=s,
                network=manifest,
                graph=graph.summary,
                sumo=version,
                files=files,
                background_count=len(traffic),
                mode="fixed",
                stage="prepared",
            )
            write_json(folder / "run.json", meta)
            print(folder, flush=True)
            if not args.generate_only:
                paired[policy] = simulate(folder, sumo)
                write_json(folder / "run.json", dict(meta, stage="completed"))
        if paired:
            write_json(runs / (key + "_comparison.json"), comparison(**paired))
        if args.export_web:
            export(router, s, plans, common, manifest)


if __name__ == "__main__":
    run()
