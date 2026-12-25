"""Build the Jamsil SUMO network from the bundled ODbL road extract."""

from collections import Counter, defaultdict
import argparse
import gzip
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pyproj
import sumo

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
WORK = ROOT.parent / "reports" / "jamsil"
BBOX = "127.0441,37.4929,127.1031,37.5389"
SOURCE = "https://overpass-api.de/api/map?bbox=" + BBOX
STOP_GAP = 2.5
MAX_PAST = 8
MEDIAN_STOPS = ("2279499538", "3619134818", "596857572")
SPEED = dict(
    motorway=80,
    trunk=80,
    primary=50,
    secondary=50,
    tertiary=40,
    residential=30,
    unclassified=30,
    service=20,
    living_street=20,
)


def tags(e):
    return {t.get("k"): t.get("v") for t in e.findall("tag")}


def extract(raw):
    ways = {w.get("id") for w in raw.findall("way") if "highway" in tags(w)}
    nodes = {
        n.get("ref") for w in raw.findall("way") if w.get("id") in ways for n in w.findall("nd")
    }
    result = ET.Element("osm", version="0.6", generator="Jamsil OSM extract")
    for e in raw:
        if e.tag == "node" and e.get("id") not in nodes:
            continue
        if e.tag == "way" and e.get("id") not in ways:
            continue
        if e.tag == "relation" and tags(e).get("type") != "restriction":
            continue
        for k in ("version", "user", "uid", "timestamp", "changeset"):
            e.attrib.pop(k, None)
        for t in e.findall("tag"):
            if t.get("k").split(":")[0] in ("contact", "phone", "email", "website", "addr"):
                e.remove(t)
        result.append(e)
    return result


def road_key(t):
    return (t.get("name"), t.get("highway"), t.get("oneway") in ("yes", "1", "true", "-1"))


def prepare(osm, through=None):
    through = through or {}
    by_road = defaultdict(Counter)
    stats = Counter()
    ways = [(w, tags(w)) for w in osm.findall("way")]

    key = road_key

    def structure(t):
        return any(t.get(k, "no") != "no" for k in ("bridge", "tunnel"))

    for w, t in ways:
        if (
            t.get("name")
            and t.get("lanes", "").isdecimal()
            and (key(t) not in through or not structure(t))
        ):
            by_road[key(t)][t["lanes"]] += 1
        for k in ("lanes", "oneway", "maxspeed", "turn:lanes"):
            if k in t:
                stats[k] += 1
    for w, t in ways:
        # The district contains no bicycles. Import shared cycle crossings as
        # pedestrian-only paths so netconvert cannot spend turn lanes on them.
        if (
            t["highway"] == "cycleway"
            and t.get("foot") in ("designated", "yes")
        ):
            crossing = t.get("cycleway") == "crossing"
            w.find("tag[@k='highway']").set("v", "footway")
            for tag in w.findall("tag"):
                if crossing and tag.get("k") == "cycleway":
                    tag.set("k", "footway")
                if tag.get("k") == "width" and tag.get("v") == "0.3":
                    w.remove(tag)
            stats["shared_crossings" if crossing else "shared_paths"] += 1
        for tag in w.findall("tag[@k='bicycle']"):
            w.remove(tag)
        if t.get("motor_vehicle") == "no" and t["highway"] in SPEED:
            for tag in w.findall("tag"):
                if tag.get("k") == "motor_vehicle":
                    tag.set("k", "access")
            stats["closed_to_cars"] += 1
        if t.get("width") and t["highway"].removesuffix("_link") in SPEED:
            w.remove(w.find("tag[@k='width']"))
            stats["widths_removed"] += 1
        if (
            not any(k.startswith("lanes") for k in t)
            and key(t) in through
            and key(t) not in by_road
            and not structure(t)
        ):
            total = through[key(t)] * (1 if key(t)[2] else 2)
            ET.SubElement(w, "tag", k="lanes", v=str(total))
            stats["lanes_from_seoul"] += 1
        elif not any(k.startswith("lanes") for k in t) and key(t) in by_road:
            lanes = by_road[key(t)].most_common(1)[0][0]
            ET.SubElement(w, "tag", k="lanes", v=lanes)
            stats["lanes_imputed"] += 1
        # Keep a curb-side walk lane for SUMO boarding on divided approaches.
        if (
            t.get("name") in ("올림픽로", "백제고분로")
            and key(t)[2]
            and t["highway"] in ("primary", "secondary")
            and not t.get("tunnel")
            and not any(k.startswith("sidewalk") for k in t)
        ):
            ET.SubElement(w, "tag", k="sidewalk", v="right")
            stats["curb_sidewalks"] += 1
        if "maxspeed" not in t and t["highway"] in SPEED:
            ET.SubElement(w, "tag", k="maxspeed", v=str(SPEED[t["highway"]]))
            stats["speeds_default"] += 1
    continue_lanes(osm, stats)
    stats["restrictions"] = len(osm.findall("relation"))
    stats["signals_osm"] = sum(
        tags(n).get("highway") == "traffic_signals" for n in osm.findall("node")
    )
    stats["ways"] = len(ways)
    return dict(stats)


