"""Merge verified Jamsil lanes, turns and signal cycles into one 30 km network.

Prepare the network on its own (two sequential netconvert processes, no SUMO):

    moata30/.venv/bin/python -B -m moata30.live_network

The result is cached below moata30/map/live/<key>/ and the existing map cache is
never changed. Only a small area around Jamsil is held as an XML tree. The full
OSM and net files are streamed. A rule is applied only when roads, bearings and
lane counts agree. Otherwise the original network stays and the reason is kept.

C-ITS cycles were estimated from 18-21h messages. Green splits, offsets and phase
order remain model values and do not describe the signals observed at 22h.
"""

import argparse
from collections import defaultdict
from copy import deepcopy
import gzip
import hashlib
from html import unescape
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from xml.etree import ElementTree as ET
from xml.parsers import expat

import osmium
import pyproj

from jamsil import junction
from jamsil.network import protect_left_turns
from jamsil.official import apply as official
from jamsil.official.load import angle_difference
from jamsil.restrictions import recover

from . import live_forks, live_junctions
from .build_map import (
    HERE,
    MAP,
    bundled_extract,
    conversion_flags,
    executable,
    fingerprint,
    map_key,
    prepare_ways,
)
from .roads import passenger

LIVE = MAP / "live"
VERSION = 5
CORE_M = 3500  # Covers the 2.5 km C-ITS selection and its approaches.
OFFICIAL = HERE.parent / "jamsil" / "official"
SNAPSHOT = HERE.parent / "jamsil" / "data" / "roads.osm.gz"
# A change in any of these files needs a new network.
INPUTS = [
    OFFICIAL / "map.json",
    OFFICIAL / "signals.json",
    OFFICIAL / "apply.py",
    Path(junction.__file__),
    Path(live_junctions.__file__),
    Path(live_forks.__file__),
    Path(__file__),
]
KEYS = ("from", "to", "fromLane", "toLane")
# OSM ways of approach, exit ramp and mainline. SUMO suffixes differ by network.
FORKS = {
    "본선A": ("908608594", "908608595", "908608597"),
    "본선B": ("475470487", "46677380", "218683625"),
    "본선C": ("1595174756", "1336757587", "218790197"),
}
DAECHI_WAY = "46618899"  # One Samseong-ro approach at 3048. The other ID varies.
STADIUM_NODES = (
    "13703134218 13703134219 732440640 732440644 732440863 732440865 "
    "732441289 7530972929 7530972930 7530972931 9593148736 9593148737"
).split()
CYCLE_NOTE = "18~21시 C-ITS 관측에서 추정한 주기. 현시 순서·녹색 배분·오프셋은 모형값이며 22시 실측이 아님"


# OSM ----------------------------------------------------------------------


def _element(kind, obj):
    item = ET.Element(kind, id=str(obj.id))
    if kind == "node":
        item.set("lat", f"{obj.location.lat:.7f}")
        item.set("lon", f"{obj.location.lon:.7f}")
    elif kind == "way":
        for node in obj.nodes:
            ET.SubElement(item, "nd", ref=str(node.ref))
    else:
        names = dict(n="node", w="way", r="relation")
        for m in obj.members:
            ET.SubElement(item, "member", type=names[m.type], ref=str(m.ref), role=m.role)
    for key, value in obj.tags:
        ET.SubElement(item, "tag", k=key, v=value)
    return item


def local_osm(source, output, center, radius):
    """Copy roads near Jamsil to a small XML file.

    A sentinel node and way carry IDs above the entire 30 km extract, so that
    the existing 5 km editing functions allocate globally unused IDs.
    """
    lon0, lat0 = center
    height = radius / 110950
    width = radius / (111320 * math.cos(math.radians(lat0)))
    near, top_node, top_way = set(), 0, 0
    for node in osmium.FileProcessor(str(source), osmium.osm.NODE):
        top_node = max(top_node, node.id)
        p = node.location
        if abs(p.lon - lon0) <= width and abs(p.lat - lat0) <= height:
            near.add(node.id)
    ways, refs = {}, set()
    for way in osmium.FileProcessor(str(source), osmium.osm.WAY):
        top_way = max(top_way, way.id)
        if "highway" in way.tags and any(n.ref in near for n in way.nodes):
            ways[str(way.id)] = _element("way", way)
            refs.update(n.ref for n in way.nodes)
    if not ways:
        raise ValueError("잠실 주변 도로가 추출본에 없습니다.")
    root = ET.Element("osm", version="0.6")
    ET.SubElement(root, "node", id=str(top_node + 1), lon=str(lon0), lat=str(lat0))
    for node in osmium.FileProcessor(str(source), osmium.osm.NODE):
        if node.id in refs:
            root.append(_element("node", node))
    ET.SubElement(root, "way", id=str(top_way + 1))
    root.extend(ways.values())
    for relation in osmium.FileProcessor(str(source), osmium.osm.RELATION):
        if relation.tags.get("type") == "restriction" and any(
            m.type == "w" and str(m.ref) in ways for m in relation.members
        ):
            root.append(_element("relation", relation))
    ET.ElementTree(root).write(output, encoding="utf-8", xml_declaration=True)


