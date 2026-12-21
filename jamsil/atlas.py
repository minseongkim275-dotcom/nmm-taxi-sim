"""Export the same directed lane graph, light programs and map layers used by SUMO."""

import gzip
import hashlib
import json
from xml.etree import ElementTree as ET

from micro.replay import points
from .network import DATA, ROOT
from .service import NET, encode


def topology(root):
    lanes, crossings = [], []
    for edge in root.findall("edge"):
        function = edge.get("function")
        if function == "walkingarea":
            continue
        if function == "crossing":
            crossings.append(edge.get("id"))
        for lane in edge.findall("lane"):
            foot = lane.get("allow", "").startswith("pedestrian") or edge.get("type") in (
                "highway.footway",
                "highway.path",
                "highway.steps",
                "highway.pedestrian",
            )
            kind = function or ("sidewalk" if foot else "road")
            entry = dict(
                id=lane.get("id"),
                edge=edge.get("id"),
                type=kind,
                index=int(lane.get("index")),
                width=float(lane.get("width", "3.2")),
                length=float(lane.get("length")),
                points=points(lane),
                next=[],
            )
            if kind == "road" and edge.get("name"):
                entry["name"] = edge.get("name")
            lanes.append(entry)
    ids = {l["id"]: i for i, l in enumerate(lanes)}
    lights = {
        tl.get("id"): dict(
            offset=float(tl.get("offset", "0")),
            links=[],
            phases=[[float(p.get("duration")), p.get("state")] for p in tl.findall("phase")],
        )
        for tl in root.findall("tlLogic")
    }
    for c in root.findall("connection"):
        a = ids.get(c.get("from") + "_" + c.get("fromLane"))
        b = ids.get(c.get("via") or (c.get("to") + "_" + c.get("toLane")))
        if a is not None and b is not None:
            lanes[a]["next"].append(b)
        if c.get("tl") in lights and c.get("linkIndex") is not None:
            target = a if a is not None else b
            if target is not None:
                lights[c.get("tl")]["links"].append([target, int(c.get("linkIndex")), c.get("dir")])
    junctions = [
        dict(points=points(j))
        for j in root.findall("junction")
        if j.get("type") != "internal" and j.get("shape") and len(j.get("shape").split()) > 2
    ]
    return dict(lanes=lanes, lights=lights, crossings=crossings, junctions=junctions)


def build():
    import sumolib
    from .land import polygons

    net = sumolib.net.readNet(str(NET))
    with gzip.open(NET) as source:
        data = topology(ET.parse(source).getroot())
    data["version"] = hashlib.sha256(NET.read_bytes()).hexdigest()[:16]
    data["land"] = polygons(net)
    data["center"] = net.convertLonLat2XY(127.0736, 37.5159)
    data["features"], data["paths"] = [], []
    for f in json.loads((ROOT / "access/access.geojson").read_bytes())["features"]:
        props = f["properties"]
        xy = f["geometry"]["coordinates"]
        if f["geometry"]["type"] == "Point":
            x, y = net.convertLonLat2XY(*xy)
            data["features"].append(
                dict(
                    kind=props["kind"],
                    id=props["source_id"],
                    name=props["name"],
                    x=round(x, 2),
                    y=round(y, 2),
                )
            )
        elif f["geometry"]["type"] == "LineString":
            path = [[round(v, 1) for v in net.convertLonLat2XY(*p)] for p in xy]
            data["paths"].append(dict(kind=props["kind"], points=path))
    official = json.loads((ROOT / "official/map.json").read_bytes())
    for row in official["intersections"]:
        row["x"], row["y"] = net.convertLonLat2XY(row["lon"], row["lat"])
    data["official"] = official["intersections"]
    data["summary"] = json.loads((DATA / "network.json").read_bytes())
    (DATA / "atlas.json.gz").write_bytes(encode(data))


if __name__ == "__main__":
    build()
