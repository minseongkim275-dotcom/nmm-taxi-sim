"""Conservative, reversible joins between C-ITS, OSM ways and SUMO signal controllers."""

import json
import math
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
from xml.etree import ElementTree as ET

from .load import HERE, CENTER, angle_difference


def reference(name):
    return json.loads((HERE / (name + ".json")).read_text(encoding="utf-8"))["intersections"]


def xy(lon, lat):
    return ((float(lon) - CENTER[0]) * 88200, (float(lat) - CENTER[1]) * 111200)


def write(tree, source, destination):
    if Path(source).resolve() == Path(destination).resolve():
        raise ValueError("Write the adjusted network to a separate path")
    tree.write(destination, encoding="utf-8", xml_declaration=True)


def tags(element):
    return {t.get("k"): t.get("v") for t in element.findall("tag")}


def approach_on_way(points, sites):
    """Require one near-centre endpoint and a single compatible approach bearing."""
    end = points[-1]
    back = next((p for p in reversed(points[:-1]) if math.dist(p, end) >= 30), points[0])
    if math.dist(back, end) < 18:
        return None
    bearing = math.degrees(math.atan2(back[0] - end[0], back[1] - end[1])) % 360
    candidates = []
    for site, center in sites:
        distance = math.dist(end, center)
        if distance > 23 or math.dist(back, center) < distance + 10:
            continue
        for side, group in site["approaches"].items():
            if angle_difference(bearing, group["bearing_deg"]) <= 22:
                candidates.append((site["id"], side, group["lanes"], round(distance, 1)))
    return candidates[0] if len(candidates) == 1 else None


def approach_start(points):
    # Do not extend turn bays over a long upstream link. Reuse a real shape
    # point so the boundary cannot detach a crossing or break a shared node.
    length = 0
    for i in range(len(points) - 2, -1, -1):
        length += math.dist(points[i], points[i + 1])
        if length >= 40:
            return i if length <= 110 else None
    return 0


def stadium_split(root, way, shape, nodes):
    """Add one point on the existing south approach when its OSM nodes are too far apart."""
    refs = way.findall("nd")
    length = 0
    for i in range(len(shape) - 2, -1, -1):
        gap = math.dist(shape[i], shape[i + 1])
        if length + gap > 80:
            fraction = (80 - length) / gap
            a, b = (nodes[refs[j].get("ref")] for j in (i, i + 1))
            key = str(max(map(int, nodes)) + 1)
            point = ET.Element("node", id=key)
            for axis in ("lat", "lon"):
                coord = float(b.get(axis)) + fraction * (float(a.get(axis)) - float(b.get(axis)))
                point.set(axis, f"{coord:.9f}")
            root.insert(next(j for j, item in enumerate(root) if item.tag == "way"), point)
            way.insert(list(way).index(refs[i + 1]), ET.Element("nd", ref=key))
            return i + 1
        length += gap
    return None


def add_controls(nodes, positions, degree, sites, signals):
    """Add a signal only at a road junction near a measured controller."""
    added = []
    junctions = {i: positions[i] for i, n in degree.items() if n >= 3}
    occupied = [
        positions[i] for i, node in nodes.items() if tags(node).get("highway") == "traffic_signals"
    ]
    for site, center in sites:
        if not signals.get(site["id"], {}).get("cycle_s"):
            continue
        if any(math.dist(center, p) < 26 for p in occupied):
            continue
        near = sorted(
            (math.dist(center, p), i)
            for i, p in junctions.items()
            if abs(center[0] - p[0]) <= 22 and abs(center[1] - p[1]) <= 22
        )
        if not near or near[0][0] > 22:
            continue
        distance, i = near[0]
        if "highway" in tags(nodes[i]):
            continue
        ET.SubElement(nodes[i], "tag", k="highway", v="traffic_signals")
        occupied.append(positions[i])
        added.append(dict(id=site["id"], node=i, distance_m=round(distance, 1)))
    return added