def _contents(item):
    return [n.get("ref") for n in item.findall("nd")], official.tags(item)


def merge_osm(source, before, after, output):
    """Stream the 30 km extract, replacing only edited local nodes and ways."""
    old = ET.parse(before).getroot()
    new = ET.parse(after).getroot()
    edits = {}
    stats = {}
    for kind in ("way", "node"):
        previous = {e.get("id"): _contents(e) for e in old.findall(kind)}
        changed, added = {}, []
        for item in new.findall(kind):
            key = item.get("id")
            if key not in previous:
                added.append(item)
            elif previous[key] != _contents(item):
                changed[int(key)] = item
        edits[kind] = changed, added
        stats[f"changed_{kind}s"] = len(changed)
        stats[f"new_{kind}s"] = len(added)
    del old, new

    def write_way(item, base=None):
        refs, tags = _contents(item)
        writer.add_way(
            osmium.osm.mutable.Way(
                base=base, id=int(item.get("id")), nodes=list(map(int, refs)), tags=tags
            )
        )

    stage = 0
    replaced = 0
    with osmium.SimpleWriter(str(output), overwrite=True) as writer:

        def advance(target):
            nonlocal stage
            if stage < 1 <= target:
                for item in edits["node"][1]:
                    writer.add_node(
                        osmium.osm.mutable.Node(
                            id=int(item.get("id")),
                            location=(float(item.get("lon")), float(item.get("lat"))),
                            tags=official.tags(item),
                        )
                    )
            if stage < 2 <= target:
                for item in edits["way"][1]:
                    write_way(item)
            stage = max(stage, target)

        for obj in osmium.FileProcessor(str(source)):
            advance(0 if obj.is_node() else 1 if obj.is_way() else 2)
            if obj.is_way() and obj.id in edits["way"][0]:
                write_way(edits["way"][0][obj.id], obj)
                replaced += 1
            elif obj.is_node() and obj.id in edits["node"][0]:
                writer.add(obj.replace(tags=official.tags(edits["node"][0][obj.id])))
                replaced += 1
            else:
                writer.add(obj)
        advance(2)
    if replaced != stats["changed_ways"] + stats["changed_nodes"]:
        raise ValueError("보정한 OSM 도로를 원본 추출본에서 찾지 못했습니다.")
    return stats


def stadium_ways_match(local, snapshot=SNAPSHOT):
    """The exit split uses node positions, so its source geometry must be unchanged."""
    ids = {way for way, _ in junction.EXITS.values()} | {"218899423"}
    ids.update(junction.APPROACHES.values())
    current = {w.get("id"): w for w in local.findall("way") if w.get("id") in ids}
    with gzip.open(snapshot) as source:
        known = {
            w.get("id"): _contents(w)[0]
            for w in ET.parse(source).getroot().findall("way")
            if w.get("id") in ids
        }
    exits = ids - set(junction.APPROACHES.values())
    for key in sorted(ids):
        if key not in current or _contents(current[key])[0] != known.get(key):
            return f"도로 {key}의 OSM 선형이 5km 기준과 다름"
        if key in exits and current[key].find("tag[@k='lanes']") is None:
            return f"진출 도로 {key}의 차로 수 없음"
    return None


def join_members(root):
    """Known intersection nodes that also branch among the retained car roads."""
    degree = defaultdict(int)
    walking = ("footway", "cycleway", "path", "pedestrian", "steps", "track", "bridleway")
    for way in root.findall("way"):
        refs, tags = _contents(way)
        if len(refs) < 2 or tags.get("highway") in (None, "construction", "proposed", *walking):
            continue
        for ref in refs[:-1]:
            degree[ref] += 1
        for ref in refs[1:]:
            degree[ref] += 1
    return [n for n in STADIUM_NODES if degree[n] >= 3]


# SUMO network -------------------------------------------------------------


