"""Build and execute a SUMO corridor run, including walk, wait and ride stages."""

import argparse
import json
import random
from itertools import count
from pathlib import Path
from xml.etree import ElementTree as ET

from .demand import PARAMS, WALK_S, demand
from .network import NET, ROOT, xml

TARGETS = json.loads((ROOT / "seoul/targets.json").read_text())
ROAD = NET / "corridor.net.xml"
STOPS = {"N": ("toW_1", 94, 126), "S": ("fromW_1", 489, 521)}
OPPOSITE = {"E": "W", "W": "E", "N": "S", "S": "N"}
DIRS = {"inbound": "fromS", "outbound": "toS"}
STEP = 0.5


def additions(folder):
    add = ET.Element("additional")
    for side, (lane, begin, end) in STOPS.items():
        ET.SubElement(
            add,
            "busStop",
            id=side,
            lane=lane,
            startPos=str(begin),
            endPos=str(end),
            personCapacity="300",
        )
    for label, edge in DIRS.items():
        for ix in (1, 2):
            lane = edge + "_" + str(ix)
            ET.SubElement(
                add,
                "inductionLoop",
                id=f"{label}_{ix}",
                lane=lane,
                pos="-118" if label == "inbound" else "118",
                period="3600",
                file="detector.xml",
            )
    ET.SubElement(add, "laneData", id="minute", file="lanes.xml", period="60", excludeEmpty="true")
    xml(folder / "additional.xml", add)


def taxi_departure(group):
    side = group["side"]
    return max(group["departures"]) + WALK_S[side] - (45 if side == "N" else 30)


def taxi_dwell(group):
    return PARAMS["board_s"] + PARAMS["board_extra_s"] * (len(group["parties"]) - 1)


def background(folder, seed, scale):
    trips = ET.Element("routes")
    for kind in ["car", "taxi"]:
        ET.SubElement(
            trips,
            "vType",
            id=kind,
            vClass=kind if kind == "taxi" else "passenger",
            length="4.6",
            width="1.8",
            minGap="2.5",
            tau="1.3",
            accel="2.2",
            decel="4.5",
            lcSpeedGain="0",
            lcKeepRight="0",
            lcCooperative="0",
            lcStrategic="0",
            speedFactor="normc(1,0.05,0.85,1.1)",
        )
    ET.SubElement(
        trips,
        "vType",
        id="walker",
        vClass="pedestrian",
        maxSpeed="1.7",
        speedFactor="normc(1,0.06,0.88,1.14)",
    )
    for side in "NEWS":
        ET.SubElement(trips, "route", id=side, edges=f"from{side} to{OPPOSITE[side]}")
    records = []
    # The cross street has measured vehicle entries. Olympic-ro is a sensitivity assumption.
    flows = {
        "N": TARGETS["targets"]["outbound"][22],
        "S": TARGETS["targets"]["inbound"][22],
        "E": PARAMS["bg_veh_per_h"] / 2,
        "W": PARAMS["bg_veh_per_h"] / 2,
    }
    for side, rate in flows.items():
        rng = random.Random(f"cars-{seed}-{side}")
        t = 0
        for i in count():
            t += rng.expovariate(rate * scale / 3600)
            if t >= 3600:
                break
            lane = rng.choice([1, 2] if side in "NS" else [2, 3])
            records.append(
                ET.Element(
                    "vehicle",
                    id=f"c{side}{i}",
                    type="car",
                    route=side,
                    depart=f"{t:.2f}",
                    departLane=str(lane),
                    departSpeed="max",
                )
            )
    trips.extend(sorted(records, key=lambda x: float(x.get("depart"))))
    xml(folder / "background.xml", trips)
    return trips


def export_routes(folder, trips, groups):
    """Keep a human-readable record of actual stop and rider assignments."""
    records = [e for e in trips if e.tag == "vehicle"]
    trips[:] = [e for e in trips if e.tag != "vehicle"]
    for group in groups:
        side = group["side"]
        north = side == "N"
        line = "t" + str(group["id"])
        start = taxi_departure(group)
        expected = []
        for index, release in enumerate(group["departures"]):
            pid = f"p{group['id']}_{index}"
            expected.append(pid)
            person = ET.Element(
                "person", id=pid, type="walker", depart=str(release), departPos=str(290 + index)
            )
            ET.SubElement(person, "walk", {"from": "toW", "busStop": side, "speed": "1.2"})
            ET.SubElement(person, "ride", lines=line, to="toW" if north else "toE")
            records.append(person)
        taxi = ET.Element(
            "vehicle",
            id=line,
            type="taxi",
            line=line,
            route="E" if north else "W",
            depart=str(start),
            departLane="1",
            departSpeed="max",
            personCapacity="4",
        )
        dwell = taxi_dwell(group)
        ET.SubElement(
            taxi,
            "stop",
            busStop=side,
            duration=str(dwell),
            triggered="person",
            expected=" ".join(expected),
            parking="false",
        )
        records.append(taxi)
    trips.extend(sorted(records, key=lambda x: float(x.get("depart"))))
    xml(folder / "routes.xml", trips)


def simulate(folder, seed=7, people=500, policy="C", optin=PARAMS["optin"], scale=1.0, clip=None):
    if not 0 < scale or scale == float("inf"):
        raise ValueError("Expected a positive finite traffic multiplier")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    additions(folder)
    # Give all six arms the same vehicle/person insertion mechanism. Only C+
    # uses sensor feedback, starting from exactly the same pool membership.
    trips = background(folder, seed, scale)
    feedback = policy if policy in ("history", "queue", "live") else None
    groups = demand(seed, people, "B" if feedback else policy, optin)
    end = clip[1] + STEP if clip else 6000
    args = [
        "sumo",
        "-n",
        str(ROAD),
        "-a",
        "additional.xml",
        "-r",
        "background.xml",
        "--seed",
        str(seed),
        "--step-length",
        str(STEP),
        "--no-step-log",
        "--no-duration-log",
        "--end",
        str(end),
        "--pedestrian.model",
        "striping",
        "--time-to-teleport",
        "300",
        "--collision.check-junctions",
        "--collision.action",
        "warn",
        "--intermodal-collision.action",
        "warn",
        "--collision-output",
        "collision.xml",
        "--summary-output",
        "summary.xml",
        "--summary-output.period",
        "60",
        "--tripinfo-output",
        "trips.xml",
        "--tripinfo-output.write-unfinished",
        "--tripinfo-output.write-undeparted",
        "--statistic-output",
        "statistics.xml",
        "--stop-output",
        "stops.xml",
        "--xml-validation",
        "never",
    ]
    if clip:
        args += [
            "--device.fcd.begin",
            str(clip[0]),
            "--fcd-output",
            "poses.xml",
            "--precision",
            "3",
        ]
    from .live import drive

    drive(args, folder, groups, end, feedback)
    export_routes(folder, trips, [g for g in groups if g["release"] < end])
    return groups


if __name__ == "__main__":
    from .stats import analyze

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument(
        "--policy", choices=["A", "B", "C", "live", "history", "queue"], default="live"
    )
    parser.add_argument("--people", type=int, default=500)
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--out", type=Path, default=ROOT / "reports/micro/example")
    args = parser.parse_args()
    simulate(args.out, seed=args.seed, people=args.people, policy=args.policy, scale=args.scale)
    print(json.dumps(analyze(args.out), indent=2, allow_nan=False))
