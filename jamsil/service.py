"""Run the district C+ scenario. All coordinates and distances are SUMO metres."""

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict
import gzip
import json
import math
from pathlib import Path
import random
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Timer
from xml.etree import ElementTree as ET

from micro.demand import demand, PARAMS
from micro.live import HEADWAY, PEOPLE_PER_CAB, Snapshot
from micro.network import xml
from micro.replay import CLIP, MAX_PEOPLE, PEOPLE, SEED, trajectories
from micro.run import STEP, taxi_dwell
from .network import DATA, WORK

CURBS = {"N": "S-17", "S": "S-50"}
NET = DATA / "district.net.xml.gz"
END = CLIP[1] + STEP
WALK_SPEED = 1.2


def berth(pos, length):
    span = min(32, length - 2)
    start = max(1, min(pos - span / 2, length - 1 - span))
    return start, start + span


def observe(sim, side, stop):
    queued = sum(
        v.startswith("t")
        and sim.vehicle.getLanePosition(v) < stop["start"]
        and sim.vehicle.getSpeed(v) < 0.1
        for v in sim.lane.getLastStepVehicleIDs(stop["lane"])
    )
    delay = 0
    for lane, length, limit in stop["approach"]:
        speed = sim.lane.getLastStepMeanSpeed(lane)
        delay += max(0, length / max(0.1, speed) - length / limit)
    return Snapshot(
        sim.busstop.getPersonCount(side), sim.busstop.getVehicleCount(side), queued, min(120, delay)
    )


def choose(t, preferred, duration, states, pending):
    # Route-specific walk times break the FIFO assumption of the corridor.
    scores = {}
    for side, state in states.items():
        pending[side] = [time for time in pending[side] if time > t]
        waiting = max(state.waiters / PEOPLE_PER_CAB, state.queued)
        work = HEADWAY * (len(pending[side]) + waiting + state.occupied / 2)
        score = max(duration[side], work) + work + state.approach_s
        scores[side] = dict(
            **asdict(state),
            pending=len(pending[side]),
            walk_s=duration[side],
            work_s=work,
            score_s=score,
        )
    side = min(states, key=lambda s: (scores[s]["score_s"], s != preferred, s))
    pending[side].append(t + duration[side])
    return dict(time=t, side=side, preferred=preferred, **scores)


def schedule(departures, walk_s, drive_s):
    return max(departures) + max(0, round(walk_s - drive_s))


def compact_tracks(items):
    """Retain both ends of a stationary interval for exact time interpolation."""
    for item in items:
        track = item["track"]
        item["track"] = [
            a
            for i, a in enumerate(track)
            if not i or i == len(track) - 1 or not (track[i - 1][1:] == a[1:] == track[i + 1][1:])
        ]


def approach(route, stop_edge, offset):
    # Average time loss across lanes which actually continue on the cab route.
    samples = []
    for edge, following in zip(route, route[1:]):
        links = edge.getAllowedOutgoing("taxi")[following]
        lanes = {c.getFromLane().getID(): c.getFromLane() for c in links}
        length = offset if edge == stop_edge else edge.getLength()
        samples.extend((key, length / len(lanes), lane.getSpeed()) for key, lane in lanes.items())
        if edge == stop_edge:
            break
    return samples


def vehicle_types(trips):
    clearance = "2.5"
    for kind in ("car", "taxi"):
        ET.SubElement(
            trips,
            "vType",
            id=kind,
            vClass="passenger" if kind == "car" else "taxi",
            length="4.6",
            width="1.8",
            minGap=clearance,
            # Wait for the conflict point to clear before moving through or merging.
            jmTimegapMinor="2.0",
            jmAdvance="0",
            jmExtraGap=clearance,
            tau="1.3",
            accel="2.2",
            decel="4.5",
            speedFactor="normc(1,0.05,0.85,1.1)",
        )


def walker_type(trips):
    # Allow a full step of space when the leader stops on entering a crosswalk.
    ET.SubElement(
        trips,
        "vType",
        id="walker",
        vClass="pedestrian",
        minGap=str(WALK_SPEED * STEP),
        maxSpeed="1.7",
        speedFactor="normc(1,0.06,0.88,1.14)",
    )