def survey(path, center, radius=CORE_M):
    """Build a small tree of local edges, controllers and turns from a huge net.

    A turn gets the attribute path, the line netconvert drew through the junction,
    and the lane changes that are closed on that line.
    """
    root = ET.Element("net")
    edges, controls, paths = set(), {}, {}
    stack = []
    origin = requests = None

    def near(text):
        points = text.split()
        return any(
            math.dist(origin, tuple(map(float, p.split(",")[:2]))) <= radius
            for p in (points[0], points[-1])
        )

    def start(name, a):
        nonlocal origin, requests
        if name == "location":
            ET.SubElement(root, name, a)
            x, y = pyproj.Proj(a["projParameter"])(*center)
            dx, dy = map(float, a["netOffset"].split(","))
            origin = x + dx, y + dy
        elif name == "edge" and not a.get("function") or name == "tlLogic":
            stack.append(ET.Element(name, a))
        elif stack:
            stack.append(ET.SubElement(stack[-1], name, a))
        elif name == "lane":  # Only lanes inside junctions are left here.
            if a.get("shape") and near(a["shape"]):
                closed = {k: a[k] for k in live_forks.SIDES if k in a}
                paths[a["id"]] = dict(closed, path=a["shape"])
        elif name == "junction" and a.get("type") != "internal":
            if math.dist(origin, (float(a["x"]), float(a["y"]))) <= radius:
                kept = {k: a[k] for k in ("id", "type", "x", "y", "incLanes") if k in a}
                item = ET.SubElement(root, name, kept)
                # Conflicts are needed only where a signal separates them.
                if a["type"].startswith("traffic_light"):
                    requests = item
        elif name == "request" and requests is not None:
            ET.SubElement(requests, name, {k: a[k] for k in ("index", "foes")})
        elif name == "connection" and a["from"] in edges:
            ET.SubElement(root, name, dict(a, **paths.get(a.get("via"), {})))

    def stop(name):
        nonlocal requests
        if name == "junction":
            requests = None
        if not stack:
            return
        item = stack.pop()
        if stack:
            return
        if name == "tlLogic":
            controls[item.get("id")] = item
        elif any(near(lane.get("shape")) for lane in item.findall("lane")):
            edges.add(item.get("id"))
            root.append(item)

    reader = expat.ParserCreate()
    reader.StartElementHandler, reader.EndElementHandler = start, stop
    with gzip.open(path, "rb") as source:
        reader.ParseFile(source)
    # SUMO writes programs before turns. Drop controllers without a local turn.
    used = {c.get("tl") for c in root.findall("connection")}
    root.extend(v for k, v in controls.items() if k in used)
    return root


def lanes(edge):
    """Passenger lanes from the kerb to the median."""
    return sorted(
        (v for v in edge.findall("lane") if passenger(v.attrib)), key=lambda v: int(v.get("index"))
    )


def origins(edge):
    return {
        way.lstrip("-")
        for p in edge.findall("lane/param[@key='origId']")
        for way in p.get("value", "").split()
    }


def points(edge):
    return [tuple(map(float, p.split(",")[:2])) for p in lanes(edge)[0].get("shape").split()]


def key(link):
    return tuple(link.get(k) for k in KEYS)


def held(reason, **details):
    return dict(applied=False, reason=reason, **details)


def fork_lanes(root, actions):
    """Reserve the outside lane for an exit only if traffic can still go straight."""
    edges = {e.get("id"): e for e in root.findall("edge") if lanes(e)}
    groups = defaultdict(list)
    for link in root.findall("connection"):
        if passenger(link.attrib):
            groups[link.get("from")].append(link)
    report = {}
    for name, (_, ramp, main) in FORKS.items():
        # The ramp and mainline define the fork. The approach ID may have changed
        # between OSM snapshots, so it is evidence in the report only.
        options, reason = [], "접근·진출·본선 연결을 찾지 못함"
        for source, links in groups.items():
            if source not in edges:
                continue
            outside = lanes(edges[source])[0].get("index")

            def target(way):
                return [
                    c for c in links if c.get("to") in edges and way in origins(edges[c.get("to")])
                ]

            exits = [c for c in target(ramp) if c.get("dir") in ("r", "R")]
            through = [c for c in target(main) if c.get("dir") == "s"]
            if not exits or not through or {c.get("to") for c in exits} & {
                c.get("to") for c in through
            }:
                continue
            if not any(c.get("fromLane") == outside for c in exits):
                reason = "진출 연결이 바깥 차로에 없음"
            elif all(c.get("fromLane") == outside for c in through):
                reason = "남는 직진 차로 없음"
            else:
                options.append((source, [c for c in through if c.get("fromLane") == outside]))
        if len(options) != 1:
            report[name] = held("접근 도로 후보가 여러 개" if options else reason)
            continue
        source, removed = options[0]
        for link in removed:
            ET.SubElement(actions, "delete", dict(zip(KEYS, key(link))))
        report[name] = dict(
            applied=True,
            edge=source,
            removed=len(removed),
            same_approach_way=FORKS[name][0] in origins(edges[source]),
        )
    return report


