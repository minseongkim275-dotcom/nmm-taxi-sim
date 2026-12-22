"""Create paired Jamsil pickup runs. No simulator imports needed for --inputs-only."""
import argparse
import itertools
import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

from build_map import ensure_map, sha256
from demand import generate
from planner import match_pairs, write_background, write_plan, write_xml
from results import compare, summarize
from routing import Roads

ROOT = Path(__file__).resolve().parent
POLICIES = ("nearest", "spread")


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                    encoding="utf-8")


def configure(folder, cfg, seed, net):
    end = cfg["warmup_s"] + cfg["demand_s"] + cfg["tail_s"]
    groups = {
        "input": {"net-file": os.path.relpath(net, folder),
                  "route-files": "background.rou.xml,taxis.rou.xml",
                  "additional-files": "zones.add.xml"},
        "time": {"begin": 0, "end": end, "step-length": 1},
        "random_number": {"seed": seed},
        "output": {"stop-output": "stops.xml", "stop-output.write-unfinished": "true",
                   "tripinfo-output": "trips.xml", "tripinfo-output.write-unfinished": "true",
                   "tripinfo-output.write-undeparted": "true", "summary-output": "summary.xml"},
        "report": {"no-step-log": "true", "duration-log.statistics": "true", "log": "sumo.log"},
    }
    root = ET.Element("configuration")
    for group, options in groups.items():
        section = ET.SubElement(root, group)
        for opt, value in options.items():
            ET.SubElement(section, opt, value=str(value))
    write_xml(folder / "jamsil.sumocfg", root)


def execute(folder):
    print(f"SUMO  {folder.name}", flush=True)
    with (folder / "console.log").open("w", encoding="utf-8") as log:
        proc = subprocess.run(["sumo", "-c", "jamsil.sumocfg"], cwd=folder,
                              stdout=log, stderr=subprocess.STDOUT)
    if proc.returncode:
        raise RuntimeError(f"SUMO failed ({proc.returncode}), see {folder / 'console.log'}")


def prepare_pair(root, cfg, roads, net, meta, seed, pattern, supply, level):
    name = f"{pattern}_{supply}_{level}_{seed}"
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ_") + name
    inputs = root / "inputs"
    requests, taxis, traffic = generate(inputs, cfg, seed, pattern, supply, level)
    pairs = match_pairs(roads, cfg, requests, taxis)
    write_background(inputs / "background.rou.xml", roads, traffic)
    save(inputs / "curb_edges.json", roads.curbs)
    shared = ("background.rou.xml", "requests.csv", "taxis.csv", "background.csv",
              "radius30km.geojson", "curb_edges.json")
    hashes = {name: sha256(inputs / name) for name in shared}
    common = {**meta, "pair_id": run_id, "seed": seed, "pattern": pattern, "supply": supply,
              "level": level, "settings": cfg, "inputs_sha256": hashes}
    folders = {}
    for policy in POLICIES:
        folder = root / "runs" / f"{run_id}_{policy}"
        folder.mkdir(parents=True)
        for filename in shared:
            shutil.copyfile(inputs / filename, folder / filename)
        count = write_plan(folder, cfg, roads, pairs, policy)
        configure(folder, cfg, seed, net)
        save(folder / "run.json", {**common, "run_id": folder.name, "policy": policy})
        print(f"{folder.name}  {count}/{len(requests)} assigned", flush=True)
        folders[policy] = folder
    return folders, root / "runs" / f"{run_id}_comparison.json"


def run_pair(folders, output, cfg):
    metrics = {}
    for policy, folder in folders.items():
        start = time.perf_counter()
        execute(folder)
        metrics[policy] = summarize(folder, cfg)
        m = metrics[policy]
        print(f"{policy}  pickups {m['pickups']}  remaining {m['remaining']}  "
              f"p95 {m['p95_request_to_exit_s']}s  arrivals {m['arrivals']}  "
              f"teleports {m['teleports']}  ({time.perf_counter() - start:.1f}s)", flush=True)
    result = {"runs": {key: d.name for key, d in folders.items()}, **metrics,
              "spread_minus_nearest": compare(**metrics)}
    save(output, result)
    print(f"Results: {output}", flush=True)
    return result


def scenarios(args, cfg):
    if args.pilot:
        return list(itertools.product(cfg["pilot_seeds"], ("concentrated", "uniform")))
    return [(args.seed if args.seed is not None else cfg["pilot_seeds"][0],
             args.pattern or "concentrated")]


def main():
    cfg = json.loads((ROOT / "settings.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", action="store_true", help="all pilot seeds and both gate patterns")
    parser.add_argument("--seed", type=int)
    parser.add_argument("--pattern", choices=cfg["gate_weights"])
    parser.add_argument("--level", choices=cfg["background_per_hour"], default="normal")
    parser.add_argument("--supply", choices=cfg["supplies"], default="normal")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--generate-only", action="store_true", help="build the network and SUMO plans")
    group.add_argument("--inputs-only", action="store_true", help="offline synthetic CSVs and GeoJSON")
    args = parser.parse_args()
    if args.pilot and (args.seed is not None or args.pattern or args.inputs_only):
        parser.error("--pilot already specifies seeds and patterns, use --generate-only for plans")
    if (cfg["warmup_s"] + cfg["demand_s"] + cfg["tail_s"]) % 60:
        parser.error("duration must end on a full minute")
    jobs = scenarios(args, cfg)
    if args.inputs_only:
        seed, pattern = jobs[0]
        rows = generate(ROOT / "inputs", cfg, seed, pattern, args.supply, args.level)
        print("requests, taxis, background:", *(len(x) for x in rows))
        return
    net = ensure_map(ROOT, cfg)
    meta = {
        "map": json.loads((ROOT / "map" / "source.json").read_text(encoding="utf-8")),
        "sumo": subprocess.check_output(["sumo", "--version"], text=True).splitlines()[0],
        "code_sha256": {p.name: sha256(p) for p in sorted(ROOT.glob("*.py")) if not p.name.startswith("test_")},
    }
    print("Building passenger route trees...", flush=True)
    roads = Roads(net, cfg)
    print("Curbs:", roads.curbs, flush=True)
    prepared = [prepare_pair(ROOT, cfg, roads, net, meta, seed, pattern, args.supply, args.level)
                for seed, pattern in jobs]
    del roads  # free route trees before loading SUMO
    if not args.generate_only:
        for folders, output in prepared:
            run_pair(folders, output, cfg)


if __name__ == "__main__":
    main()