# Long shallow forks in this snapshot have coincident internal connectors
# for queued straight and exiting cars. The reserved outside lane is a model assumption.
FORKS = {
    "908608594": ("908608595#1", "908608597#0"),
    "475470487": ("46677380#0", "218683625#0"),
    "1595174756#9": ("1336757587#0", "218790197#1"),
}


def continue_lanes(osm, stats):
    ends, waiting = defaultdict(list), []
    positions = {
        n.get("id"): (float(n.get("lon", 0)) * math.cos(math.radians(37.5)), float(n.get("lat", 0)))
        for n in osm.findall("node")
    }

    def outward(refs):
        a, b = (positions.get(r, (0, 0)) for r in refs)
        return math.atan2(b[1] - a[1], b[0] - a[0])

    def tips(refs):
        return (refs[0], outward(refs[:2])), (refs[-1], outward(refs[:-3:-1]))

    for w in osm.findall("way"):
        t = {tag.get("k"): tag.get("v") for tag in w.findall("tag")}
        refs = [n.get("ref") for n in w.findall("nd")]
        if t.get("highway") not in ("primary", "secondary", "tertiary") or len(refs) < 2:
            continue
        kind = t["highway"], road_key(t)[2]
        if t.get("lanes", "").isdecimal():
            for ref, angle in tips(refs):
                ends[ref, kind].append((angle, int(t["lanes"])))
        elif not any(k.startswith("lanes") for k in t):
            waiting.append((w, refs, kind))
    while True:
        ready = [
            (
                w,
                refs,
                kind,
                [
                    lanes
                    for ref, angle in tips(refs)
                    for other, lanes in ends[ref, kind]
                    if math.cos(angle - other) < -0.75
                ],
            )
            for w, refs, kind in waiting
        ]
        ready = [(w, refs, kind, min(near)) for w, refs, kind, near in ready if near]
        if not ready:
            return
        for w, refs, kind, lanes in ready:
            ET.SubElement(w, "tag", k="lanes", v=str(lanes))
            stats["lanes_continued"] += 1
            for ref, angle in tips(refs):
                ends[ref, kind].append((angle, lanes))
        done = {id(w) for w, *_ in ready}
        waiting = [item for item in waiting if id(item[0]) not in done]


def separate_forks(root, actions):
    changes = {}
    for approach, (ramp, straight) in FORKS.items():
        links = root.findall(f"connection[@from='{approach}']")
        if not any(
            c.get("to") == ramp and c.get("fromLane") == "0" and c.get("dir") == "R" for c in links
        ):
            continue
        through = [c for c in links if c.get("to") == straight and c.get("dir") == "s"]
        if not any(c.get("fromLane") != "0" for c in through):
            continue
        for link in through:
            if link.get("fromLane") == "0":
                ET.SubElement(
                    actions,
                    "delete",
                    {key: link.get(key) for key in ("from", "to", "fromLane", "toLane")},
                )
                changes[approach] = changes.get(approach, 0) + 1
    return changes