def stadium_links(root, site, actions, ways=None):
    """Connect intersection 126 by verified legs and MAP lane order, if complete.

    ways maps (side, incoming) to OSM ways already verified before conversion.
    Joining nodes can bend the last metres of such a road, so its ID outranks the
    bearing. Lane counts and the shared junction are required either way.
    """
    ways = ways or {}
    location = root.find("location")
    x, y = pyproj.Proj(location.get("projParameter"))(site["lon"], site["lat"])
    dx, dy = map(float, location.get("netOffset").split(","))
    center = x + dx, y + dy
    drivable = [e for e in root.findall("edge") if lanes(e)]
    candidates, seen = {}, {}
    for incoming in (True, False):
        for side, group in site["approaches"].items():
            count = group["lanes"] if incoming else len(site["exits"].get(side, ()))
            if not count:
                return held(f"{side} 진출 차로 자료 없음")
            found = []
            notes = seen.setdefault(f"{side} {'진입' if incoming else '진출'}", [])
            for edge in drivable:
                shape = points(edge)[:: -1 if incoming else 1]
                gap = math.dist(shape[0], center)
                if ways.get((side, incoming)) in origins(edge) and gap <= 120:
                    notes.append(
                        dict(edge=edge.get("id"), lanes=len(lanes(edge)), expected=count,
                             distance_m=round(gap, 1),
                             junction=edge.get("to" if incoming else "from"))
                    )
                    if len(lanes(edge)) == count:
                        found.append(edge)
                    continue
                if gap > 60:
                    continue
                far = next((p for p in shape if math.dist(p, shape[0]) >= 25), shape[-1])
                if math.dist(far, center) <= math.dist(shape[0], center) + 5:
                    continue
                angle = math.degrees(math.atan2(far[0] - shape[0][0], far[1] - shape[0][1]))
                if (
                    angle_difference(angle % 360, group["bearing_deg"]) <= 22
                    and len(lanes(edge)) == count
                ):
                    found.append(edge)
            candidates[side, incoming] = found
    # Every leg needs exactly one matching road at the same junction.
    nodes = {
        e.get("to" if incoming else "from") for (_, incoming), v in candidates.items() for e in v
    }
    complete = []
    for node in sorted(nodes):
        legs = {
            k: [e for e in v if e.get("to" if k[1] else "from") == node]
            for k, v in candidates.items()
        }
        if all(len(v) == 1 for v in legs.values()):
            complete.append((node, {k: v[0] for k, v in legs.items()}))
    if len(complete) != 1:
        counts = {
            f"{side} {'진입' if incoming else '진출'}": len(v)
            for (side, incoming), v in candidates.items()
        }
        return held(
            "네 접근·진출 도로와 차로 수가 한 교차로에서 확인되지 않음",
            candidates=counts,
            verified_ways=seen,
        )
    node, chosen = complete[0]

    def lookup(incoming):
        result = {}
        for side, group in site["approaches"].items():
            # MAP lanes run left to right, SUMO indices right to left.
            ids = group["lane_ids"] if incoming else site["exits"][side]
            edge = chosen[side, incoming]
            for lane_id, lane in zip(reversed(ids), lanes(edge)):
                result[lane_id] = edge.get("id"), lane.get("index")
        return result

    entering, leaving = lookup(True), lookup(False)
    if any(a not in entering or b not in leaving for a, b in site["connections"]):
        return held("신호 연결의 차로 ID를 도로에 대응하지 못함")
    wanted = set()
    for a, b in site["connections"]:
        (source, i), (target, j) = entering[a], leaving[b]
        wanted.add((source, target, i, j))
    sources = {chosen[s, True].get("id") for s in site["approaches"]}
    existing = {
        key(c)
        for c in root.findall("connection")
        if c.get("from") in sources and passenger(c.attrib)
    }
    # A road pair absent from the source may be prohibited. Do not reopen it.
    pairs = {k[:2] for k in existing}
    forbidden = {k for k in wanted if k[:2] not in pairs}
    wanted -= forbidden
    if {k[0] for k in wanted} != sources:
        return held("회전 제한을 유지하면 진출할 수 없는 접근로가 생김")
    changes = [("delete", existing - wanted), ("connection", wanted - existing)]
    for tag, rows in changes:
        for row in sorted(rows):
            ET.SubElement(actions, tag, dict(zip(KEYS, row)))
    return dict(
        applied=True,
        junction=node,
        connections=len(wanted),
        removed=len(changes[0][1]),
        added=len(changes[1][1]),
        restricted_kept=len(forbidden),
    )


