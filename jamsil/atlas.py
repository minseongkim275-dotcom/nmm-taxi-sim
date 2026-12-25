"""Export the same directed lane graph, light programs and map layers used by SUMO."""

import gzip
import hashlib
import json
from xml.etree import ElementTree as ET

from micro.replay import points
from .network import DATA, ROOT
from .service import NET, encode


def heights(osm):
    result = {}
    for way in osm.findall("way"):
        t = {x.get("k"): x.get("v") for x in way.findall("tag")}
        try:
            level = int(t["layer"])
        except (KeyError, ValueError):
            level = (t.get("bridge", "no") != "no") - (t.get("tunnel", "no") not in ("no", "building_passage"))
        if level:
            result[way.get("id")] = level
    return result


def nearest(values):
    return min(values, key=lambda v: (abs(v), v), default=0)


def describe_turns(lanes):
    before = [[] for _ in lanes]
    for i, lane in enumerate(lanes):
        for j in lane["next"]:
            before[j].append(i)

    def ends(start, graph):
        seen, stack, found = {start}, [start], []
        while stack:
            for j in graph(stack.pop()):
                if j in seen:
                    continue
                seen.add(j)
                if lanes[j]["type"] == "internal":
                    stack.append(j)
                else:
                    found.append(lanes[j])
        return found

    for i, lane in enumerate(lanes):
        if lane["type"] != "internal":
            continue
        sides = ends(i, lambda n: before[n]), ends(i, lambda n: lanes[n]["next"])
        near = [l for side in sides for l in side]
        if any(l["type"] == "road" for l in near) and all(
            l["type"] in ("road", "service") for l in near
        ):
            lane["kind"] = next(l["kind"] for l in near if l["type"] == "road")
        elif any(l["type"] == "service" for l in near):
            lane["kind"] = "service"
        else:
            lane["foot"] = True
        level = nearest([l.get("level", 0) for l in near])
        if level:
            lane["level"] = level


def topology(root, layers=None):
    layers = layers or {}
    lanes, crossings = [], []
    for edge in root.findall("edge"):
        function = edge.get("function")
        if function == "walkingarea":
            continue
        if function == "crossing":
            crossings.append(edge.get("id"))
        category = (edge.get("type") or "").removeprefix("highway.").removesuffix("_link")
        ways = {
            way
            for param in edge.iterfind("lane/param[@key='origId']")
            for way in param.get("value").split()
        } or {edge.get("id").lstrip("-").split("#")[0]}
        level = max((layers.get(way, 0) for way in ways), key=abs, default=0)
        for lane in edge.findall("lane"):
            foot = lane.get("allow", "").startswith("pedestrian") or edge.get("type") in (
                "highway.footway",
                "highway.path",
                "highway.steps",
                "highway.pedestrian",
            )
            kind = function or ("service" if category == "service" else "sidewalk" if foot else "road")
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
            if kind in ("road", "service") and edge.get("name"):
                entry["name"] = edge.get("name")
            if kind in ("road", "service"):
                entry["kind"] = category
            if level:
                entry["level"] = level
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
    describe_turns(lanes)
    junctions = []
    for j in root.findall("junction"):
        if j.get("type") == "internal" or len((j.get("shape") or "").split()) < 3:
            continue
        near = [lanes[ids[i]] for i in (j.get("incLanes") or "").split() if i in ids]
        drive = [l for l in near if l["type"] in ("road", "service")]
        entry = dict(points=points(j))
        if near and not drive:
            entry["foot"] = True
        level = nearest([l.get("level", 0) for l in drive or near])
        if level:
            entry["level"] = level
        junctions.append(entry)
    return dict(lanes=lanes, lights=lights, crossings=crossings, junctions=junctions)


def build():
    import sumolib
    from .land import polygons

    net = sumolib.net.readNet(str(NET))
    with gzip.open(NET) as source:
        root = ET.parse(source).getroot()
    with gzip.open(DATA / "roads.osm.gz") as source:
        data = topology(root, heights(ET.parse(source).getroot()))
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
