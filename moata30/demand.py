"""Deterministic, offline input generation. Coordinates in CSV are WGS84."""

import csv
import json
import math
import random
from pathlib import Path


def _forward(center, azimuth, distance):
    """Vincenty direct solution on WGS84, returning (lat, lon) in degrees.

    https://www.ngs.noaa.gov/PUBS_LIB/inverse.pdf, equations 1–11.
    This keeps input generation independent of the SUMO/map environment.
    """
    a, f = 6378137.0, 1 / 298.257223563
    b = a * (1 - f)
    lat, lon = map(math.radians, center)
    bearing = math.radians(azimuth)
    sa, ca = math.sin(bearing), math.cos(bearing)
    u = math.atan((1 - f) * math.tan(lat))
    su, cu = math.sin(u), math.cos(u)
    sigma1 = math.atan2(math.tan(u), ca)
    sin_alpha = cu * sa
    cos2_alpha = 1 - sin_alpha**2
    v = cos2_alpha * (a**2 - b**2) / b**2
    big_a = 1 + v / 16384 * (4096 + v * (-768 + v * (320 - 175 * v)))
    big_b = v / 1024 * (256 + v * (-128 + v * (74 - 47 * v)))
    base = distance / (b * big_a)
    sigma = base
    for _ in range(12):
        s, c = math.sin(sigma), math.cos(sigma)
        m = math.cos(2 * sigma1 + sigma)
        delta = big_b * s * (m + big_b / 4 * (
            c * (2 * m**2 - 1) - big_b / 6 * m * (4 * s**2 - 3) * (4 * m**2 - 3)
        ))
        if abs(base + delta - sigma) < 1e-13:
            break
        sigma = base + delta
    else:
        raise ArithmeticError("WGS84 forward calculation did not converge")
    lat2 = math.atan2(su * c + cu * s * ca,
                      (1 - f) * math.hypot(sin_alpha, su * s - cu * c * ca))
    lam = math.atan2(s * sa, cu * c - su * s * ca)
    k = f / 16 * cos2_alpha * (4 + f * (4 - 3 * cos2_alpha))
    correction = (1 - k) * f * sin_alpha * (
        sigma + k * s * (m + k * c * (2 * m**2 - 1)))
    return math.degrees(lat2), math.degrees(lon + lam - correction)


def _sample(rng, cfg, low, high):
    # Uniform planar area in the annulus, projected along a WGS84 geodesic.
    distance = math.sqrt(rng.uniform(low**2, high**2))
    lat, lon = _forward(cfg["center"], rng.uniform(0, 360), distance)
    return {"lat": round(lat, 9), "lon": round(lon, 9)}


def _gate_batch(n, weights, rng):
    """Largest-remainder apportionment keeps the first 15 minutes exact."""
    total = sum(weights)
    if len(weights) != 3 or min(weights) < 0 or total <= 0:
        raise ValueError("gate_weights must contain three nonnegative weights")
    quotas = [n * w / total for w in weights]
    counts = [int(x) for x in quotas]
    order = sorted(range(3), key=lambda i: quotas[i] - counts[i], reverse=True)
    for i in order[:n - sum(counts)]:
        counts[i] += 1
    gates = [gate for gate, count in zip("ABC", counts) for _ in range(count)]
    rng.shuffle(gates)
    return gates


def _write_csv(path, rows, fields):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def generate(folder: Path, cfg: dict, seed: int, pattern: str, supply: str, level: str):
    """Generate one paired experiment. No policy enters the random streams."""
    def stream(name):
        return random.Random(f"moata/{seed}/{name}")

    counts = cfg["demand_counts"]
    bands = cfg["destinations"]
    low, high = cfg["taxi_range_m"]
    if not counts or min(counts) < 0 or cfg["demand_s"] < len(counts):
        raise ValueError("Invalid demand time buckets")
    if (any(not 0 <= lo < hi <= cfg["radius_m"] or n < 0 for lo, hi, n in bands)
            or not 0 <= low < high <= cfg["radius_m"]):
        raise ValueError("Invalid distance bands")
    if sum(n for _, _, n in bands) != sum(counts):
        raise ValueError("Destination count must equal request count")
    if not 0 <= cfg["local_fraction"] <= 1:
        raise ValueError("local_fraction must be in [0, 1]")
    if min(cfg["supplies"][supply], cfg["background_per_hour"][level],
           cfg["warmup_s"], cfg["tail_s"]) < 0:
        raise ValueError("Negative supply, traffic or duration")

    times, gates, dests = stream("times"), stream("gates"), stream("destinations")
    ranges = [(lo, hi) for lo, hi, n in bands for _ in range(n)]
    dests.shuffle(ranges)
    requests = []
    for i, count in enumerate(counts):
        start = cfg["warmup_s"] + i * cfg["demand_s"] // len(counts)
        end = cfg["warmup_s"] + (i + 1) * cfg["demand_s"] // len(counts)
        gate_ids = _gate_batch(count, cfg["gate_weights"][pattern], gates)
        for gate, when in zip(gate_ids, sorted(times.randrange(start, end) for _ in range(count))):
            suffix = f"{len(requests) + 1:04d}"
            lo, hi = ranges.pop()
            requests.append({
                "request_id": "req_" + suffix, "request_s": when, "gate": gate,
                "party_id": "party_" + suffix, "passenger_id": "p_" + suffix,
                "size": 1, "opted_in": 0, "low_m": lo, "high_m": hi,
                **_sample(dests, cfg, lo, hi),
            })

    fleet = stream("fleet")
    taxis = [{"taxi_id": f"tx_{i + 1:04d}", **_sample(fleet, cfg, low, high)}
             for i in range(cfg["supplies"][supply])]

    traffic = stream("traffic")
    duration = cfg["warmup_s"] + cfg["demand_s"] + cfg["tail_s"]
    background = []
    for start in range(0, duration, 3600):
        end = min(start + 3600, duration)
        count = round(cfg["background_per_hour"][level] * (end - start) / 3600)
        local = round(cfg["local_fraction"] * count)
        flags = [True] * local + [False] * (count - local)
        traffic.shuffle(flags)
        departures = sorted(traffic.randrange(start, end) for _ in range(count))
        for depart, flag in zip(departures, flags):
            background.append({
                "vehicle_id": f"bg_{len(background) + 1:05d}", "depart_s": depart,
                "local": flag, "route_seed": traffic.getrandbits(63),
            })

    folder.mkdir(parents=True, exist_ok=True)
    _write_csv(folder / "requests.csv", requests, [
        "request_id", "request_s", "gate", "party_id", "passenger_id",
        "size", "opted_in", "low_m", "high_m", "lat", "lon"])
    _write_csv(folder / "taxis.csv", taxis, ["taxi_id", "lat", "lon"])
    _write_csv(folder / "background.csv", background, [
        "vehicle_id", "depart_s", "local", "route_seed"])
    # GeoJSON uses longitude first and counterclockwise exterior rings.
    ring = [_forward(cfg["center"], -i / 2, cfg["radius_m"])[::-1] for i in range(720)]
    boundary = {
        "type": "Feature", "properties": {"radius_m": cfg["radius_m"]},
        "geometry": {"type": "Polygon", "coordinates": [ring + [ring[0]]]},
    }
    (folder / "radius30km.geojson").write_text(json.dumps(boundary) + "\n", encoding="utf-8")
    return requests, taxis, background
