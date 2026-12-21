"""Summarize one SUMO corridor run. Units: seconds, km/h, vehicles/hour.

Trip means cover completed journeys; counts show censored observations separately.
See https://sumo.dlr.de/docs/Simulation/Output/TripInfo.html for stage semantics.
"""

import json
import math
import re
from pathlib import Path
from statistics import fmean
from xml.etree import ElementTree as ET

DATA = json.loads((Path(__file__).resolve().parents[1] / "seoul/targets.json").read_bytes())
HOUR = 22


def _mean(values):
    return fmean(values) if values else None


def _p95(values):
    return sorted(values)[math.ceil(0.95 * len(values)) - 1] if values else None


def _geh(model, observed):
    if model is None:
        return None
    return math.sqrt(2 * (model - observed) ** 2 / (model + observed)) if model + observed else 0


def _detectors(detector):
    """Count full E1 crossings on all lanes during 22:00–23:00 KST only."""
    result = {}
    for direction in ("inbound", "outbound"):
        lanes = {}
        for row in detector.findall("interval"):
            lane = row.attrib["id"]
            if not lane.startswith(direction + "_"):
                continue
            if float(row.attrib["begin"]) != 0 or float(row.attrib["end"]) != 3600:
                continue
            count = int(row.attrib["nVehContrib"])
            if lane in lanes or count < 0:
                raise ValueError(f"Bad E1 interval {lane}")
            lanes[lane] = count
        value = sum(lanes.values()) if lanes else None
        target = DATA["targets"][direction][HOUR]
        held = DATA["holdout"][direction][HOUR]
        error = value - held if lanes else None
        result[direction] = value
        result[direction + "_geh"] = _geh(value, target)
        result[direction + "_holdout_geh"] = _geh(value, held)
        result[direction + "_holdout_error"] = error
        result[direction + "_holdout_error_pct"] = 100 * error / held if held and lanes else None
    return result


def _vehicles(trips):
    entries = trips.findall("tripinfo")
    departed = [v for v in entries if float(v.attrib["depart"]) >= 0]
    complete = [v for v in departed if float(v.attrib["arrival"]) >= 0 and not v.get("vaporized")]
    delays = [float(v.attrib["departDelay"]) for v in departed]
    travel = sum(float(v.attrib["duration"]) - float(v.attrib["stopTime"]) for v in complete)
    distance = sum(float(v.attrib["routeLength"]) for v in complete)
    return {
        "departed": len(departed),
        "arrived": len(complete),
        "unfinished": len(departed) - len(complete),
        "not_departed": len(entries) - len(departed),
        "delayed_departures": sum(delay > 0 for delay in delays),
        "depart_delay_s": _mean(delays),
        "depart_delay_gt_1s": sum(delay > 1 for delay in delays),
        "waiting_s": _mean([float(v.attrib["waitingTime"]) for v in complete]),
        "time_loss_s": _mean(
            [float(v.attrib["timeLoss"]) for v in complete if "timeLoss" in v.attrib]
        ),
        "speed_kmh": 3.6 * distance / travel if travel > 0 else None,
    }


def _persons(trips):
    persons = trips.findall("personinfo")
    walks, losses, waits, stops, pickups = [], [], [], [], []
    arrived = 0
    for person in persons:
        if not len(person) or any(float(stage.get("arrival", "-1")) < 0 for stage in person):
            continue
        arrived += 1
        walk = person.findall("walk")
        if walk:
            walks.append(
                sum(
                    float(s.attrib["duration"])
                    if "duration" in s.attrib
                    else float(s.attrib["arrival"]) - float(s.attrib["depart"])
                    for s in walk
                )
            )
            if all("timeLoss" in s.attrib for s in walk):
                losses.append(sum(float(s.attrib["timeLoss"]) for s in walk))
        rides = person.findall("ride")
        if rides:
            waits.append(sum(float(s.attrib["waitingTime"]) for s in rides))
            pickups.append(float(rides[0].attrib["depart"]) - float(person.attrib["depart"]))
        if person.find("stop") is not None:
            stops.append(sum(float(s.attrib["duration"]) for s in person.findall("stop")))
    return {
        "persons": len(persons),
        "persons_arrived": arrived,
        "walk_s": _mean(walks),
        "walk_loss_s": _mean(losses),
        "person_wait_s": _mean(waits),
        "person_stop_s": _mean(stops),
        "walk_p95_s": _p95(walks),
        "person_wait_p95_s": _p95(waits),
        "pickup_s": _mean(pickups),
        "pickup_p95_s": _p95(pickups),
        "pickup_max_s": max(pickups, default=None),
    }