def split_opposed(root, logic):
    """Separate the two Daechi approaches only where they share a receiving lane."""
    edges = {e.get("id"): e for e in root.findall("edge") if lanes(e)}
    turns = defaultdict(list)
    for c in root.findall("connection"):
        if c.get("tl") == logic.get("id") and c.get("from") in edges:
            turns[c.get("from")].append(c)

    def arrival(name):
        a, b = points(edges[name])[-2:]
        return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360

    first = [k for k in turns if DAECHI_WAY in origins(edges[k])]
    second = [
        k
        for k in turns
        if len(first) == 1
        and edges[k].get("name")
        and edges[k].get("name") == edges[first[0]].get("name")
        and angle_difference(arrival(k), arrival(first[0])) >= 150
    ]
    if len(first) != 1 or len(second) != 1:
        return held(
            "삼성로 양방향 접근을 신호기에서 확인하지 못함",
            approaches={k: edges[k].get("name") for k in sorted(turns)},
        )
    groups = [turns[first[0]], turns[second[0]]]
    receiving = [{(c.get("to"), c.get("toLane")) for c in g} for g in groups]
    if not receiving[0] & receiving[1]:
        return held("양방향이 공유하는 진입 차로 없음")
    first, second = ({int(c.get("linkIndex")) for c in g} for g in groups)
    phases = logic.findall("phase")
    cycle = sum(float(p.get("duration")) for p in phases)
    for n in range(len(phases)):
        trial = ET.Element("tlLogic")
        trial.extend(deepcopy(phases[n:] + phases[:n]))
        try:
            changed = official.separate_approaches(trial, first, second)
        except ValueError:  # Fractional durations have no verified integer split.
            changed = False
        if not changed:
            continue
        result = trial.findall("phase")
        result = result[len(result) - n :] + result[: len(result) - n]
        if sum(float(p.get("duration")) for p in result) != cycle:
            return held("분리 후 신호 주기가 달라짐")
        for p in phases:
            logic.remove(p)
        logic[0:0] = result
        return dict(applied=True, tls=logic.get("id"), cycle_s=cycle)
    return held("두 접근만 함께 켜지는 녹색 현시 없음")


TL_OPEN = re.compile(rb'\s*<tlLogic\b[^>]*?\sid="([^"]*)"')


def replace_logics(source, output, logics):
    """Copy netconvert output line by line and substitute only selected programs."""
    pending = dict(logics)
    skipping = False
    with gzip.open(source, "rb") as reader, output.open("wb") as raw:
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=5, mtime=0) as writer:
            for line in reader:
                if not skipping and b"<tlLogic" in line:
                    found = TL_OPEN.match(line)
                    name = unescape(found.group(1).decode()) if found else None
                    if name in pending:
                        text = ET.tostring(pending.pop(name), encoding="unicode").strip()
                        writer.write(f"    {text}\n".encode())
                        skipping = True
                if not skipping:
                    writer.write(line)
                elif b"</tlLogic>" in line:
                    skipping = False
    if pending or skipping:
        raise ValueError(f"신호 프로그램을 망에서 교체하지 못함 {sorted(pending)[:5]}")


def signal_programs(root, folder):
    """Reuse the conservative 5 km cycle matching on the local tree."""
    before = {t.get("id"): ET.tostring(t) for t in root.findall("tlLogic")}
    source, output = folder / "local.net.xml", folder / "timed.net.xml"
    ET.ElementTree(root).write(source, encoding="utf-8")
    report = official.patch_signals(source, output)
    root = ET.parse(output).getroot()
    logics = {t.get("id"): t for t in root.findall("tlLogic")}
    match = next((m for m in report["matches"] if m["id"] == "3048"), None)
    if match is None:
        daechi = held("대치사거리 신호기 미매칭")
    elif match.get("separate_approaches"):
        daechi = dict(applied=True, tls=match["tls"], cycle_s=match["cycle_s"])
    else:
        daechi = split_opposed(root, logics[match["tls"]])
    changed = {k: v for k, v in logics.items() if ET.tostring(v) != before[k]}
    for m in report["matches"]:
        total = sum(float(p.get("duration")) for p in logics[m["tls"]].findall("phase"))
        if total != m["cycle_s"]:
            raise ValueError(f"신호 주기 불일치 {m['id']}")
    return changed, report, daechi


