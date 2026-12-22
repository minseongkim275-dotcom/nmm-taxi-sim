"""Write and evaluate one fixed-plan SUMO run. No live dispatch or pedestrian simulation."""

import csv
import json
import math
import os
import subprocess
from hashlib import sha256
from pathlib import Path
from statistics import fmean
from xml.etree import ElementTree as ET


def _json(path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


def _xml(path, root):
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def _zones(settings, curbs):
    root = ET.Element("additional")
    if not curbs or curbs.keys() != settings["curbs"].keys():
        raise ValueError("승차장 설정과 연결된 차로 목록이 다릅니다.")
    for zone, curb in curbs.items():
        slots = settings["curbs"][zone]["slots"]
        if not 0 <= curb["start"] < curb["end"] <= curb["length"] or slots < 1:
            raise ValueError(f"승차장 구간 또는 칸 수 오류 {zone}")
        ET.SubElement(
            root,
            "parkingArea",
            id=zone,
            lane=curb["lane"],
            startPos=str(curb["start"]),
            endPos=str(curb["end"]),
            roadsideCapacity=str(slots),
            onRoad="false",
        )
        # Include the approach and curb frontage, stopping at the downstream end.
        # Vehicles parked off the roadway do not occupy this detector.
        ET.SubElement(
            root,
            "laneAreaDetector",
            id=zone,
            lane=curb["lane"],
            pos="0",
            length=str(curb["end"]),
            period=str(settings["interval_s"]),
            file="queue.xml",
        )
    return root


def _routes(settings, curbs, assignments, background):
    root = ET.Element("routes")
    # All routes were checked for passenger access, including the scheduled taxis.
    ET.SubElement(root, "vType", id="taxi", vClass="passenger", color="255,185,0")
    ET.SubElement(root, "vType", id="background", vClass="passenger")
    cars = {}

    def add(name, kind, depart, edges):
        if not name or name in cars or not edges or isinstance(edges, str):
            raise ValueError(f"차량 ID 중복 또는 경로 누락 {name}")
        if not math.isfinite(depart) or depart < 0:
            raise ValueError(f"차량 출발 시간 오류 {name}")
        vehicle = ET.Element(
            "vehicle", id=name, type=kind, depart=str(depart), departLane="best", departSpeed="max"
        )
        ET.SubElement(vehicle, "route", edges=" ".join(edges))
        cars[name] = vehicle
        return vehicle

    for row in background:
        add(row["id"], "background", row["depart"], row["route"])
    for row in assignments:
        if row["status"] == "unassigned":
            continue
        route, zone = row["route"], row["zone"]
        if (
            row["status"] != "assigned"
            or zone not in curbs
            or curbs[zone]["edge"] not in route
            or route[0] != row["origin_edge"]
            or route[-1] != row["destination_edge"]
        ):
            raise ValueError(f"호출과 운행 경로 불일치 {row['request_id']}")
        taxi = add(row["taxi_id"], "taxi", row["depart_s"], route)
        # The slot index is a planning reservation. SUMO allocates the actual
        # space. Early vehicles wait until release; late vehicles still dwell.
        ET.SubElement(
            taxi,
            "stop",
            parkingArea=zone,
            parking="true",
            duration=str(settings["dwell_s"]),
            until=str(row["release_s"]),
        )
    root.extend(sorted(cars.values(), key=lambda car: float(car.attrib["depart"])))
    return root


def write_scenario(folder, settings, seed, net_path, curbs, assignments, background):
    """Persist the complete per-policy inputs, retaining unassigned requests in the CSV."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if len({r["request_id"] for r in assignments}) != len(assignments):
        raise ValueError("호출 ID 중복")
    if len({r["policy"] for r in assignments}) != 1:
        raise ValueError("한 실행에는 하나의 정책이 필요합니다.")
    zones = _zones(settings, curbs)
    routes = _routes(settings, curbs, assignments, background)
    fields = dict.fromkeys(k for row in assignments for k in row if k != "route")
    fields.update({"origin_edge": None, "destination_edge": None})
    with (folder / "assignments.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(fields), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(assignments)
    _json(folder / "curb_edges.json", curbs)
    _xml(folder / "zones.add.xml", zones)
    _xml(folder / "routes.rou.xml", routes)
    sections = {
        "input": {
            "net-file": os.path.relpath(net_path, folder),
            "route-files": "routes.rou.xml",
            "additional-files": "zones.add.xml",
        },
        "time": {"begin": 0, "end": settings["end_s"], "step-length": settings["step_s"]},
        "output": {
            "stop-output": "stops.xml",
            "stop-output.write-unfinished": "true",
            "tripinfo-output": "trips.xml",
            "tripinfo-output.write-unfinished": "true",
            "tripinfo-output.write-undeparted": "true",
            "statistic-output": "statistics.xml",
        },
        "report": {"no-step-log": "true"},
        "random_number": {"seed": seed},
    }
    config = ET.Element("configuration")
    for section, options in sections.items():
        group = ET.SubElement(config, section)
        for name, value in options.items():
            ET.SubElement(group, name, value=str(value))
    _xml(folder / "jamsil.sumocfg", config)


def _p95(values):
    return sorted(values)[math.ceil(0.95 * len(values)) - 1] if values else None


def _common_inputs(folder, rows):
    """Check matched calls, vehicles and background routes independently of the policy."""
    fields = (
        "request_id",
        "request_s",
        "gate",
        "taxi_id",
        "lat",
        "lon",
        "walk_A_s",
        "walk_B_s",
        "walk_C_s",
        "origin_edge",
        "destination_edge",
    )
    calls = sorted(tuple(row.get(key, "") for key in fields) for row in rows)
    digest = sha256(json.dumps(calls).encode())
    for _, element in ET.iterparse(folder / "routes.rou.xml"):
        if element.tag != "vehicle":
            continue
        if element.get("type") == "background":
            car = (element.get("id"), element.get("depart"), element.find("route").get("edges"))
            digest.update(json.dumps(car).encode())
        element.clear()
    return digest.hexdigest()


def _queues(folder, duration):
    detectors = ET.parse(folder / "zones.add.xml").findall("laneAreaDetector")
    period = int(detectors[0].attrib["period"])
    slots = math.ceil(duration / period)
    zones = {
        d.attrib["id"]: {
            "assigned": 0,
            "curb_departures": 0,
            "departures_by_minute": [0] * slots,
            "detector_length_m": float(d.attrib["length"]),
            "queue_m": [None] * slots,
        }
        for d in detectors
    }
    for interval in ET.parse(folder / "queue.xml").findall("interval"):
        series = zones[interval.attrib["id"]]["queue_m"]
        start, end = float(interval.attrib["begin"]), float(interval.attrib["end"])
        if start < 0 or start >= duration or end != start + period or start % period:
            continue
        index = int(start // period)
        value = float(interval.attrib["maxJamLengthInMeters"])
        if series[index] is not None or not math.isfinite(value) or value < 0:
            raise ValueError(f"E2 관측값 오류 {interval.attrib}")
        series[index] = value
    for data in zones.values():
        data["peak_queue_m"] = max((x for x in data["queue_m"] if x is not None), default=None)
    return period, zones


def read_metrics(folder):
    """Use observed stop ends as the boarding proxy. Keep incomplete demand visible."""
    folder = Path(folder)
    config = ET.parse(folder / "jamsil.sumocfg")
    duration = float(config.find("time/end").attrib["value"])
    stats = ET.parse(folder / "statistics.xml")
    with (folder / "assignments.csv").open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    assignments = {r["taxi_id"]: r for r in rows if r["status"] == "assigned"}
    period, zones = _queues(folder, duration)
    for row in assignments.values():
        zones[row["zone"]]["assigned"] += 1

    pickup = {}
    departures = [0] * math.ceil(duration / period)
    for stop in ET.parse(folder / "stops.xml").findall("stopinfo"):
        name = stop.attrib["id"]
        end = float(stop.get("ended", "-1"))
        if name not in assignments or end < 0:
            continue
        row = assignments[name]
        zone = row["zone"]
        elapsed = end - float(row["request_s"])
        if (
            stop.get("parkingArea", zone) != zone
            or name in pickup
            or elapsed < 0
            or end > duration
            or not math.isfinite(end)
        ):
            raise ValueError(f"승차장 정차 종료 기록 오류 {name}")
        pickup[name] = elapsed
        bucket = min(int(end // period), len(departures) - 1)
        departures[bucket] += 1
        zones[zone]["curb_departures"] += 1
        zones[zone]["departures_by_minute"][bucket] += 1

    delays = []
    arrived = 0
    for trip in ET.parse(folder / "trips.xml").findall("tripinfo"):
        if trip.attrib["id"] not in assignments or float(trip.attrib["depart"]) < 0:
            continue
        delays.append(float(trip.attrib["departDelay"]))
        if float(trip.attrib["arrival"]) >= 0 and not trip.get("vaporized"):
            arrived += 1
    teleports = stats.find("teleports").attrib
    return {
        "policy": rows[0]["policy"],
        "seed": int(config.find("random_number/seed").attrib["value"]),
        "end_s": float(stats.find("performance").attrib["end"]),
        "interval_s": period,
        "requests": len(rows),
        "common_inputs_sha256": _common_inputs(folder, rows),
        "assigned": len(assignments),
        "unassigned": len(rows) - len(assignments),
        "entered": len(delays),
        "not_entered": len(assignments) - len(delays),
        "depart_delay_s": fmean(delays) if delays else None,
        "curb_departures": len(pickup),
        "remaining": len(rows) - len(pickup),
        "pickup_p95_s": _p95(pickup.values()),
        "pickup_mean_s": fmean(pickup.values()) if pickup else None,
        "arrived": arrived,
        "unfinished": len(assignments) - arrived,
        "teleports": int(teleports["total"]),
        "jam_teleports": int(teleports["jam"]),
        "collisions": int(stats.find("safety").attrib["collisions"]),
        "peak_queue_m": max(
            (z["peak_queue_m"] for z in zones.values() if z["peak_queue_m"] is not None),
            default=None,
        ),
        "departures_by_minute": departures,
        "zones": zones,
    }


def simulate(folder, sumo_binary):
    """Run the supplied headless executable once and retain its complete log."""
    folder = Path(folder)
    executable = os.fspath(sumo_binary)
    if os.path.dirname(executable):
        executable = os.path.abspath(executable)
    with (folder / "sumo.log").open("w", encoding="utf-8") as log:
        subprocess.run(
            [executable, "-c", "jamsil.sumocfg"],
            cwd=folder,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
        )
    metrics = read_metrics(folder)
    _json(folder / "metrics.json", metrics)
    return metrics


def comparison(nearest, spread):
    """Report matched differences. Never treat an absent percentile as zero."""
    if nearest["policy"] != "nearest" or spread["policy"] != "spread":
        raise ValueError("최근접과 분산 정책 순서가 다릅니다.")
    matched = ("seed", "requests", "interval_s", "end_s", "common_inputs_sha256")
    if any(nearest[key] != spread[key] for key in matched):
        raise ValueError("시드, 호출과 차량, 배경 교통 또는 집계 시간이 일치하지 않습니다.")
    fields = (
        "assigned",
        "unassigned",
        "entered",
        "not_entered",
        "depart_delay_s",
        "curb_departures",
        "remaining",
        "pickup_p95_s",
        "pickup_mean_s",
        "arrived",
        "unfinished",
        "teleports",
        "jam_teleports",
        "collisions",
        "peak_queue_m",
    )
    delta = {
        key: spread[key] - nearest[key] if None not in (nearest[key], spread[key]) else None
        for key in fields
    }
    return {
        "seed": nearest["seed"],
        "nearest": nearest,
        "spread": spread,
        "delta": delta,
        "method": (
            "차이는 분산에서 최근접을 뺀 값이다. 승차장 출발은 정차 종료를 기준으로 하고 "
            "최초 호출부터 정차 종료까지의 p95는 정차가 끝난 n건을 오름차순으로 정렬한 ⌈0.95n⌉번째 값이다. "
            "미처리는 미배정과 승차장 미출발을 모두 포함한다. 미완료는 배정 후 목적지 미도착 수다. "
            "강제 이동과 충돌은 배경 차량을 포함하며 차로 검지기 밖의 정체는 측정하지 않는다."
        ),
    }
