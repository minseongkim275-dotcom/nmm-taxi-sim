"""Connect the four stop lines of Seoul intersection 126 using MAP lane identifiers."""

from copy import deepcopy
from xml.etree import ElementTree as ET

# Index into the original OSM shape where the turn recovery section ends.
# These are modelling boundaries, not observed taper positions.
EXITS = {
    "N": ("475475358", 3),
    "E": ("218899413", 4),
    "S": ("1078761924", 2),
    "W": ("218899419", 4),
}
SLIP = "1078761923#0"
APPROACHES = {"N": "59097437", "E": "476471362", "S": "218857634", "W": "59097448"}


def separate_exit(way, index, count, next_id):
    nodes = way.findall("nd")
    rest = None
    if index < len(nodes) - 1:
        rest = deepcopy(way)
        rest.set("id", str(next_id))
        for n in rest.findall("nd")[:index]:
            rest.remove(n)
        for n in nodes[index + 1 :]:
            way.remove(n)
    way.find("tag[@k='lanes']").set("v", str(count))
    return rest


def links(site, approaches, exits):
    def ids(roads, lookup):
        # MAP groups are ordered left to right. SUMO lane 0 is the sidewalk.
        return {
            key: (road, str(i))
            for side, road in roads.items()
            for i, key in enumerate(reversed(lookup(side)), 1)
        }

    incoming = ids(approaches, lambda side: site["approaches"][side]["lane_ids"])
    outgoing = ids(exits, lambda side: site["exits"][side])
    result = ET.Element("connections")
    for a, b in site["connections"]:
        source, start = incoming[a]
        target, end = outgoing[b]
        ET.SubElement(
            result, "connection", {"from": source, "to": target, "fromLane": start, "toLane": end}
        )
    return result


def configure(src, dst, connection_file, site):
    tree = ET.parse(src)
    root = tree.getroot()
    ways = {w.get("id"): w for w in root.findall("way")}
    next_id = max(map(int, ways)) + 1
    split_at = next(i for i, item in enumerate(root) if item.tag == "relation")
    exits = {}
    for side, (way_id, index) in EXITS.items():
        way = ways[way_id]
        rest = separate_exit(way, index, len(site["exits"][side]), next_id)
        if rest is not None:
            # A restriction on the far end still refers to the original ID.
            way.set("id", str(next_id))
            rest.set("id", way_id)
            root.insert(split_at, rest)
            next_id += 1
        exits[side] = way.get("id") + ("#2" if side == "W" else "#1")
    # The first southbound way ends immediately at the slip road. Keep
    # the departure lanes to the next mapped crosswalk instead of forcing
    # five lanes to merge in less than one metre.
    south = ways["218899423"]
    rest = separate_exit(south, 1, len(site["exits"]["S"]), next_id)
    root.insert(split_at, rest)
    approaches = {s: key + ("#1" if s == "N" else "#0") for s, key in APPROACHES.items()}
    movements = links(site, approaches, exits)
    ET.ElementTree(movements).write(connection_file, encoding="utf-8")
    tree.write(dst, encoding="utf-8")
    return dict(approaches=approaches, exits=exits, connections=len(movements))


def overrides(net, desired):
    """netconvert merges connection files. Explicitly delete all extra lane turns."""

    def key(c):
        return tuple(c.get(k) for k in ("from", "to", "fromLane", "toLane"))

    wanted = {key(c) for c in desired}
    approaches = {c[0] for c in wanted}
    existing = {
        key(c)
        for c in net.iterfind("connection")
        if (c.get("from") in approaches and c.get("fromLane") != "0")
        or (c.get("from") == SLIP and c.get("dir") != "r")
    }
    result = ET.Element("connections")
    for action, changes in [("delete", existing - wanted), ("connection", wanted - existing)]:
        for values in sorted(changes):
            ET.SubElement(result, action, dict(zip(("from", "to", "fromLane", "toLane"), values)))
    return result