def safe_programs(root, folder, cores):
    """Match C-ITS cycles, join linked cores, then add clearance to all others.

    Clearance never changes a cycle. Linked cores keep a measured cycle if every
    stage fits, and the report says so if not. Returns the programs that differ from the converted network, the two reports
    of signal_programs and the evidence of what was timed here.
    """
    before = {t.get("id"): ET.tostring(t) for t in root.findall("tlLogic")}
    primed = live_junctions.prime_cycles(
        root, cores, official.reference("map"), official.reference("signals")
    )
    changed, report, daechi = signal_programs(root, folder)
    logics = {t.get("id"): t for t in root.findall("tlLogic")} | changed
    matched = {m["tls"]: m["cycle_s"] for m in report["matches"]}
    for name in [k for k in primed if k not in matched]:
        # The intermediate cycle has no meaning without the measured one.
        logics[name] = ET.fromstring(before[name])
        del primed[name]
    # A common plan has its own clearing times. Changing one signal would break it.
    joint, linked = live_junctions.coordinate_cores(root, logics, cores, matched)
    others = {k: v for k, v in logics.items() if k not in joint}
    clearance = live_junctions.add_clearance(root, others)
    logics.update(joint)
    changed = {k: v for k, v in logics.items() if ET.tostring(v) != before[k]}
    timing = dict(primed_cycles=primed, coordinated_cores=linked, clearance=clearance)
    return changed, report, daechi, timing


# Build --------------------------------------------------------------------


def convert(folder, log, *args):
    proj = pyproj.datadir.get_data_dir()
    with (folder / log).open("w") as output:
        subprocess.run(
            [executable("netconvert"), *args],
            cwd=folder,
            stdout=output,
            stderr=subprocess.STDOUT,
            check=True,
            env=dict(os.environ, PROJ_DATA=proj, PROJ_LIB=proj),
        )


def failure(folder, log):
    lines = (folder / log).read_text(errors="replace").splitlines()
    return [v[:300] for v in lines if v.startswith("Error")][-3:] or [v[:300] for v in lines[-2:]]


def source_extract(settings, key_):
    found = bundled_extract(key_)
    if found:
        path, info = found
        return path, dict(
            source=info["source"],
            raw_sha256=info["raw_sha256"],
            osm_sha256=info["osm_sha256"],
            extract=info["extract"],
        )
    path, meta = MAP / "radius30km.osm.pbf", MAP / "source.json"
    if path.exists() and meta.exists():
        info = json.loads(meta.read_bytes())
        same = all(info["key"][k] == key_[k] for k in ("center", "radius_m", "extract_format"))
        if same and fingerprint(path) == info["osm_sha256"]:
            return path, {k: info[k] for k in ("source", "raw_sha256", "osm_sha256", "extract")}
    raise ValueError("설정과 맞는 도로 추출본이 없습니다. 먼저 make moata30-prepare 를 실행하세요.")


def cache_key(settings):
    version = subprocess.check_output(
        [executable("netconvert"), "--version"], text=True
    ).splitlines()[0]
    base = map_key(settings, version)
    path, info = source_extract(settings, base)
    inputs = {p.name: fingerprint(p) for p in INPUTS}
    return path, info, dict(
        base, osm_sha256=info["osm_sha256"], live_version=VERSION, inputs=inputs
    )


