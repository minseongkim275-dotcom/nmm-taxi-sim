"""Post-process the fixed one-request/one-taxi experiment without TraCI."""
import csv
import json
import math
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path


def _write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _percentile(values, fraction):
    """Nearest rank. No observed exits means undefined wait, not zero wait."""
    if not values:
        return None
    return sorted(values)[math.ceil(fraction * len(values)) - 1]


def _read_taxis(path, tag, ids):
    found = {}
    for e in ET.parse(path).iter(tag):
        key = e.attrib["id"]
        if key not in ids:
            continue
        if key in found:
            raise ValueError(f"Multiple {tag} records for single-use taxi {key}")
        found[key] = e.attrib
    return found


def _time(record, name, end):
    t = float(record.get(name, -1))
    return t if 0 <= t < end else None


def _minutes(folder, cfg, end, events, reservations):
    # All time windows are [begin, end). State is sampled just before end.
    zones = cfg["zones"]
    queues = {}
    for e in ET.parse(folder / "queue.xml").iter("interval"):
        if not e.get("id", "").startswith("in_"):
            continue
        z = e.get("id")[3:]
        t = float(e.attrib["end"])
        if z in zones and t > float(e.attrib["begin"]):
            queues[t, z] = {
                "max_jam_m": float(e.attrib["maxJamLengthInMeters"]),
                "max_jam_vehicles": float(e.attrib["maxJamLengthInVehicles"]),
            }

    idx = 0
    pending, walking, waiting, occupied = (Counter() for _ in range(4))
    rows = {}
    for t in range(60, end + 1, 60):
        new, exits = Counter(), Counter()
        while idx < len(events) and events[idx]["time_s"] < t:
            event = events[idx]
            idx += 1
            z, gate, kind = event["zone"], event["gate"], event["event"]
            if kind == "request":
                new[gate] += 1
                pending[gate] += 1
            elif kind == "assigned":
                pending[gate] -= 1
                walking[z] += 1
            elif kind == "walk_arrival":
                walking[z] -= 1
                waiting[z] += 1
            elif kind == "stop_start":
                occupied[z] += 1
            elif kind == "curb_exit":
                occupied[z] -= 1
                waiting[z] -= 1
                exits[z] += 1
        for z in zones:
            rows[t, z] = {
                "time_s": t, "zone": z, "new_requests_at_gate": new[z],
                "pending_at_gate": pending[z], "walking": walking[z],
                "waiting_at_zone": waiting[z], "pickups": exits[z],
                "unboarded": pending[z] + walking[z] + waiting[z],
                "reserved": sum(start < t <= finish for start, finish in reservations[z]),
                # SUMO only writes stopinfo at stop end. This retrospective
                # lower bound omits stops still open at the run cutoff.
                "occupied_lower_bound": occupied[z],
                **queues.get((t, z), {"max_jam_m": None, "max_jam_vehicles": None}),
            }
    _write_csv(folder / "zones_1min.csv", list(rows.values()))
    # Preserve pairing when CSVs from several runs are concatenated.
    # Seed and run ID are split/join keys, not model features.
    metadata = folder / "run.json"
    run = json.loads(metadata.read_text(encoding="utf-8")) if metadata.exists() else {}
    keys = {k: run.get(k) for k in ("seed", "policy", "pattern")}
    keys["run_id"] = run.get("run_id", folder.name)
    forecast = []
    for (t, z), row in rows.items():
        if t <= cfg["warmup_s"]:
            continue
        # Exclude retrospective occupancy. Missing labels are blank in CSV.
        features = {**keys, **row}
        del features["occupied_lower_bound"]
        for h in (5, 10):
            features[f"target_{h}min"] = rows.get((t + h * 60, z), {}).get("unboarded")
        forecast.append(features)
    if forecast:
        _write_csv(folder / "forecast.csv", forecast)
    return rows