def setup(net, folder, seed):
    from .access import gates
    from .circulation import disperse, restricted_ids
    from .taxi_routes import variants
    from .flows import _extend, add_detectors, background

    origins, sites = gates(net)
    records, rows = background(net, seed)
    restricted = restricted_ids(net)
    traffic = disperse(net, records, rows, seed, restricted)
    blocked = (
        restricted | {r["edge"] for r in rows} | {sites[code]["edge"] for code in CURBS.values()}
    )
    add = ET.Element("additional")
    add_detectors(add, net, rows)
    trips = ET.Element("routes")
    vehicle_types(trips)
    walker_type(trips)
    stops = {}
    for side, code in CURBS.items():
        stop = stops[side] = sites[code].copy()
        edge = net.getEdge(stop["edge"])
        a, b = berth(stop["pos"], edge.getLength())
        ET.SubElement(
            add,
            "busStop",
            id=side,
            lane=stop["lane"],
            startPos=str(a),
            endPos=str(b),
            personCapacity="300",
        )
        route = _extend((edge,), set())
        if (
            route[0] == edge
            or route[-1] == edge
            or any(y not in x.getAllowedOutgoing("taxi") for x, y in zip(route, route[1:]))
        ):
            raise ValueError("No taxi approach or exit for " + code)
        choices = []
        for n, path in enumerate(variants(route, side, seed, blocked)):
            key = side if n == 0 else f"{side}_{n}"
            ET.SubElement(trips, "route", id=key, edges=" ".join(e.getID() for e in path))
            drive = sum(length / speed for _, length, speed in approach(path, edge, a))
            choices.append(dict(route=key, exit=path[-1].getID(), drive_s=drive))
        stop["routes"] = choices
        samples = approach(route, edge, a)
        stop.update(
            start=a,
            end=b,
            pos=(a + b) / 2,
            approach=samples,
            exit=route[-1].getID(),
            drive_s=sum(length / speed for _, length, speed in samples),
        )
    trips.extend(records)
    xml(folder / "additional.xml", add)
    xml(folder / "background.xml", trips)
    return origins, stops, rows, traffic


def walking_routes(sim, origins, stops):
    choices = []
    for origin in origins:
        walks = {}
        for side, stop in stops.items():
            stages = sim.simulation.findIntermodalRoute(
                origin["edge"],
                stop["edge"],
                departPos=origin["pos"],
                arrivalPos=stop["pos"],
                pType="walker",
                speed=WALK_SPEED,
                walkFactor=1,
            )
            if len(stages) == 1 and stages[0].edges and stages[0].length > 0:
                walks[side] = dict(
                    edges=stages[0].edges,
                    metres=round(stages[0].length, 1),
                    seconds=math.ceil(stages[0].travelTime),
                )
        if len(walks) == len(stops):
            choices.append(dict(**origin, walks=walks))
    if not choices:
        raise ValueError("No gate has a walking route to both stands")
    return choices


def release_walker(next_slot, gate, requested):
    """Reserve one physical exit slot without moving the request or other gates."""
    departure = max(requested, next_slot.get(gate, requested))
    next_slot[gate] = departure + 1
    return departure


def taxi_trip(group, stop, seed):
    """The selected vehicle and every member of its party have a common exit."""
    rng = random.Random(f"cab-{seed}-{group['id']}-{group['side']}")
    return rng.choice(stop["routes"])


def interact(sim, groups, stops, origins, seed):
    import traci.constants as tc

    choices = walking_routes(sim, origins, stops)
    rng = random.Random(f"gates-{seed}")
    pending = {s: [] for s in stops}
    next_slot = {}
    events = defaultdict(list)
    decisions = []
    for group in groups:
        group["origin"] = rng.choice(choices)
        for i, t in enumerate(group["departures"]):
            if t < END:
                events[t].append((group, i))
    for t, entries in sorted(events.items()):
        if t:
            sim.simulationStep(float(t))
        states = {s: observe(sim, s, stop) for s, stop in stops.items()}
        for group, i in entries:
            gate = group["origin"]
            walks = gate["walks"]
            if not i:
                seconds = {k: walk["seconds"] for k, walk in walks.items()}
                decision = choose(t, group["side"], seconds, states, pending)
                group["side"] = decision["side"]
                decisions.append(dict(group=group["id"], gate=gate["name"], **decision))
            side, line = group["side"], f"t{group['id']}"
            stop = stops[side]
            trip = taxi_trip(group, stop, seed)
            pid = f"p{group['id']}_{i}"
            walk_start = release_walker(next_slot, gate["id"], t)
            sim.person.add(pid, gate["edge"], gate["pos"], depart=walk_start, typeID="walker")
            sim.person.appendWalkingStage(
                pid, walks[side]["edges"], stop["pos"], speed=WALK_SPEED, stopID=side
            )
            sim.person.appendDrivingStage(pid, trip["exit"], line)
            if i + 1 == len(group["departures"]):
                depart = schedule([walk_start], walks[side]["seconds"], trip["drive_s"])
                sim.vehicle.add(
                    line,
                    trip["route"],
                    typeID="taxi",
                    depart=str(depart),
                    departLane="best",
                    departSpeed="max",
                    line=line,
                    personCapacity=4,
                )
                sim.vehicle.setBusStop(line, side, taxi_dwell(group), flags=tc.STOP_TRIGGERED)
                sim.vehicle.setStopParameter(line, 0, "parking", "false")
                ids = " ".join(f"p{group['id']}_{j}" for j in range(i + 1))
                sim.vehicle.setStopParameter(line, 0, "expected", ids)
    sim.simulationStep(END)
    return decisions, choices