def build(settings, source, info, key_, folder):
    point = settings["center"]
    center = point["lon"], point["lat"]
    sites = official.reference("map")
    site = next(s for s in sites if s["id"] == "126")
    print("1/5 도로 태그와 잠실 접근 차로 보정", flush=True)
    prepared = folder / "prepared.osm.gz"
    estimates = prepare_ways(source, prepared, key_["speeds"])
    local, matched, edited = (folder / n for n in ("local.osm", "matched.osm", "edited.osm"))
    local_osm(prepared, local, center, CORE_M)
    original = ET.parse(local).getroot()
    exit_reason = stadium_ways_match(original)
    approaches = official.patch_osm(local, matched)
    ways = {}
    if exit_reason is None:
        layout = junction.configure(matched, edited, folder / "unused.con.xml", site)
        ways = {(s, True): v.split("#")[0] for s, v in layout["approaches"].items()}
        ways.update({(s, False): v.split("#")[0] for s, v in layout["exits"].items()})
    else:
        edited = matched
    merged = folder / "merged.osm.gz"
    osm_changes = merge_osm(prepared, local, edited, merged)

    print("2/5 30km 도로망 1차 변환", flush=True)
    first = folder / "first.net.xml.gz"
    args = ["--osm-files", merged.name, "-o", first.name, *conversion_flags()]
    warnings = []
    members = join_members(ET.parse(edited).getroot()) if exit_reason is None else []
    if len(members) > 1:
        (folder / "join.nod.xml").write_text(
            f'<nodes><join nodes="{" ".join(members)}" id="seoul126" type="traffic_light"/></nodes>'
        )
        try:
            convert(folder, "first.log", *args, "--node-files", "join.nod.xml")
        except subprocess.CalledProcessError:
            warnings.append(dict(step="종합운동장 교차로 결합", log=failure(folder, "first.log")))
            print("종합운동장 결합 실패. 결합 지정 없이 다시 변환", flush=True)
            convert(folder, "first.log", *args)
    else:
        convert(folder, "first.log", *args)

    print("3/5 잠실 회전·진출 차로 확인", flush=True)
    root = survey(first, center)
    actions = ET.Element("connections")
    stadium = stadium_links(root, site, actions, ways)
    if exit_reason and not stadium["applied"]:
        stadium["exit_ways"] = exit_reason
    forks = fork_lanes(root, actions)
    known = {r.get("id") for r in original.findall("relation")}
    log = (folder / "first.log").read_text(errors="replace")
    ignored = set(re.findall(r"Ignoring restriction relation '([0-9]+)'", log)) & known
    deletions, turns = recover(root, original, ignored)
    present = {key(a) for a in actions}
    actions.extend(a for a in deletions if key(a) not in present)
    nodes, conflicts = live_junctions.plan(root, actions)
    stop_lines = protect_left_turns(root, actions)
    turnarounds = live_junctions.stop_turnarounds(live_junctions.Roads(root), actions)
    # Last, because the stop line rules skip every turn that already has an edit.
    changes = live_forks.plan(root, actions)
    uturns = {key(c) for c in root.findall("connection") if c.get("dir") == "t"}
    planned = [(a.tag, key(a), a.get("contPos")) for a in actions]
    del root, original
    ET.ElementTree(actions).write(folder / "turns.con.xml", encoding="utf-8")
    ET.ElementTree(nodes).write(folder / "junctions.nod.xml", encoding="utf-8")

    print("4/5 회전·교차로 보정을 반영해 2차 변환", flush=True)
    second = folder / "second.net.xml.gz"
    args = [
        "--sumo-net-file",
        first.name,
        "--connection-files",
        "turns.con.xml",
        "--tls.rebuild",
        "--tls.default-type",
        "static",
        "--no-turnarounds.except-turnlane",
        "--output.street-names",
        "--output.original-names",
        "--xml-validation",
        "never",
        "-o",
        second.name,
    ]
    # A rejected junction edit must not cost the verified turn corrections.
    attempts = [["--node-files", "junctions.nod.xml"]] if len(nodes) else []
    if planned:
        attempts.append([])
    for extra in attempts:
        try:
            convert(folder, "second.log", *args, *extra)
            break
        except subprocess.CalledProcessError:
            reason = failure(folder, "second.log")
            second.unlink(missing_ok=True)
            step = "교차로 신호·형상 2차 변환" if extra else "회전·진출 차로 2차 변환"
            warnings.append(dict(step=step, log=reason))
            print(f"{step} 실패", *reason, flush=True)
    if attempts and not second.exists():
        print("회전 보정 없이 1차 망을 사용", flush=True)
        stadium = held("2차 변환 실패")
        forks = {k: held("2차 변환 실패") for k in forks}
        turns = dict(turns, recovered_ids=[])
        stop_lines, turnarounds, planned = 0, 0, []
    if second.exists():
        first.unlink()
    else:
        first.replace(second)
    root = survey(second, center)
    # Report what the resulting network contains, rather than the requested edits.
    links = {key(c): c for c in root.findall("connection")}
    missing = [
        dict(action=tag, connection=list(k))
        for tag, k, position in planned
        if (tag == "delete") == (k in links)
    ]
    stopped = {
        k
        for _, k, position in planned
        if position is not None and k in links and float(links[k].get("contPos", "-1")) == 0
    }
    if missing:
        warnings.append(dict(step="요청한 회전 연결 미반영", count=len(missing), rows=missing[:20]))
    conflicts = live_junctions.confirm(root, conflicts)
    closed, still_open = live_forks.confirm(root, changes)
    conflicts.update(fork_lane_changes=closed, held_fork_lane_changes=still_open)
    unmet = {
        k: [r for r in v if not r["applied"]]
        for k, v in conflicts.items()
        if not k.startswith("held_")
    }
    if any(unmet.values()):
        rows = {k: v[:10] for k, v in unmet.items() if v}
        warnings.append(dict(step="교차로 상충 보정 미반영", rows=rows))
    risks = {
        r["junction"]: r["conflicts_after"]
        for r in conflicts["long_forks"] + conflicts["held_forks"]
        if r["conflicts_after"]
    }
    if risks:
        # The original layout stays there, so cars may still touch side by side.
        warnings.append(dict(step="긴 분기의 겹치는 경로 잔여", count=len(risks), pairs=risks))
    if still_open:
        rows = still_open[:20]
        warnings.append(dict(step="분기 안 차로 변경 제한 보류", count=len(still_open), rows=rows))
    cores = {r["junction"] for r in conflicts["signal_cores"] if r["applied"]}

    print("5/5 신호 주기 적용과 저장", flush=True)
    changed, signals, daechi, timing = safe_programs(root, folder, cores)
    unsafe = [
        r for r in timing["coordinated_cores"] if not r["applied"] or not r["measured_kept"]
    ]
    if unsafe:
        warnings.append(dict(step="연결된 교차로 신호 연동 확인 필요", rows=unsafe))
    final = folder / "jamsil-live.net.xml.gz"
    replace_logics(second, final, changed)
    measured = sum(bool(s.get("cycle_s")) for s in official.reference("signals").values())
    legs = sum(len(s["approaches"]) for s in sites)
    return dict(
        key=key_,
        **info,
        provider="© OpenStreetMap contributors via Geofabrik · 서울특별시 C-ITS",
        license="https://www.openstreetmap.org/copyright",
        estimates=estimates,
        live_version=VERSION,
        net_sha256=fingerprint(final),
        osm_changes=osm_changes,
        adjustments=dict(
            approaches=dict(
                sites=len(sites),
                available=legs,
                applied=approaches["matched"],
                changed=approaches["changed"],
                excluded=legs - approaches["matched"],
                excluded_reason="유일한 단방향 간선 접근로와 방위·위치가 일치하지 않거나 분할 불가",
                matches=approaches["matches"],
                signals_added=approaches["signal_nodes"],
            ),
            signals=dict(
                available=measured,
                applied=signals["matched"],
                changed=signals["changed"],
                excluded=measured - signals["matched"],
                excluded_reason="신호기 위치 미매칭·모호 또는 녹색 조정 허용 범위 초과",
                matches=signals["matches"],
                note=CYCLE_NOTE,
            ),
            stadium_126=stadium,
            exit_lanes=forks,
            left_turn_stop_lines=dict(requested=stop_lines, confirmed=len(stopped - uturns)),
            uturn_stop_lines=dict(requested=turnarounds, confirmed=len(stopped & uturns)),
            recovered_restrictions=turns["recovered_ids"],
            daechi_3048=daechi,
            junction_conflicts=dict(
                conflicts,
                **timing,
                note="교차로 신호 위치·연동·비움 시간, 분기 차로 배정과 차로 변경 제한은 상충을 막기 위한 모형값이며 22시 실측이 아님",
            ),
        ),
        warnings=warnings,
    )