def patch_osm(src_osm, dst_osm, intersections=None):
    """Apply uniquely matched incoming lane counts before netconvert builds links."""
    sites = reference("map") if intersections is None else intersections
    signals = reference("signals") if intersections is None else {}
    located = [(s, xy(s["lon"], s["lat"])) for s in sites]
    by_id = {s["id"]: s for s in sites}
    tree = ET.parse(src_osm)
    root = tree.getroot()
    nodes = {node.get("id"): node for node in root.findall("node")}
    positions = {i: xy(node.get("lon"), node.get("lat")) for i, node in nodes.items()}
    protected = {m.get("ref") for m in root.findall("relation/member") if m.get("type") == "way"}
    degree = Counter()
    possible = defaultdict(list)
    ways = root.findall("way")
    last_id = max(int(w.get("id")) for w in ways)
    for way in ways:
        values = tags(way)
        if values.get("highway") not in ("primary", "secondary", "tertiary", "trunk"):
            continue
        if any(values.get(k, "no") not in ("no", "0") for k in ("bridge", "tunnel", "layer")):
            continue
        refs = [n.get("ref") for n in way.findall("nd")]
        if len(refs) < 2 or not all(i in positions for i in refs):
            continue
        degree.update(refs[:-1])
        degree.update(refs[1:])
        if values.get("oneway") not in ("yes", "1", "true"):
            continue
        shape = [positions[i] for i in refs]
        match = approach_on_way(shape, located)
        if match:
            key, side, lanes, distance = match
            possible[key, side].append((way, values, shape, lanes, distance))
    matches = []
    added_ways = []
    for (key, side), candidates in possible.items():
        if len(candidates) != 1:
            continue
        way, values, shape, lanes, distance = candidates[0]
        old = values.get("lanes")
        changed = old != str(lanes)
        group = by_id[key]["approaches"][side]
        turns = group.get("turns", [])
        lane_ids = group.get("lane_ids", [])
        # The stadium uses explicit MAP lane connections in junction.py.
        # Empty OSM turn slots would silently assign a straight connection.
        unknown = [i for i, turn in zip(lane_ids, turns) if turn is None]
        if changed:
            if not 1 <= lanes <= 12 or any(
                ":lanes" in tag or tag.startswith("lanes:") for tag in values
            ):
                continue
            index = approach_start(shape)
            if (
                index is None
                and (key, side, way.get("id")) == ("126", "S", "218857634")
                and way.get("id") not in protected
            ):
                index = stadium_split(root, way, shape, nodes)
            if index is None or (index and way.get("id") in protected):
                continue
            if index:
                last_id += 1
                upstream = deepcopy(way)
                upstream.set("id", str(last_id))
                for n in upstream.findall("nd")[index + 1 :]:
                    upstream.remove(n)
                for n in way.findall("nd")[:index]:
                    way.remove(n)
                added_ways.append(upstream)
            tag = way.find("tag[@k='lanes']")
            if tag is None:
                tag = ET.SubElement(way, "tag", k="lanes")
            tag.set("v", str(lanes))
        matches.append(
            dict(
                id=key,
                side=side,
                way=way.get("id"),
                lanes=lanes,
                previous=old,
                changed=changed,
                distance_m=distance,
                unassigned_lane_ids=unknown,
            )
        )
    # Keep all ways before turn-restriction relations.
    split_at = next((i for i, item in enumerate(root) if item.tag == "relation"), len(root))
    root[split_at:split_at] = added_ways
    added = add_controls(nodes, positions, degree, located, signals)
    write(tree, src_osm, dst_osm)
    return dict(
        changed=sum(m["changed"] for m in matches),
        matched=len(matches),
        matches=matches,
        split_ways=len(added_ways),
        signals_added=len(added),
        signal_nodes=added,
    )


def retime(phases, target):
    """Scale only the generated steady greens. Keep network states and clearances intact."""
    durations = [float(p.get("duration")) for p in phases]
    flexible = [
        i
        for i, p in enumerate(phases)
        if set(p.get("state")) & set("gG") and not set(p.get("state")) & set("yuY")
    ]
    if not flexible or any(not d.is_integer() for d in durations):
        return None
    total = int(sum(durations))
    green = sum(durations[i] for i in flexible)
    factor = (green + target - total) / green
    if not 0.65 <= factor <= 2:
        return None
    lengths = [int(d) for d in durations]
    for i in flexible:
        lengths[i] = math.floor(durations[i] * factor)
    order = sorted(flexible, key=lambda i: durations[i] * factor - lengths[i], reverse=True)
    for i in order[: target - sum(lengths)]:
        lengths[i] += 1
    if any(lengths[i] < min(6, durations[i]) for i in flexible):
        return None
    for i in flexible:
        phases[i].set("duration", str(lengths[i]))
    return total


