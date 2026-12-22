"""Aggregate local OSM activity into heuristic weekend evening trip weights."""

from collections import Counter, defaultdict
import gzip
import hashlib
import json
import math
from pathlib import Path
from xml.etree import ElementTree as ET

DATA = Path(__file__).with_name("data") / "activity.json.gz"
BOUNDS = (127.0441, 37.4929, 127.1031, 37.5389)
SIZE = 150
# Per-object origin/destination scores. These are relative assumptions, not counts.
SCORES = {
    "apartments": (0.9, 3),
    "housing": (0.4, 1.3),
    "dining": (2, 0.6),
    "shop": (0.45, 0.3),
    "commercial": (1, 0.5),
    "station": (2, 1.2),
    "other": (0.25, 0.25),
}


def classify(tags):
    building = tags.get("building")
    if building in ("construction", "ruins", "demolished"):
        return None
    if tags.get("amenity") in (
        "restaurant",
        "cafe",
        "bar",
        "pub",
        "fast_food",
        "cinema",
        "theatre",
        "nightclub",
    ):
        return "dining"
    if tags.get("railway") in ("station", "subway_entrance"):
        return "station"
    if tags.get("shop") not in (None, "no", "vacant", "closed"):
        return "shop"
    if building in ("apartments", "yes;apartments"):
        return "apartments"
    if building in ("residential", "house", "detached", "terrace", "dormitory"):
        return "housing"
    if building in ("commercial", "office", "retail", "hotel", "상업"):
        return "commercial"
    if building == "yes":
        return "other"
    return None


def weights(counts):
    # Diminishing returns limit bias from dense mapping or many units in one building.
    def weight(index):
        score = sum(SCORES[k][index] * count for k, count in counts.items())
        return 1 + 3 * score / (score + 15)

    return weight(0), weight(1)


def grid_index(net, anchor, size):
    x0, y0 = net.convertLonLat2XY(*anchor)

    def cell(x, y):
        return math.floor((x - x0) / size), math.floor((y - y0) / size)

    return cell


def aggregate(root, net):
    west, south, east, north = BOUNDS
    anchor = [west, south]
    cell = grid_index(net, anchor, SIZE)
    cells = defaultdict(Counter)

    def add(kind, lon, lat):
        if west <= lon <= east and south <= lat <= north:
            cells[cell(*net.convertLonLat2XY(lon, lat))][kind] += 1

    def category(obj):
        return classify({t.get("k"): t.get("v") for t in obj.findall("tag")})

    nodes = {}
    for point in root.iter("node"):
        xy = float(point.get("lon")), float(point.get("lat"))
        nodes[point.get("id")] = xy
        kind = category(point)
        if kind:
            add(kind, *xy)
    for way in root.iter("way"):
        kind = category(way)
        if not kind:
            continue
        refs = [nd.get("ref") for nd in way.findall("nd")]
        if len(refs) < 4 or refs[0] != refs[-1] or any(ref not in nodes for ref in refs):
            continue
        # A closed way contributes once at the mean of its non-closing vertices.
        xs, ys = zip(*(nodes[ref] for ref in refs[:-1]))
        add(kind, sum(xs) / len(xs), sum(ys) / len(ys))

    return {
        "anchor": anchor,
        "size_m": SIZE,
        "cells": [[i, j, counts] for (i, j), counts in sorted(cells.items())],
    }


def lookup(net, grid):
    cell = grid_index(net, grid["anchor"], grid["size_m"])
    table = {(i, j): weights(counts) for i, j, counts in grid["cells"]}

    def activity_at(x, y):
        return table.get(cell(x, y), (1.0, 1.0))

    return activity_at


def load(net):
    """Return activity_at(x, y) -> (origin_weight, destination_weight) in SUMO metres."""
    with gzip.open(DATA) as fp:
        return lookup(net, json.load(fp))


def build():
    import sumolib

    source = DATA.parents[2] / "reports" / "jamsil" / "from-overpass.osm"
    net = sumolib.net.readNet(str(DATA.with_name("district.net.xml.gz")), withConnections=False)
    root = ET.parse(source).getroot()
    grid = aggregate(root, net)
    grid["source"] = {
        "url": "https://overpass-api.de/api/map?bbox=" + ",".join(map(str, BOUNDS)),
        "osm_base": root.find("meta").get("osm_base"),
        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "credit": "© OpenStreetMap contributors, ODbL 1.0",
        "license": "https://www.openstreetmap.org/copyright",
    }
    payload = json.dumps(grid, sort_keys=True, separators=(",", ":")).encode()
    DATA.write_bytes(gzip.compress(payload, mtime=0))
    counts = Counter()
    for _, _, values in grid["cells"]:
        counts.update(values)
    print(len(grid["cells"]), counts, grid["source"])


if __name__ == "__main__":
    build()