@contextmanager
def session(folder, net_path, seed):
    import traci
    from sumolib.miscutils import getFreeSocketPort

    port = getFreeSocketPort()
    if not port:
        raise RuntimeError("No available TraCI port")
    args = [
        str(Path(sys.executable).parent / "sumo"),
        "-n",
        str(net_path),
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
        str(END),
        "--pedestrian.model",
        "striping",
        # Do not let the striping model push walkers through a blocked lane.
        "--pedestrian.striping.jamtime",
        str(END + 1),
        "--pedestrian.striping.jamtime.crossing",
        str(END + 1),
        "--pedestrian.striping.jamtime.narrow",
        str(END + 1),
        "--time-to-teleport",
        "-1",
        "--collision.check-junctions",
        "--collision.action",
        "warn",
        "--intermodal-collision.action",
        "warn",
        "--collision-output",
        "collision.xml",
        "--stop-output",
        "stops.xml",
        "--device.fcd.begin",
        str(CLIP[0]),
        "--fcd-output",
        "poses.xml",
        "--precision",
        "3",
        "--xml-validation",
        "never",
        "--remote-port",
        str(port),
    ]
    log = folder / "messages.log"
    with log.open("w") as output:
        process = subprocess.Popen(args, stdout=output, stderr=output, cwd=folder)
        timeout = Timer(240, process.kill)
        timeout.start()
        try:
            sim = traci.connect(
                port, host="127.0.0.1", proc=process, numRetries=80, waitBetweenRetries=0.1
            )
            try:
                yield sim
            finally:
                sim.close(wait=False)
            process.wait(timeout=15)
            if process.returncode:
                raise RuntimeError(log.read_text()[-1000:])
        finally:
            timeout.cancel()
            if process.poll() is None:
                process.kill()
                process.wait()


def record(folder, people=PEOPLE, seed=SEED, net_path=NET, net=None):
    import sumolib
    from .flows import detector_summary
    from .volume import baseline

    if type(people) is not int or not 1 <= people <= MAX_PEOPLE:
        raise ValueError("Invalid number of passengers")
    folder.mkdir(parents=True, exist_ok=True)
    if net is None:
        net = sumolib.net.readNet(str(net_path), withPedestrianConnections=True)
    origins, stops, rows, traffic = setup(net, folder, seed)
    old = baseline(people, seed, *CLIP)
    for row in rows:
        row["baseline"] = old.get(row["station"], {}).get(row["direction"])
    groups = demand(seed, people, "B", PARAMS["optin"])
    with session(folder, net_path, seed) as sim:
        decisions, gates = interact(sim, groups, stops, origins, seed)
    result = dict(
        start=CLIP[0],
        end=CLIP[1],
        step=STEP,
        seed=seed,
        people=people,
        traffic=traffic,
        decisions=decisions,
        sites=stops,
        gates=gates,
        detectors=detector_summary(folder, rows),
    )
    (folder / "service.json").write_text(json.dumps(result, ensure_ascii=False))
    return result


def encode(data):
    return gzip.compress(
        json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(),
        compresslevel=5,
        mtime=0,
    )


def replay(folder, data, net=None):
    from .circulation import edge_set
    from .coverage import coverage

    with gzip.open(DATA / "atlas.json.gz") as f:
        atlas = json.load(f)
    tracks = trajectories(folder / "poses.xml", atlas["lanes"], atlas["crossings"])
    if "traffic" in data:
        if net is None:
            import sumolib

            net = sumolib.net.readNet(str(NET), withConnections=False)
        sampled = edge_set(tracks["vehicles"], atlas["lanes"])
        data["traffic"]["coverage"] = coverage(net, *sampled)
        (folder / "service.json").write_text(json.dumps(data, ensure_ascii=False))
    for items in tracks.values():
        compact_tracks(items)
    return encode(dict(**data, **tracks, version=atlas["version"]))


def district_replay(folder, people=PEOPLE):
    import sumolib

    net = sumolib.net.readNet(str(NET), withPedestrianConnections=True)
    return replay(folder, record(folder, people, net=net), net)


def generate(people):
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        return district_replay(folder, people)


if __name__ == "__main__":
    temp = DATA / "replay.json.gz.tmp"
    temp.write_bytes(district_replay(WORK))
    temp.replace(DATA / "replay.json.gz")
