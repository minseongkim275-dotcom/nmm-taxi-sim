"""Map hourly observations to stochastic departure times and multi-lane bridge approaches."""

from collections import defaultdict
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PERIOD = 150


def profiles():
    source = ROOT.parent / "seoul"
    sites = json.loads((source / "jamsil.json").read_bytes())["stations"]
    evening = json.loads((source / "evening.json").read_bytes())
    hours = {**evening["stations"], **evening["extra_stations"]}
    for code, directions in evening["extra_stations"].items():
        sites[code] = dict(
            evening["metadata"][code],
            targets={name: hour["22"]["mean"] for name, hour in directions.items()},
            holdout={name: None for name in directions},
        )
    return sites, hours


def modeled_rate(code, targets, direction):
    """D-39 has five through lanes both ways, but only an inbound count.

    Use balanced directional demand as a scenario, never as an observation.
    """
    if code == "D-39" and direction == "outbound" and targets[direction] is None:
        return targets["inbound"]
    return targets[direction]


def baseline(people, seed, start, end):
    data = json.loads((ROOT / "data/counts-before.json").read_bytes())
    if (people, seed, start, end) != tuple(data[k] for k in ("people", "seed", "start", "end")):
        return {}
    return data["counts"]


def arrivals(rate, duration, rng):
    """Stochastic rounding on a cumulative volume curve, times random within each interval."""
    if not math.isfinite(rate) or rate < 0 or duration <= 0:
        raise ValueError("Invalid traffic volume or period")
    phase = rng.random()
    result = []
    for start in range(0, duration, PERIOD):
        stop = min(duration, start + PERIOD)
        count = math.floor(stop * rate / 3600 + phase) - math.floor(start * rate / 3600 + phase)
        result.extend(sorted(rng.randrange(start * 100, stop * 100) / 100 for _ in range(count)))
    return result


def bridge_cores(records, rows):
    """Remember the through prefix before OD substitutions. Keep all downstream turns."""
    active = {r["edge"] for r in rows if r.get("station") in ("C-16", "C-18")}
    result = {}
    for v in records:
        if not active:
            break
        route = v.find("route").get("edges").split()
        for i, key in enumerate(route):
            if key in active:
                result[key] = tuple(route[: i + 1])
                active.remove(key)
    return result


def regulate(records, roads, cores, rng):
    """Model a shared merge allowance per screenline and 150s window.

    For a three-lane mainline with one-lane ramps sharing an outside lane,
    at most 1/(3+1) of departures use the ramp family. This is an assumption
    about the unobserved approach split, never a change to the detector counts.
    """

    def width(edge):
        return sum(lane.allows("passenger") for lane in roads[edge].getLanes())

    summary = {k: dict(total=0, via_ramp=0, rerouted=0) for k in cores}
    buckets = defaultdict(list)
    for car in records:
        route = car.find("route").get("edges").split()
        hits = [(i, e) for i, e in enumerate(route) if e in cores]
        if len(hits) != 1:
            continue
        i, edge = hits[0]
        before, core = route[:i], cores[edge]
        # Inspect entrances onto the original bridge approach, not unrelated
        # links earlier in a long trip. A link that feeds the first edge counts too.
        j = i - 1
        while j >= 0 and before[j] in core:
            j -= 1
        ramp = (
            (before[j], route[j + 1])
            if j >= 0 and roads[before[j]].getType().endswith("_link")
            else None
        )
        key = edge, int(float(car.get("depart")) // PERIOD)
        buckets[key].append((car, ramp, tuple(route[i + 1 :])))
    for (edge, _), batch in buckets.items():
        stats = summary[edge]
        stats["total"] += len(batch)
        ramps = [item for item in batch if item[1]]
        if not ramps:
            continue
        main = cores[edge]
        # Count successive merges onto the same outside lane only once.
        # Independently reachable lanes allow more traffic, bounded by feeder width.
        approaches = {ramp for _, ramp, _ in ramps}
        receiving = {
            link.getToLane().getIndex()
            for feeder, downstream in approaches
            for link in roads[feeder].getAllowedOutgoing("passenger")[roads[downstream]]
        }
        ramp_width = min(len(receiving), sum(width(k) for k in {r[0] for r in approaches}))
        budget = round(len(batch) * ramp_width / (width(main[0]) + ramp_width))
        rng.shuffle(ramps)
        stats["via_ramp"] += len(ramps)
        for car, _, tail in ramps[budget:]:
            if not set(main).isdisjoint(tail):
                continue
            car.find("route").set("edges", " ".join(main + tail))
            car.set("departSpeed", "max")
            stats["rerouted"] += 1
    return summary
