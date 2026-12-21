"""Rebuild the two-road study corridor from a local OSM extract. Python 3.9+."""

import json
import math
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
NET = ROOT / "micro" / "network"
# Both carriageways are reduced to a shared median polyline, split at the junction.
WAYS = {
    "W": [59097448, 218899419, 988276411],
    "E": [218899413, 476471362],
    "N": [59097437, 475475358],
    "S": [218857634, 218899423, 1078761924],
}
ORIGIN = (127.078559, 37.510639)
J = (-17, 135)
ENDS = {"N": 460, "S": 410, "E": 560, "W": 575}


def extract(source):
    r = ET.parse(source)
    xy = {
        x.get("id"): (
            (float(x.get("lon")) - ORIGIN[0]) * 88400,
            (float(x.get("lat")) - ORIGIN[1]) * 111000,
        )
        for x in r.findall("node")
    }
    keep = set(sum(WAYS.values(), []))
    ways = {
        int(w.get("id")): [xy[x.get("ref")] for x in w.findall("nd")]
        for w in r.findall("way")
        if int(w.get("id")) in keep
    }

    def median(side, d):
        axis = int(side in "NS")
        coord = J[axis] + (d if side in "NE" else -d)
        offsets = []
        for way in WAYS[side]:
            for a, b in zip(ways[way], ways[way][1:]):
                if min(a[axis], b[axis]) <= coord < max(a[axis], b[axis]):
                    f = (coord - a[axis]) / (b[axis] - a[axis])
                    offsets.append(a[1 - axis] + (b[1 - axis] - a[1 - axis]) * f)
        assert len(offsets) == 2, (side, d, offsets)
        pair = [coord, round(sum(offsets) / 2, 2)]
        return pair[::-1] if axis else pair

    return {
        side: [list(J)] + [median(side, d) for d in list(range(60, length - 24, 45)) + [length]]
        for side, length in ENDS.items()
    }


def xml(file, elem):
    ET.indent(elem)
    ET.ElementTree(elem).write(file, encoding="utf-8", xml_declaration=True)


def build(shape, folder=NET):
    folder.mkdir(exist_ok=True, parents=True)
    nodes = ET.Element("nodes")
    edges = ET.Element("edges")
    cons = ET.Element("connections")
    ET.SubElement(nodes, "node", id="J", x=str(J[0]), y=str(J[1]), type="traffic_light")
    for side, pts in shape.items():
        x, y = pts[-1]
        ET.SubElement(nodes, "node", id=side, x=str(x), y=str(y), type="dead_end")
        n = 3 if side in "EW" else 2
        for start, end, coords in [(side, "J", pts[::-1]), ("J", side, pts)]:
            edge = ("from" if end == "J" else "to") + side
            ET.SubElement(
                edges,
                "edge",
                {
                    "id": edge,
                    "from": start,
                    "to": end,
                    "speed": "13.89",
                    "numLanes": str(n),
                    "width": "3.4",
                    "sidewalkWidth": "4.5",
                    "allow": "passenger taxi",
                    "shape": " ".join("%s,%s" % tuple(p) for p in coords),
                },
            )
        for i in range(n):
            ET.SubElement(
                cons,
                "connection",
                {
                    "from": "from" + side,
                    "to": "to" + dict(E="W", W="E", N="S", S="N")[side],
                    "fromLane": str(i + 1),
                    "toLane": str(i + 1),
                },
            )
    ET.SubElement(cons, "crossing", node="J", edges="fromW toW", width="6")
    for name, root in [("nodes", nodes), ("edges", edges), ("cons", cons)]:
        xml(folder / (name + ".xml"), root)
    subprocess.run(
        [
            "netconvert",
            "-n",
            "nodes.xml",
            "-e",
            "edges.xml",
            "-x",
            "cons.xml",
            "--offset.disable-normalization",
            "--no-turnarounds",
            "--junctions.internal-link-detail",
            "12",
            "--tls.green.time",
            "44",
            "--tls.crossing-min.time",
            "23",
            "--tls.crossing-clearance.time",
            "22",
            "-o",
            "corridor.net.xml",
        ],
        cwd=folder,
        check=True,
    )
    # Protected west crosswalk runs alongside N/S traffic. Hold east-west traffic
    # red for another 34 s after the last walking green to let people clear.
    path = folder / "corridor.net.xml"
    tree = ET.parse(path)
    # At a red signal the striping model may turn toward the crossing
    # within the walking area. Move both waiting lines 1.5 m back into
    # the 4.5 m sidewalks. Keep this physical setback identical in all arms.
    crossing = tree.find('edge[@function="crossing"]/lane')
    (x, y), (u, v) = [list(map(float, p.split(","))) for p in crossing.get("shape").split()]
    length = math.hypot(u - x, v - y)
    setback = 1.5
    dx, dy = (u - x) * setback / length, (v - y) * setback / length
    crossing.set("shape", f"{x - dx:.2f},{y - dy:.2f} {u + dx:.2f},{v + dy:.2f}")
    crossing.set("length", f"{length + 2 * setback:.2f}")
    crossing.attrib.pop("outlineShape", None)
    # Keep through traffic out of the curb lanes. A sub-second lane jump
    # is not a physical overtaking manoeuvre and cannot be replayed safely.
    for edge in tree.findall("edge"):
        if edge.get("function"):
            continue
        for lane in edge.findall("lane"):
            if lane.get("index") == "0":
                continue
            lane.set("changeLeft", "authority")
            lane.set("changeRight", "authority")
            if edge.get("id")[-1] in "EW":
                lane.set("allow", "taxi" if lane.get("index") == "1" else "passenger")
    light = tree.find("tlLogic")
    for phase in list(light):
        light.remove(phase)
    active = {"E": "GGGrrGGGrrr", "N": "rrrGGrrrGGr", "P": "rrrGGrrrGGG", "R": "rrrrrrrrrrr"}
    links = {
        int(c.get("linkIndex")): c.get("from") for c in tree.findall("connection") if c.get("tl")
    }
    assert [links[i] for i in range(11)] == ["fromE"] * 3 + ["fromS"] * 2 + ["fromW"] * 3 + [
        "fromN"
    ] * 2 + [":J_w3"]
    for duration, code in [
        (52, "E"),
        (4, "e"),
        (2, "R"),
        (10, "N"),
        (18, "P"),
        (26, "N"),
        (4, "n"),
        (4, "R"),
    ]:
        state = active[code.upper()]
        ET.SubElement(
            light,
            "phase",
            duration=str(duration),
            state=state.replace("G", "y") if code.islower() else state,
        )
    xml(path, tree.getroot())


if __name__ == "__main__":
    if len(sys.argv) > 1:
        (ROOT / "micro/shape.json").write_text(
            json.dumps(dict(origin=ORIGIN, ways=WAYS, roads=extract(sys.argv[1])), indent=1) + "\n"
        )
    build(json.loads((ROOT / "micro/shape.json").read_text())["roads"])