def controllers(root):
    # A joined SUMO controller may be named differently from its junctions.
    from sumolib.net import Net

    net = Net()
    net.setLocation(**root.find("location").attrib)
    junctions = {
        j.get("id"): (float(j.get("x")), float(j.get("y")))
        for j in root.findall("junction")
        if j.get("type", "").startswith("traffic_light")
    }
    target = {e.get("id"): e.get("to") for e in root.findall("edge")}
    owners = defaultdict(set)
    for link in root.findall("connection"):
        node = target.get(link.get("from"))
        if link.get("tl") and node in junctions:
            owners[link.get("tl")].add(node)
    for logic in root.findall("tlLogic"):
        lid = logic.get("id")
        ids = owners[lid] or ({lid} if lid in junctions else set())
        if not ids or logic.get("type") != "static":
            continue
        points = [junctions[i] for i in sorted(ids)]
        center = tuple(sum(v) / len(points) for v in zip(*points))
        if max(math.dist(p, center) for p in points) <= 55:
            yield logic, xy(*net.convertXY2LonLat(*center))


def separate_approaches(logic, first, second):
    """Split a shared leading green without changing the cycle or later pedestrian phase."""
    phases = logic.findall("phase")
    if len(phases) < 2 or not first or not second or first & second:
        return False
    green, yellow = phases[:2]
    state = green.get("state")
    active = {i for i, light in enumerate(state) if light in "Gg"}
    if (
        not set(state) <= set("Ggr")
        or active != first | second
        or yellow.get("state") != "".join("y" if i in active else "r" for i in range(len(state)))
    ):
        return False
    clearance = 2
    amber = int(yellow.get("duration"))
    available = int(green.get("duration")) - amber - clearance
    if available < 12:
        return False
    half = available // 2

    def phase(mask, duration, lights):
        filtered = "".join(light if i in mask else "r" for i, light in enumerate(lights))
        return ET.Element("phase", duration=str(duration), state=filtered)

    logic.remove(green)
    logic.remove(yellow)
    logic[0:0] = [
        phase(first, half, state),
        phase(first, amber, yellow.get("state")),
        phase(set(), clearance, state),
        phase(second, available - half, state),
        phase(second, amber, yellow.get("state")),
    ]
    return True


def patch_signals(src_net, dst_net, intersections=None, signals=None):
    """Transfer only a robust evening cycle estimate, without guessing a measured phase order."""
    sites = reference("map") if intersections is None else intersections
    signals = reference("signals") if signals is None else signals
    located = {s["id"]: xy(s["lon"], s["lat"]) for s in sites}
    tree = ET.parse(src_net)
    matches = []
    candidates = []
    for logic, center in controllers(tree.getroot()):
        nearby = sorted((math.dist(center, p), key) for key, p in located.items())
        if not nearby or nearby[0][0] > 30:
            continue
        distance, key = nearby[0]
        if len(nearby) > 1 and nearby[1][0] - distance < 5:
            continue
        cycle = signals.get(key, {}).get("cycle_s")
        if cycle:
            candidates.append((distance, key, logic, cycle))
    used = set()
    for distance, key, logic, cycle in sorted(candidates, key=lambda c: c[0]):
        if key in used:
            continue
        original = retime(logic.findall("phase"), cycle)
        if original is None:
            continue
        used.add(key)
        matches.append(
            dict(
                id=key,
                tls=logic.get("id"),
                distance_m=round(distance, 1),
                previous_s=original,
                cycle_s=cycle,
                changed=cycle != original,
            )
        )
        if key == "3048":
            # At Daechi, opposing turns from Samseong-ro merge onto the same
            # single receiving lane. Keep each approach's parallel cycleway.
            links = tree.findall(f"connection[@tl='{logic.get('id')}']")

            def indices(road, cycleway):
                return {int(c.get("linkIndex")) for c in links if c.get("from") in (road, cycleway)}

            if separate_approaches(
                logic,
                indices("46618899#11", "1456612446#8"),
                indices("1595174763#5", "-1456612446#9"),
            ):
                matches[-1]["separate_approaches"] = True
    write(tree, src_net, dst_net)
    return dict(changed=sum(m["changed"] for m in matches), matched=len(matches), matches=matches)