def ensure_live_map(settings, force=False):
    """Return (network path, manifest) for a verified cache or a new build."""
    source, info, key_ = cache_key(settings)
    name = hashlib.sha256(json.dumps(key_, sort_keys=True).encode()).hexdigest()[:12]
    target = LIVE / name
    net, manifest = target / "jamsil-live.net.xml.gz", target / "manifest.json"
    if net.exists() and manifest.exists():
        data = json.loads(manifest.read_bytes())
        if data["key"] == key_ and fingerprint(net) == data["net_sha256"]:
            if not force:
                return net, data
        elif not force:
            raise ValueError(f"보정 도로망의 해시가 기록과 다릅니다. 확인 후 다시 만드세요: {target}")
        # Earlier runs may refer to this file, so a rebuild gets its own folder.
        number = 2
        while (LIVE / f"{name}-{number}").exists():
            number += 1
        target = LIVE / f"{name}-{number}"
    elif target.exists():
        raise ValueError(f"완성되지 않은 도로망 폴더를 확인하세요: {target}")
    LIVE.mkdir(parents=True, exist_ok=True)
    work = LIVE / f"building-{name}-{os.getpid()}"
    work.mkdir()
    # Logs and inputs survive a failure for diagnosis. A completed build keeps
    # only its network, edits and logs.
    data = build(settings, source, info, key_, work)
    for item in work.iterdir():
        if item.name not in (
            "jamsil-live.net.xml.gz",
            "turns.con.xml",
            "junctions.nod.xml",
            "first.log",
            "second.log",
        ):
            item.unlink()
    (work / "manifest.json").write_text(
        json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8"
    )
    shutil.move(str(work), str(target))
    return target / net.name, data


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--settings", type=Path, default=HERE / "settings.json")
    parser.add_argument("--rebuild", action="store_true", help="기존 결과를 남기고 새 폴더에 생성")
    args = parser.parse_args()
    path, data = ensure_live_map(json.loads(args.settings.read_bytes()), args.rebuild)
    brief = {
        k: {n: v for n, v in row.items() if n not in ("matches", "signals_added")}
        if isinstance(row, dict)
        else row
        for k, row in data["adjustments"].items()
    }
    found = brief["junction_conflicts"]
    brief["junction_conflicts"] = {
        **{k: len(v) for k, v in found.items() if isinstance(v, list)},
        **{f"clearance_{k}": len(v) for k, v in found["clearance"].items()},
    }
    print(json.dumps(brief, ensure_ascii=False, indent=2))
    for warning in data["warnings"]:
        print("경고", json.dumps(warning, ensure_ascii=False))
    print(path, data["net_sha256"])


if __name__ == "__main__":
    main()