def summarize(run_dir: Path, cfg: dict) -> dict:
    """One passenger per request. A completed stop is the pickup proxy."""
    end = cfg["warmup_s"] + cfg["demand_s"] + cfg["tail_s"]
    with (run_dir / "assignments.csv").open(encoding="utf-8", newline="") as f:
        requests = list(csv.DictReader(f))
    if not requests or len({r["request_id"] for r in requests}) != len(requests):
        raise ValueError("Missing or duplicate requests in assignments.csv")
    assigned = [r for r in requests if r["status"] == "assigned"]
    ids = {r["taxi_id"] for r in assigned}
    if "" in ids or len(ids) != len(assigned):
        raise ValueError("Missing or duplicate assigned taxi")
    stops = _read_taxis(run_dir / "stops.xml", "stopinfo", ids)
    trips = _read_taxis(run_dir / "trips.xml", "tripinfo", ids)
    steps = ET.parse(run_dir / "summary.xml").findall("step")
    # The scenario samples every second. A clean early stop must not turn
    # unobserved future minutes into training labels.
    if not steps or float(steps[-1].attrib["time"]) < end - 1:
        raise ValueError("SUMO stopped before the configured end of the experiment")
    reservations = {z: [] for z in cfg["zones"]}
    events, waits, curb_waits, delays, walks, exits = [], [], [], [], [], []
    arrivals = not_inserted = 0
    for r in requests:
        gate, zone = r["gate"], r["zone"]
        req, vid = float(r["request_s"]), r["taxi_id"]
        if gate not in reservations or not 0 <= req < end:
            raise ValueError(f"Invalid gate or request time for {r['request_id']}")

        def emit(t, kind):
            if t is not None and t < end:
                events.append(dict(time_s=t, event=kind, request_id=r["request_id"],
                                   gate=gate, zone="" if kind == "request" else zone,
                                   taxi_id="" if kind == "request" else vid))

        emit(req, "request")
        if r["status"] == "unassigned":
            continue
        if r["status"] != "assigned" or zone not in reservations:
            raise ValueError(f"Invalid assignment for {r['request_id']}")
        plan, walk, reserve = map(float, (r["plan_s"], r["walk_arrival_s"], r["reserved_s"]))
        if not req <= plan <= walk <= reserve:
            raise ValueError(f"Invalid plan times for {vid}")
        emit(plan, "assigned")
        emit(walk, "walk_arrival")
        walks.append(float(r["walk_s"]))
        reservations[zone].append((reserve, reserve + cfg["service_s"]))
        trip, stop = trips.get(vid, {}), stops.get(vid, {})
        depart = _time(trip, "depart", end)
        if depart is None:
            not_inserted += 1
        else:
            emit(depart, "depart")
            delays.append(float(trip.get("departDelay", depart - float(r["depart_s"]))))
        start, leave = _time(stop, "started", end), _time(stop, "ended", end)
        if stop.get("parkingArea", zone) != zone:
            raise ValueError(f"Unexpected parking area for {vid}")
        emit(start, "stop_start")
        if leave is None:
            continue
        if start is None or leave < max(start, walk):
            raise ValueError(f"Invalid stop times for {vid}")
        emit(leave, "curb_exit")
        exits.append(leave)
        waits.append(leave - req)
        curb_waits.append(leave - walk)
        arrival = _time(trip, "arrival", end)
        if (arrival is not None and arrival >= leave
                and trip.get("vaporized", "").lower() in ("", "false", "0")):
            emit(arrival, "arrival")
            arrivals += 1

    events.sort(key=lambda e: e["time_s"])
    _write_csv(run_dir / "events.csv", events)
    rows = _minutes(run_dir, cfg, end, events, reservations)
    peak = {}
    for zone in cfg["zones"]:
        measurements = [row["max_jam_m"] for (t, z), row in rows.items()
                        if z == zone and row["max_jam_m"] is not None]
        peak[zone] = max(measurements, default=None)
    metrics = {
        "requests": len(requests), "assigned": len(ids), "unassigned": len(requests) - len(ids),
        "pickups": len(exits), "remaining": len(requests) - len(exits),
        "unboarded_ratio": (len(requests) - len(exits)) / len(requests),
        "arrivals": arrivals, "unfinished": len(ids) - arrivals,
        "not_inserted": not_inserted, "p95_depart_delay_s": _percentile(delays, .95),
        "p50_request_to_exit_s": _percentile(waits, .50),
        "p95_request_to_exit_s": _percentile(waits, .95),
        "p95_walk_s": _percentile(walks, .95),
        "p95_walk_arrival_to_exit_s": _percentile(curb_waits, .95),
        "teleports": int(steps[-1].attrib["teleports"]),  # cumulative, including background
        "max_jam_m": max((x for x in peak.values() if x is not None), default=None),
        "max_jam_by_zone_m": peak,
    }
    for minutes in (5, 10, 30):
        cutoff = cfg["warmup_s"] + minutes * 60
        metrics[f"pickups_{minutes}min"] = sum(t < cutoff for t in exits) if cutoff <= end else None
    (run_dir / "metrics.json").write_text(
        json.dumps(metrics, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return metrics


def compare(nearest: dict, spread: dict) -> dict:
    """Signed spread minus nearest. Undefined percentiles have no delta."""
    if nearest.get("requests") != spread.get("requests"):
        raise ValueError("Cannot compare different request counts")

    def delta(a, b):
        if isinstance(a, dict):
            return {key: delta(value, b[key]) for key, value in a.items()}
        if a is None or b is None:
            return None
        return round(b - a, 9)

    return delta(nearest, spread)