def drivable(edge):
    return any(
        "passenger" in lane.get("allow", "passenger").split()
        and "passenger" not in lane.get("disallow", "").split()
        for lane in edge.findall("lane")
    )


def crossing_at(a, b, c, d):
    r, s = (b[0] - a[0], b[1] - a[1]), (d[0] - c[0], d[1] - c[1])
    n = r[0] * s[1] - r[1] * s[0]
    if not n:
        return None
    t = ((c[0] - a[0]) * s[1] - (c[1] - a[1]) * s[0]) / n
    u = ((c[0] - a[0]) * r[1] - (c[1] - a[1]) * r[0]) / n
    return t if 0 <= t <= 1 and 0 <= u <= 1 else None


def set_back_stops(root):
    def legs(lane):
        shape = [tuple(map(float, p.split(",")[:2])) for p in lane.get("shape").split()]
        return list(zip(shape, shape[1:]))

    lanes = {
        lane.get("id"): (edge.get("id"), lane)
        for edge in root.iterfind("edge")
        if drivable(edge)
        for lane in edge.findall("lane")
    }
    entries, paths, origin = defaultdict(set), defaultdict(set), {}
    ends = {e.get("id"): e.get("to") for e in root.iterfind("edge")}
    for c in root.iterfind("connection"):
        via, source = c.get("via"), f"{c.get('from')}_{c.get('fromLane')}"
        if via in lanes and source in lanes and not source.startswith(":"):
            junction = ends[c.get("from")]
            entries[junction].add(source)
            origin[via] = junction, c.get("from")
    for c in root.iterfind("connection"):
        first = f"{c.get('from')}_{c.get('fromLane')}"
        if first in origin and c.get("via") in lanes:
            origin[c.get("via")] = origin[first]
    for via, (junction, edge) in origin.items():
        paths[junction].add((edge, via))
    offsets = {}
    for junction, sources in entries.items():
        for source in sources:
            edge, lane = lanes[source]
            left = sum(math.dist(a, b) for a, b in legs(lane))
            room = left - STOP_GAP - 10
            for a, b in legs(lane):
                for other, via in paths[junction]:
                    if other == edge:
                        continue
                    for c, d in legs(lanes[via][1]):
                        t = crossing_at(a, b, c, d)
                        if t is None:
                            continue
                        past = left - t * math.dist(a, b)
                        if 0.5 <= past <= min(MAX_PAST, room):
                            offsets[edge] = max(offsets.get(edge, 0), past)
                left -= math.dist(a, b)
    edges = ET.Element("edges")
    for edge, past in sorted(offsets.items()):
        ET.SubElement(edges, "edge", id=edge, endOffset=f"{past + STOP_GAP:.1f}")
    return edges


def alternate_merges(root):
    roads = {
        e.get("id"): e for e in root.iterfind("edge") if not e.get("function") and drivable(e)
    }
    into, out = defaultdict(set), defaultdict(set)
    for i, e in roads.items():
        into[e.get("to")].add(i)
        out[e.get("from")].add(i)
    feeders = defaultdict(set)
    for c in root.iterfind("connection"):
        if c.get("from") in roads and c.get("to") in roads:
            feeders[c.get("to"), c.get("toLane")].add(c.get("from"))
    nodes = ET.Element("nodes")
    for j in root.iterfind("junction"):
        i = j.get("id")
        if j.get("type") != "priority" or len(into[i]) != 2 or len(out[i]) != 1:
            continue
        ramps = [e for e in into[i] if roads[e].get("type").endswith("_link")]
        target = roads[next(iter(out[i]))]
        if len(ramps) != 1 or target.get("type") not in ("highway.trunk", "highway.primary"):
            continue
        if any(into[i] <= f for (to, _), f in feeders.items() if to == target.get("id")):
            ET.SubElement(nodes, "node", id=i, x=j.get("x"), y=j.get("y"), type="zipper")
    return nodes


