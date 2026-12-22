"""Prebook curb space for the same request/taxi pairs under both policies."""
import csv
import math
import random
from xml.etree import ElementTree as ET


def write_csv(path, fields, records):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fields.split(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


def match_pairs(roads, cfg, requests, taxis):
    """The same origin and destination edges feed both policies."""
    pairs = []
    for idx, req in enumerate(requests):
        dest = roads.match(req["lat"], req["lon"], req["low_m"], req["high_m"], "dest")
        taxi = taxis[idx] if idx < len(taxis) else None
        origin = roads.match(taxi["lat"], taxi["lon"], *cfg["taxi_range_m"], "taxi") if taxi else None
        pairs.append((req, taxi, origin, dest))
    return pairs


def plan(roads, cfg, pairs, policy):
    if policy not in ("nearest", "spread"):
        raise ValueError(policy)
    step, service = cfg["plan_step_s"], cfg["service_s"]
    if step <= 0 or service <= 0 or any(z["slots"] < 1 for z in cfg["zones"].values()):
        raise ValueError("Invalid time step, service time or capacity")
    slots = {z: [0] * spec["slots"] for z, spec in cfg["zones"].items()}
    rows, decisions, paths = [], [], {}
    for req, taxi, src, dest in pairs:
        gate = req["gate"]
        now = math.ceil(req["request_s"] / step) * step
        row = {k: req[k] for k in ("request_id", "request_s", "gate")}
        row.update(status="unassigned", reason="no_taxi", to_edge=dest)
        rows.append(row)
        if not taxi:
            continue
        candidates = []
        for z, curb in roads.curbs.items():
            walk = round(cfg["walk_minutes"][gate][z] * 60)
            entry = dict(request_id=req["request_id"], plan_s=now, zone=z, walk_s=walk,
                         taxi_id=taxi["taxi_id"], reason="walk_limit")
            decisions.append(entry)
            if not 0 <= walk <= cfg["walk_limit_s"]:
                continue
            edges, eta = roads.leg(src, curb["edge"])
            approach = math.ceil(eta)
            slot = min(range(len(slots[z])), key=slots[z].__getitem__)
            free = slots[z][slot]
            reserve = max(now + walk, now + approach, free)
            entry.update(free_s=free, approach_s=approach, reserved_s=reserve, slot=slot,
                         reason="lower_priority")
            # Keep walk-first and earliest-service-first tie breaks deterministic.
            key = (walk, reserve, z) if policy == "nearest" else (reserve, walk, z)
            candidates.append((key, entry, edges))
        if not candidates:
            row["reason"] = "walk_limit"
            continue
        _, choice, inbound = min(candidates, key=lambda x: x[0])
        choice["reason"] = "selected"
        reserve, z = choice["reserved_s"], choice["zone"]
        slots[z][choice["slot"]] = reserve + service
        curb = roads.curbs[z]["edge"]
        outbound, _ = roads.leg(curb, dest)
        vid = taxi["taxi_id"]
        if vid in paths:
            raise ValueError(f"Taxi already allocated: {vid}")
        paths[vid] = inbound + outbound[1:]
        row.update(choice, status="assigned", from_edge=src, curb_edge=curb,
                   walk_arrival_s=now + choice["walk_s"], depart_s=reserve - choice["approach_s"])
    return rows, decisions, paths


def write_xml(path, root):
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def add_vehicle(root, vid, depart, path):
    vehicle = ET.SubElement(root, "vehicle", id=vid, depart=str(depart), departLane="best")
    ET.SubElement(vehicle, "route", edges=" ".join(path))
    return vehicle


def write_background(path, roads, traffic):
    routes = ET.Element("routes")
    for car in traffic:
        edges = roads.background(random.Random(car["route_seed"]), car["local"])
        add_vehicle(routes, car["vehicle_id"], car["depart_s"], edges)
    write_xml(path, routes)


def write_plan(folder, cfg, roads, pairs, policy):
    rows, decisions, paths = plan(roads, cfg, pairs, policy)
    write_csv(folder / "assignments.csv",
              "request_id request_s gate status reason taxi_id zone plan_s walk_s walk_arrival_s "
              "approach_s free_s reserved_s depart_s slot from_edge to_edge curb_edge", rows)
    write_csv(folder / "decisions.csv",
              "request_id plan_s taxi_id zone walk_s approach_s free_s reserved_s slot reason", decisions)
    routes = ET.Element("routes")
    assigned = [r for r in rows if r["status"] == "assigned"]
    for row in sorted(assigned, key=lambda x: (x["depart_s"], x["taxi_id"])):
        car = add_vehicle(routes, row["taxi_id"], row["depart_s"], paths[row["taxi_id"]])
        # Late vehicles must still serve the full dwell. Early ones cannot
        # depart before the planned pickup and the passenger's walking ETA.
        ET.SubElement(car, "stop", parkingArea=row["zone"], duration=str(cfg["service_s"]),
                      until=str(row["reserved_s"] + cfg["service_s"]))
    write_xml(folder / "taxis.rou.xml", routes)
    additional = ET.Element("additional")
    for z, curb in roads.curbs.items():
        ET.SubElement(additional, "parkingArea", id=z, lane=curb["lane"],
                      startPos=str(curb["start"]), endPos=str(curb["end"]),
                      roadsideCapacity=str(cfg["zones"][z]["slots"]), onRoad="false")
        ET.SubElement(additional, "laneAreaDetector", id="in_" + z, lane=curb["lane"],
                      pos="1", endPos=str(curb["end"]), period="60", file="queue.xml")
    write_xml(folder / "zones.add.xml", additional)
    return len(assigned)
