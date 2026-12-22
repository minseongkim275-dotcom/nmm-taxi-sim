"""Synthetic one-person requests and fixed, single-trip dispatch plans for Jamsil."""

import csv
import json
import math
import random
from pathlib import Path

from pyproj import Geod


WGS84 = Geod(ellps="WGS84")
SETTINGS = Path(__file__).with_name("settings.json")


def load_settings(path=SETTINGS):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def distance_m(settings, lon, lat):
    center = settings["center"]
    return WGS84.inv(center["lon"], center["lat"], lon, lat)[2]


def inside(settings, lon, lat):
    return distance_m(settings, lon, lat) <= settings["radius_m"] + 1e-6


def boundary(settings):
    center, radius = settings["center"], settings["radius_m"]
    # Negative azimuth steps give a counter-clockwise GeoJSON exterior ring.
    ring = [list(WGS84.fwd(center["lon"], center["lat"], -i / 2, radius)[:2]) for i in range(720)]
    ring.append(ring[0].copy())
    return {
        "type": "Feature",
        "properties": {"center": dict(center), "radius_m": radius},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }


def distance_band(settings, metres):
    """Half-open distance intervals, including the outer boundary of the final one."""
    for name, (lo, hi, _) in settings["distance_bands"].items():
        if lo <= metres < hi or (hi == settings["radius_m"] and hi <= metres <= hi + 1e-6):
            return name
    return None


def _point(settings, rng, lo, hi):
    # Uniform bearing and uniform squared radius give an area-weighted annulus.
    radius = math.sqrt(rng.uniform(lo * lo, hi * hi))
    center = settings["center"]
    lon, lat, _ = WGS84.fwd(center["lon"], center["lat"], rng.random() * 360, radius)
    return {"lon": lon, "lat": lat, "distance_m": radius}


def _write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def generate(settings, seed, pattern, supply, folder):
    """Write the common synthetic inputs. Times are seconds since simulation start."""
    if pattern not in settings["patterns"] or supply not in settings["supplies"]:
        raise ValueError("Unknown demand pattern or taxi supply")
    counts = settings["gate_counts"][pattern]
    bands = settings["distance_bands"]
    totals = [sum(q) for q in zip(*counts.values())]
    if (
        not totals
        or any(len(row) != len(totals) for row in counts.values())
        or sum(totals) != sum(b[2] for b in bands.values())
        or sum(totals) < 1
    ):
        raise ValueError("Inconsistent gate and distance-band counts")
    if settings["supplies"][supply] < 1 or settings["demand_s"] % len(totals):
        raise ValueError("Invalid supply or demand window")
    if any(not 0 <= lo < hi <= settings["radius_m"] for lo, hi, _ in bands.values()):
        raise ValueError("Destination range outside study area")

    # Changing the gate pattern or supply must leave times and destinations fixed.
    times, gates, destinations, positions = (
        random.Random(f"moata30-{stream}-{seed}")
        for stream in ("calls", "gates", "dropoffs", "taxis")
    )
    taxis = [
        {"taxi_id": f"taxi_{i:04d}", **_point(settings, positions, *settings["taxi_range_m"])}
        for i in range(settings["supplies"][supply])
    ]
    labels = [key for key, values in bands.items() for _ in range(values[2])]
    destinations.shuffle(labels)
    requests = []
    width = settings["demand_s"] // len(totals)
    for index, count in enumerate(totals):
        start = settings["warmup_s"] + width * index
        release = sorted(times.randrange(start, start + width) for _ in range(count))
        order = [gate for gate, row in counts.items() for _ in range(row[index])]
        gates.shuffle(order)
        for request_s, gate in zip(release, order):
            i = len(requests)
            band = labels[i]
            walks = {f"walk_{z}_s": settings["walk_s"][gate][z] for z in settings["curbs"]}
            requests.append(
                {
                    "request_id": f"req_{i:04d}",
                    "request_s": request_s,
                    "gate": gate,
                    **_point(settings, destinations, *bands[band][:2]),
                    "band": band,
                    "taxi_id": taxis[i]["taxi_id"] if i < len(taxis) else "",
                    **walks,
                }
            )

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    _write_csv(folder / "requests.csv", requests)
    _write_csv(folder / "taxis.csv", taxis)
    (folder / "radius30km.geojson").write_text(
        json.dumps(boundary(settings), separators=(",", ":"), allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return requests, taxis


def assign(settings, requests, taxis, policy, approach_s):
    """Reserve one berth per assigned call in chronological order, without rematching."""
    if policy not in ("nearest", "spread"):
        raise ValueError("Expected nearest or spread")
    taxi_ids = {t["taxi_id"] for t in taxis}
    paired = [r["taxi_id"] for r in requests if r["taxi_id"]]
    if (
        len(taxi_ids) != len(taxis)
        or len(paired) != len(set(paired))
        or not set(paired) <= taxi_ids
        or len({r["request_id"] for r in requests}) != len(requests)
    ):
        raise ValueError("Each request and preassigned taxi must be unique and known")
    tick, dwell = settings["dispatch_s"], settings["dwell_s"]
    free = {z: [0] * curb["slots"] for z, curb in settings["curbs"].items()}
    if tick <= 0 or dwell <= 0 or not all(free.values()):
        raise ValueError("Dispatch interval, dwell and berth counts must be positive")

    def next_tick(time):
        return math.ceil(time / tick) * tick

    plans = []
    for request in sorted(requests, key=lambda r: (r["request_s"], r["request_id"])):
        plan_s = next_tick(request["request_s"])
        taxi = request["taxi_id"]
        options = []
        for zone, slots in free.items():
            walk = request[f"walk_{zone}_s"]
            travel = approach_s.get(taxi, {}).get(zone) if taxi else None
            if (
                not 0 <= walk <= settings["max_walk_s"]
                or travel is None
                or not math.isfinite(travel)
                or travel < 0
            ):
                continue
            drive = math.ceil(travel)
            slot = min(range(len(slots)), key=slots.__getitem__)
            reserved = next_tick(max(plan_s + walk, plan_s + drive, slots[slot]))
            priority = (walk, reserved) if policy == "nearest" else (reserved, walk)
            options.append((priority, zone, slot, walk, drive, reserved))

        row = dict(request, policy=policy, plan_s=plan_s)
        if not options:
            row.update(
                status="unassigned",
                taxi_id="",
                zone=None,
                slot=None,
                walk_s=None,
                approach_s=None,
                depart_s=None,
                reserved_s=None,
                release_s=None,
            )
        else:
            _, zone, slot, walk, drive, reserved = min(options)
            free[zone][slot] = reserved + dwell
            row.update(
                status="assigned",
                zone=zone,
                slot=slot,
                walk_s=walk,
                approach_s=drive,
                depart_s=reserved - drive,
                reserved_s=reserved,
                release_s=reserved + dwell,
            )
        plans.append(row)
    return plans