def protect_left_turns(root, actions):
    """Do not let yielding drivers wait partway across the opposing lanes.
    Keep the original curved link, permissions, signal and all recovery edits.
    """
    fields = ("from", "to", "fromLane", "toLane")

    def key(link):
        return tuple(link.get(name) for name in fields)

    headings = {}
    for edge in root.iterfind("edge"):
        shape = edge.find("lane").get("shape").split()
        ends = [tuple(map(float, p.split(",")[:2])) for p in (shape[0], shape[1], *shape[-2:])]
        headings[edge.get("id")] = [
            math.atan2(b[1] - a[1], b[0] - a[0]) for a, b in (ends[:2], ends[2:])
        ]

    def reverses(link):
        return math.cos(headings[link.get("from")][1] - headings[link.get("to")][0]) < -0.75

    changed = {key(c) for c in actions}
    count = 0
    for link in root.iterfind("connection"):
        if (
            link.get("from").startswith(":")
            or not (link.get("dir") in ("l", "L") or reverses(link))
            or not link.get("via")
            or key(link) in changed
        ):
            continue
        ET.SubElement(actions, "connection", {f: link.get(f) for f in fields}, contPos="0")
        count += 1
    return count


def convert_args(src, dst):
    types = Path(sumo.__file__).parent / "data" / "typemap"
    maps = ",".join(
        [str(types / ("osmNetconvert" + s + ".typ.xml")) for s in ("", "Pedestrians")]
        + [str(ROOT / "walk.typ.xml")]
    )
    return [
        str(Path(sys.executable).parent / "netconvert"),
        "--osm-files",
        str(src),
        "--output-file",
        str(dst),
        "--type-files",
        maps,
        "--keep-edges.in-geo-boundary",
        BBOX,
        "--keep-edges.by-vclass",
        "passenger,taxi,pedestrian",
        "--geometry.remove",
        "--junctions.join",
        "--junctions.join-exclude",
        ",".join(MEDIAN_STOPS),
        "--junctions.join-dist",
        "16",
        "--osm.sidewalks",
        "--osm.crossings",
        "--osm.turn-lanes",
        "--osm.lane-access",
        "--no-turnarounds.except-turnlane",
        "--tls.guess-signals",
        "--tls.default-type",
        "static",
        "--tls.cycle.time",
        "120",
        "--crossings.guess",
        "--output.original-names",
        "--output.street-names",
        "--osm.annotate-defaults",
        "--proj.utm",
        "--xml-validation",
        "never",
        "--aggregate-warnings",
        "10000",
    ]


