"""Recover a specific netconvert omission: a U-turn via a merged median link.

An OSM via way can disappear inside a SUMO junction. Only remove an existing,
unambiguous lane movement when the original topology and the SUMO direction
both identify that exact U-turn. Unknown or conditional rules stay unresolved.
"""

from collections import Counter
from xml.etree import ElementTree as ET


def _pair(relation):
    return tuple(
        tuple(m.get("ref") for m in relation.findall(f"member[@role='{role}']"))
        for role in ("from", "to")
    )


def _collapsed_turn(relation, ways):
    tags = [(t.get("k"), t.get("v")) for t in relation.findall("tag")]
    if len(tags) != 2 or set(tags) != {("type", "restriction"), ("restriction", "no_u_turn")}:
        return None
    refs, extra = {}, []
    for member in relation.findall("member"):
        role = member.get("role", "")
        if role in ("from", "via", "to") and member.get("type") == "way" and role not in refs:
            refs[role] = member.get("ref")
        elif role == "" and member.get("type") == "node":
            extra.append(member.get("ref"))
        else:
            return None
    if len(set(refs.values())) != 3 or not all(key in ways for key in refs.values()):
        return None
    source, via, target = (ways[refs[k]] for k in ("from", "via", "to"))
    for way in (source, target):
        if way.find("tag[@k='oneway'][@v='yes']") is None or len(way.findall("nd")) < 2:
            return None
    nodes = [n.get("ref") for n in via.findall("nd")]
    if len(nodes) != 2 or len(set(nodes)) != 2:
        return None
    # Some relations also repeat a via endpoint as a role-less node.
    if extra and (len(extra) != 1 or extra[0] not in nodes):
        return None
    if source.findall("nd")[-1].get("ref") != nodes[0] or target.find("nd").get("ref") != nodes[1]:
        return None
    return refs, set(nodes)


def _general_traffic(element):
    allowed = set(element.get("allow", "all").split())
    forbidden = set(element.get("disallow", "").split())
    classes = {"passenger", "taxi"}
    return ("all" in allowed or classes <= allowed) and not (classes | {"all"}) & forbidden


def _movement(root, edges, refs, nodes):
    candidates = []
    for c in root.iterfind("connection"):
        if c.get("dir") != "t" or not _general_traffic(c):
            continue
        a, b = edges.get(c.get("from")), edges.get(c.get("to"))
        if a is None or b is None:
            continue
        junction = a.get("to", "")
        if junction != b.get("from") or not junction.startswith("cluster_"):
            continue
        if not nodes.issubset(junction.split("_")):
            continue
        for edge, role in ((a, "from"), (b, "to")):
            index = c.get(role + "Lane")
            lane = edge.find(f"lane[@index='{index}']")
            if lane is None or not _general_traffic(lane):
                break
            origins = lane.findall("param[@key='origId']")
            if len(origins) != 1 or origins[0].get("value") != refs[role]:
                break
        else:
            candidates.append(c)
    return candidates[0] if len(candidates) == 1 else None


def recover(root, osm, ignored):
    """Return connection-file deletion elements and a JSON-safe audit record."""
    relations = {r.get("id"): r for r in osm.iterfind("relation")}
    pairs = Counter(_pair(r) for r in relations.values())
    ways = {w.get("id"): w for w in osm.iterfind("way")}
    edges = {e.get("id"): e for e in root.iterfind("edge") if not e.get("function")}
    actions, recovered, skipped = [], [], {}
    for key in sorted(set(map(str, ignored))):
        relation = relations.get(key)
        turn = _collapsed_turn(relation, ways) if relation is not None else None
        if turn is None:
            skipped[key] = "outside_supported_case"
            continue
        if pairs[_pair(relation)] != 1:
            skipped[key] = "overlapping_rules"
            continue
        refs, nodes = turn
        connection = _movement(root, edges, refs, nodes)
        if connection is None:
            skipped[key] = "no_unique_lane_match"
            continue
        attrs = {k: connection.attrib[k] for k in ("from", "to", "fromLane", "toLane")}
        actions.append(ET.Element("delete", attrs))
        recovered.append({"id": key, "ways": refs, "via_nodes": sorted(nodes), "connection": attrs})
    return actions, {
        "recovered_ids": [r["id"] for r in recovered],
        "recovered": recovered,
        "skipped": skipped,
    }