def _queues(path, trips):
    """Count people from first walk arrival up to taxi departure, including loading.

    Each corridor passenger has one pickup. An ongoing wait contributes to the
    peak through the cutoff. A wait is complete as soon as the taxi departs,
    even if its destination is still ahead.
    """
    routes, stops = path / "routes.xml", path / "stops.xml"
    by_person, by_taxi = {}, {}
    if routes.exists():
        for person in ET.parse(routes).findall("person"):
            walk = person.find("walk")
            if walk is not None:
                by_person[person.get("id")] = walk.get("busStop")
    if stops.exists():
        by_taxi = {s.get("id"): s.get("busStop") for s in ET.parse(stops).findall("stopinfo")}

    waits = {"N": [], "S": []}
    mapped = True
    events = []
    for person in trips.findall("personinfo"):
        walk, ride = person.find("walk"), person.find("ride")
        if walk is None or float(walk.get("arrival", "-1")) < 0:
            continue
        side = by_person.get(person.get("id"))
        if ride is None and side not in waits:
            continue
        if ride is not None:
            side = by_taxi.get(ride.get("vehicle")) or side
        start = float(walk.attrib["arrival"])
        end = float(ride.get("depart", "-1")) if ride is not None else -1
        if side not in waits:
            mapped = False
        elif end >= start:
            waits[side].append(end - start)
        if end < 0 or end > start:
            events.append((start, 1, side))
            if end >= 0:
                events.append((end, -1, side))

    # Half-open intervals: release departures before adding same-step arrivals.
    current = {"N": 0, "S": 0}
    peaks = current.copy()
    total = peak = 0
    for _, delta, side in sorted(events, key=lambda e: e[:2]):
        total += delta
        peak = max(peak, total)
        if side in current:
            current[side] += delta
            peaks[side] = max(peaks[side], current[side])
    return {
        "peak_waiters": peak,
        "peak_north_waiters": peaks["N"] if mapped else None,
        "peak_south_waiters": peaks["S"] if mapped else None,
        "north_wait_s": _mean(waits["N"]) if mapped else None,
        "south_wait_s": _mean(waits["S"]) if mapped else None,
    }


def _lanes(path):
    """Summed vehicle-seconds per minute, not an instantaneous queue length."""
    waiting, occupancy = [], []
    if path.exists():
        for interval in ET.parse(path).findall("interval"):
            elapsed = float(interval.attrib["end"]) - float(interval.attrib["begin"])
            if elapsed != 60:
                continue
            lanes = interval.findall("edge/lane")
            if lanes and all("waitingTime" in lane.attrib for lane in lanes):
                waiting.append(sum(float(lane.attrib["waitingTime"]) for lane in lanes) / elapsed)
            occupancy.extend(
                float(lane.attrib["occupancy"]) for lane in lanes if "occupancy" in lane.attrib
            )
    return {
        "peak_minute_waiting": max(waiting, default=None),
        "peak_lane_occupancy_pct": max(occupancy, default=None),
    }


def _conflicts(path):
    """Keep warning-line counts separate. A crossing can appear in both outputs.

    https://sumo.dlr.de/docs/Simulation/Output/Collisions.html
    https://sumo.dlr.de/docs/Simulation/Safety.html
    """
    collisions = ET.parse(path / "collision.xml").findall("collision")
    pedestrian_types = {"sharedLane", "crossing", "walkingarea", "junctionPedestrian"}
    log = path / "messages.log"
    people = vehicles = None
    if log.exists():
        messages = log.read_text(encoding="utf-8")
        people = len(
            re.findall(
                r"^Warning: Collision of person '[^'\n]+' and person '", messages, re.MULTILINE
            )
        )
        vehicles = len(
            re.findall(
                r"^Warning: Vehicle '[^'\n]+' collision with person '", messages, re.MULTILINE
            )
        )
    return {
        "collisions": len(collisions),
        "vehicle_person_collisions": sum(c.get("type") in pedestrian_types for c in collisions),
        "person_collision_warnings": people,
        "vehicle_person_warnings": vehicles,
    }


def analyze(directory):
    """Use the final counters when available. Summary samples can miss the final minute."""
    path = Path(directory)
    summary = ET.parse(path / "summary.xml").findall("step")
    trips = ET.parse(path / "trips.xml")
    detector = ET.parse(path / "detector.xml")
    stats = path / "statistics.xml"
    final = ET.parse(stats) if stats.exists() else ET.Element("statistics")

    def count(tag, attribute, fallback=None):
        item = final.find(tag)
        return (
            int(item.attrib[attribute])
            if item is not None and attribute in item.attrib
            else fallback
        )

    last = summary[-1].attrib
    end = final.find("performance")
    metrics = {
        "end_s": float(end.attrib["end"])
        if end is not None
        else max(
            [float(last["time"])] + [float(i.attrib["end"]) for i in detector.findall("interval")]
        ),
        "summary_end_s": float(last["time"]),
        "peak_running": max(int(r.attrib["running"]) for r in summary),
        "peak_halting": max(int(r.attrib["halting"]) for r in summary),
        "teleports": count("teleports", "total", int(last["teleports"])),
        "jam_teleports": count("teleports", "jam"),
        "person_teleports": count("personTeleports", "total"),
        "emergency_stops": count("safety", "emergencyStops"),
        "person_jams": count("persons", "jammed"),
        **_vehicles(trips),
        **_persons(trips),
        **_queues(path, trips),
        **_detectors(detector),
        **_lanes(path / "lanes.xml"),
        **_conflicts(path),
    }
    if any(isinstance(v, float) and not math.isfinite(v) for v in metrics.values()):
        raise ValueError("Nonfinite SUMO metric")
    return metrics