def build(raw=None, initial=False):
    WORK.mkdir(parents=True, exist_ok=True)
    snapshot = DATA / "roads.osm.gz"
    if raw:
        osm = extract(ET.parse(raw).getroot())
        snapshot.write_bytes(gzip.compress(ET.tostring(osm, encoding="utf-8"), mtime=0))
    osm = ET.fromstring(gzip.decompress(snapshot.read_bytes()))
    from jamsil.official.apply import through_lanes

    through = {} if initial else through_lanes(osm)
    meta = dict(
        source=SOURCE,
        timestamp=osm.find("meta").get("osm_base"),
        osm=prepare(osm, through),
        through_lanes=[
            dict(name=name, highway=highway, oneway=oneway, lanes=lanes)
            for (name, highway, oneway), lanes in sorted(through.items())
        ],
    )
    src = WORK / "roads.osm"
    ET.ElementTree(osm).write(src, encoding="utf-8")
    extra = []
    if not initial:
        from jamsil.official.apply import patch_osm, patch_signals

        meta["approaches"] = patch_osm(src, WORK / "matched.osm")
        from .junction import configure

        site = next(
            s
            for s in json.loads((ROOT / "official/map.json").read_bytes())["intersections"]
            if s["id"] == "126"
        )
        src = WORK / "junction.osm"
        connections = WORK / "movements.con.xml"
        meta["junction"] = configure(WORK / "matched.osm", src, connections, site)
        nodes = WORK / "junction.nod.xml"
        members = (
            "13703134218 13703134219 732440640 732440644 732440863 732440865 "
            "732441289 7530972929 7530972930 7530972931 9593148736 9593148737"
        )
        nodes.write_text(
            f'<nodes><join nodes="{members}" id="seoul126" type="traffic_light"/></nodes>'
        )
        extra = ["--node-files", str(nodes)]
    net = WORK / "network.net.xml"
    proj = pyproj.datadir.get_data_dir()
    with (WORK / "netconvert.log").open("w") as log:
        subprocess.run(
            convert_args(src, net) + extra,
            check=True,
            stderr=log,
            env=dict(os.environ, PROJ_DATA=proj, PROJ_LIB=proj),
        )
    if not initial:
        import re

        logtext = (WORK / "netconvert.log").read_text()
        skipped = sorted(set(re.findall(r"Ignoring restriction relation '([0-9]+)'", logtext)))
        from .junction import overrides
        from .restrictions import recover

        root = ET.parse(net).getroot()
        actions = overrides(root, ET.parse(connections).getroot())
        deletions, meta["turn_recovery"] = recover(root, osm, skipped)
        actions.extend(deletions)
        meta["exit_lane_model"] = separate_forks(root, actions)
        meta["left_turn_stop_lines"] = protect_left_turns(root, actions)
        meta["ignored_restrictions"] = sorted(
            set(skipped) - set(meta["turn_recovery"]["recovered_ids"])
        )
        meta["median_stops"] = list(MEDIAN_STOPS)
        merges = alternate_merges(root)
        meta["alternate_merges"] = [n.get("id") for n in merges]
        merge_file = WORK / "merges.nod.xml"
        ET.ElementTree(merges).write(merge_file, encoding="utf-8")
        stops = set_back_stops(root)
        meta["stop_lines_set_back"] = {e.get("id"): float(e.get("endOffset")) for e in stops}
        stop_file = WORK / "stops.edg.xml"
        ET.ElementTree(stops).write(stop_file, encoding="utf-8")
        del root
        ET.ElementTree(actions).write(connections, encoding="utf-8")
        corrected = WORK / "junction.net.xml"
        with (WORK / "connections.log").open("w") as log:
            subprocess.run(
                [
                    str(Path(sys.executable).parent / "netconvert"),
                    "--sumo-net-file",
                    str(net),
                    "--connection-files",
                    str(connections),
                    "--node-files",
                    str(merge_file),
                    "--edge-files",
                    str(stop_file),
                    "--tls.rebuild",
                    "--tls.cycle.time",
                    "120",
                    "--no-turnarounds.except-turnlane",
                    "--output-file",
                    str(corrected),
                    "--xml-validation",
                    "never",
                    "--output.original-names",
                    "--output.street-names",
                ],
                check=True,
                stderr=log,
                env=dict(os.environ, PROJ_DATA=proj, PROJ_LIB=proj),
            )
        meta["signals"] = patch_signals(corrected, WORK / "district.net.xml")
        net = WORK / "district.net.xml"
        body = net.read_bytes()
        (DATA / "district.net.xml.gz").write_bytes(
            gzip.compress(body[body.index(b"<net ") :], mtime=0)
        )
        (DATA / "network.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(meta["osm"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--extract", type=Path, help="OSM map download for the documented bbox")
    ap.add_argument(
        "--initial", action="store_true", help="produce an OSM-only intermediate network"
    )
    args = ap.parse_args()
    build(args.extract, args.initial)
