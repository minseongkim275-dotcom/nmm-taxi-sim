"""Export lane-relative trajectories from a real SUMO FCD run for Canvas 2D."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from .batch import SCENARIOS
from .run import ROAD, ROOT, STEP, STOPS, simulate

STREET = ROOT / "street"
CLIP = (450, 750)
SEED = 7
PEOPLE = 500


def points(element):
    return [list(map(float, p.split(","))) for p in element.get("shape").split()]


def network(source):
    net = ET.parse(source)
    lanes = []
    for edge in net.findall("edge"):
        for lane in edge.findall("lane"):
            kind = edge.get("function", "sidewalk" if lane.get("allow") == "pedestrian" else "road")
            lanes.append(
                dict(
                    id=lane.get("id"),
                    edge=edge.get("id"),
                    type=kind,
                    index=int(lane.get("index")),
                    width=float(lane.get("width", "3.4")),
                    length=float(lane.get("length")),
                    points=points(lane),
                    next=[],
                )
            )
    by_id = {lane["id"]: i for i, lane in enumerate(lanes)}
    for c in net.findall("connection"):
        start = c.get("from") + "_" + c.get("fromLane")
        end = c.get("via") or c.get("to") + "_" + c.get("toLane")
        lanes[by_id[start]]["next"].append(by_id[end])
    phases = [[int(p.get("duration")), p.get("state")] for p in net.findall("tlLogic/phase")]
    stops = {k: [by_id[lane], a, b] for k, (lane, a, b) in STOPS.items()}
    return dict(
        lanes=lanes,
        junction=points(net.find('junction[@id="J"]')),
        crossing=by_id[":J_c0_0"],
        stops=stops,
        phases=phases,
    )


def trajectories(source, lanes):
    by_id = {lane["id"]: i for i, lane in enumerate(lanes)}
    vehicles, people = {}, {}
    for _, step in ET.iterparse(source):
        if step.tag != "timestep":
            continue
        t = float(step.get("time"))
        riding = set()
        for v in step.findall("vehicle"):
            key = v.get("id")
            item = vehicles.setdefault(key, dict(id=key, kind=v.get("type"), track=[]))
            item["track"].append(
                [t, by_id[v.get("lane")], float(v.get("pos")), float(v.get("speed"))]
            )
            # A passenger already on board shares the vehicle's FCD coordinates
            # even while it is still stopped, before tripinfo's ride departure.
            riding.add((v.get("x"), v.get("y")))
        for p in step.findall("person"):
            if (p.get("x"), p.get("y")) in riding:
                continue
            key = p.get("id")
            if float(p.get("speed")) > 2:
                raise ValueError("Unexpected pedestrian speed for " + key)
            item = people.setdefault(key, dict(id=key, track=[]))
            item["track"].append(
                [
                    t,
                    round(float(p.get("x")), 2),
                    round(float(p.get("y")), 2),
                    int(p.get("edge") == ":J_c0"),
                ]
            )
        step.clear()
    return dict(vehicles=list(vehicles.values()), persons=list(people.values()))


def export(folder, policy, filename):
    data = network(ROAD)
    data.update(start=CLIP[0], end=CLIP[1], step=STEP, seed=SEED, people=PEOPLE, policy=policy)
    data.update(trajectories(folder / "poses.xml", data["lanes"]))
    if SCENARIOS[policy][0] == "live":
        decisions = json.loads((folder / "decisions.json").read_text())
        latest = [d for d in decisions if d["time"] < CLIP[0]][-1:]
        data["decisions"] = latest + [d for d in decisions if CLIP[0] <= d["time"] <= CLIP[1]]
        if not data["decisions"]:
            raise ValueError("Missing TraCI decision log")
    filename.write_text(json.dumps(data, separators=(",", ":"), allow_nan=False) + "\n")


if __name__ == "__main__":
    for policy, (rule, scale) in SCENARIOS.items():
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            simulate(folder, seed=SEED, policy=rule, scale=scale, people=PEOPLE, clip=CLIP)
            filename = "replay.json" if policy == "B" else "replay-" + policy + ".json"
            export(folder, policy, STREET / filename)
