"""Compact, unlabelled OSM context for the corridor canvas.

Source: © OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright
Run python3 -m micro.context [reports/micro/central.osm]. Metres east/north
from the same origin as the SUMO network. No feature IDs or metadata exported.
"""

import argparse
import json
from pathlib import Path
from xml.etree import ElementTree as ET

from .network import ORIGIN, ROOT, WAYS, J

SOURCE = ROOT / "reports/micro/central.osm"
TARGET = ROOT / "street/context.json"
MODELED = {key for ids in WAYS.values() for key in ids}
LAYERS = ("sports", "parks", "woods", "fields", "buildings", "streets", "paths")


def layer(tags):
    if tags.get("building") not in (None, "no"):
        return "buildings"
    leisure, use, nature = (tags.get(k) for k in ("leisure", "landuse", "natural"))
    if leisure in ("sports_centre", "stadium", "sports_hall"):
        return "sports"
    if (
        leisure in ("park", "garden", "golf_course")
        or use in ("grass", "recreation_ground")
        or nature in ("grass", "grassland")
    ):
        return "parks"
    if use == "forest" or nature in ("wood", "scrub"):
        return "woods"
    if leisure in ("pitch", "miniature_golf", "playground", "track"):
        return "fields"
    if tags.get("tunnel") or tags.get("area") == "yes":
        return None
    highway = tags.get("highway")
    if highway in (
        "secondary",
        "tertiary",
        "residential",
        "living_street",
        "unclassified",
        "service",
    ):
        return "streets"
    if highway in ("pedestrian", "footway", "cycleway", "path", "steps"):
        return "paths"
    return None


def intersect(a, b, axis, bound):
    t = (bound - a[axis]) / (b[axis] - a[axis])
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def clip(points, bounds, closed):
    """Clip a polygon or one line segment against the four viewport boundaries."""
    for axis, (lo, hi) in enumerate(bounds):
        for direction, edge in ((1, lo), (-1, hi)):
            if not points:
                return []
            out = []
            a = points[-1] if closed else points[0]
            inside = (a[axis] - edge) * direction >= 0
            for b in points:
                keep = (b[axis] - edge) * direction >= 0
                if inside != keep:
                    out.append(intersect(a, b, axis, edge))
                if keep:
                    out.append(b)
                inside, a = keep, b
            points = out
    return points


def compact(points):
    result = []
    for x, y in points:
        point = round(x), round(y)
        if result and point == result[-1]:
            continue
        if len(result) >= 2:
            (a, b), (c, d) = result[-2:]
            if (point[0] - c) * (d - b) == (point[1] - d) * (c - a):
                result.pop()
        result.append(point)
    return result


def geometry(points, bounds, closed):
    if closed:
        if len(points) < 4 or points[0] != points[-1]:
            return
        ring = compact(clip(points[:-1], bounds, True))
        if ring and ring[0] == ring[-1]:
            ring.pop()
        area2 = sum(x * v - y * u for (x, y), (u, v) in zip(ring, ring[1:] + ring[:1]))
        if len(ring) >= 3 and abs(area2) >= 20:
            yield ring
    else:
        path = []
        for a, b in zip(points, points[1:]):
            segment = compact(clip([a, b], bounds, False))
            if len(segment) < 2:
                continue
            if path and path[-1] == segment[0]:
                path.append(segment[-1])
            else:
                if path:
                    yield compact(path)
                path = segment
        if path:
            yield compact(path)


def extract(source):
    osm = ET.parse(source)
    nodes = {
        n.get("id"): (
            (float(n.get("lon")) - ORIGIN[0]) * 88400,
            (float(n.get("lat")) - ORIGIN[1]) * 111000,
        )
        for n in osm.findall("node")
    }
    bounds = [(c - 700, c + 700) for c in J]
    layers = {name: [] for name in LAYERS}
    ways = osm.findall("way")
    # Ignore continuations of the two carriageways past the modeled end points.
    corridors = {
        tag.get("v")
        for way in ways
        if int(way.get("id")) in MODELED
        for tag in way.findall("tag")
        if tag.get("k") == "name"
    }
    for way in ways:
        if int(way.get("id")) in MODELED:
            continue
        tags = {e.get("k"): e.get("v") for e in way.findall("tag")}
        category = layer(tags)
        if category is None or (category == "streets" and tags.get("name") in corridors):
            continue
        points = [nodes.get(ref.get("ref")) for ref in way.findall("nd")]
        if None not in points:
            layers[category].extend(geometry(points, bounds, category not in ("streets", "paths")))
    return layers


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?", default=SOURCE)
    layers = extract(parser.parse_args().source)
    TARGET.write_text(json.dumps(layers, separators=(",", ":")) + "\n", encoding="utf-8")
    print({name: len(paths) for name, paths in layers.items()})
