"""Directional road length covered by each source of car trips."""

from math import fsum


def road_class(edge):
    """Group the connecting ramps with their parent road class."""
    kind = edge.getType().partition("|")[0].removeprefix("highway.").removesuffix("_link")
    if kind in ("motorway", "trunk", "primary", "secondary"):
        return "arterial"
    return "service" if kind == "service" else "local"


def coverage(net, observed, supplemental, taxi):
    """Measure distinct directed segments in the supplied sets of SUMO edge IDs.

    Percentages are fractions of each class's passenger-permitted road length,
    counted once per direction irrespective of lane count or number of visits.
    Each input describes the same time window. Source totals can overlap.
    """
    groups = {"all": {}, "arterial": {}, "local": {}, "service": {}}
    for edge in net.getEdges():
        if edge.getFunction() or not edge.allows("passenger"):
            continue
        key, metres = edge.getID(), edge.getLength()
        groups["all"][key] = metres
        groups[road_class(edge)][key] = metres

    sources = {
        "observed": observed,
        "supplemental": supplemental,
        "taxi": taxi,
        "union": observed | supplemental | taxi,
    }
    result = {}
    for category, lengths in groups.items():
        total = fsum(lengths.values())
        row = {}
        for source, keys in {"total": lengths.keys(), **sources}.items():
            selected = lengths.keys() & keys
            metres = fsum(lengths[key] for key in selected)
            row[source] = {
                "edges": len(selected),
                "km": round(metres / 1000, 3),
                "pct": round(100 * metres / total, 2) if total else 0.0,
            }
        result[category] = row
    return result
