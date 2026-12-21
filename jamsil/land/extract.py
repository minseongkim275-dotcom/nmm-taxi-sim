"""Rebuild the OSM background. Shapely is required only during extraction."""

import argparse
import gzip
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree as ET

from . import DATA

BBOX = (127.0441, 37.4929, 127.1031, 37.5389)
REGION = "https://overpass-api.de/api/map?bbox=" + ",".join(map(str, BBOX))
FULL = "https://api.openstreetmap.org/api/0.6/relation/{}/full"
# Two Han reaches, Tancheon, and a wood and university building at the bbox edge.
SUPPLEMENTS = ("152336", "3769500", "9035438", "14729555", "16467729")
LAYERS = ("park", "water", "pitch", "building", "stadium")
WORK = DATA.parents[2] / "reports/jamsil"


def classify(tags):
    leisure = tags.get("leisure")
    natural = tags.get("natural")
    if leisure == "stadium" or tags.get("building") == "stadium":
        return "stadium"
    if tags.get("building") not in (None, "no", "construction"):
        return "building"
    if natural == "water" or tags.get("waterway") == "riverbank":
        return "water"
    if leisure in ("pitch", "track", "ice_rink", "miniature_golf", "playground", "swimming_pool"):
        return "pitch"
    if (
        natural in ("wood", "grassland", "scrub")
        or leisure in ("park", "garden")
        or tags.get("landuse") in ("forest", "grass", "meadow", "recreation_ground")
    ):
        return "park"
    return None


def rings(pieces):
    """Join only matching OSM endpoints, even if a member is reversed."""
    pending = list(pieces)
    result = []
    while pending:
        chain = list(pending.pop(0))
        while chain[0] != chain[-1]:
            for i, piece in enumerate(pending):
                if piece[0] == chain[-1] or piece[-1] == chain[-1]:
                    pending.pop(i)
                    chain.extend(piece[1:] if piece[0] == chain[-1] else piece[-2::-1])
                    break
            else:
                raise ValueError("Open OSM ring")
        if len(chain) < 4:
            raise ValueError("Degenerate OSM ring")
        result.append(chain)
    return result


def parts(geometry):
    if geometry.is_empty:
        return
    if geometry.geom_type == "Polygon":
        yield geometry
    elif hasattr(geometry, "geoms"):
        for component in geometry.geoms:
            yield from parts(component)


def generate(folder):
    from shapely import Polygon, box, make_valid, set_precision, union_all
    from shapely.geometry import mapping
    from shapely.geometry.polygon import orient

    sources, skipped, features = [], [], []
    window = box(*BBOX)

    def read(path, url):
        raw = path.read_bytes()
        sources.append(dict(url=url, sha256=sha256(raw).hexdigest()))
        return ET.fromstring(raw)

    root = read(folder / "from-overpass.osm", REGION)
    sources[0]["osm_base"] = root.find("meta").get("osm_base")
    # The map API includes only the relation members intersecting the bbox.
    # Fetch complete relations before clipping. Do not close individual banks.
    standalone = root.findall("way")
    for key in SUPPLEMENTS:
        extra = read(folder / (key + ".osm"), FULL.format(key))
        relation = root.find(f"relation[@id='{key}']")
        if relation.get("version") != extra.find(f"relation[@id='{key}']").get("version"):
            raise ValueError(f"OSM versions disagree for relation {key}")
        root.extend(extra.findall("node") + extra.findall("way"))
    nodes = {n.get("id"): (float(n.get("lon")), float(n.get("lat"))) for n in root.findall("node")}
    ways = {w.get("id"): [n.get("ref") for n in w.findall("nd")] for w in root.findall("way")}

    def face(ids):
        return make_valid(Polygon([nodes[n] for n in ids]))

    def add(ref, kind, tags, area):
        clipped = set_precision(area.intersection(window), 1e-7)
        for index, piece in enumerate(parts(clipped)):
            props = {"kind": kind, "source_id": ref}
            if tags.get("name") and kind != "building":
                props["name"] = tags["name"]
            features.append(
                dict(
                    type="Feature",
                    id=f"{ref}#{index + 1}",
                    properties=props,
                    geometry=mapping(orient(piece)),
                )
            )

    used = set()
    for item in root.findall("relation"):
        tags = {t.get("k"): t.get("v") for t in item.findall("tag")}
        kind = classify(tags)
        key = item.get("id")
        # Same venue as 20348235. That more precise building includes the field opening.
        if not kind or tags.get("type") != "multipolygon" or key == "6114540":
            continue
        outer, inner = [], []
        for m in item.findall("member"):
            if m.get("type") == "way":
                (inner if m.get("role") == "inner" else outer).append(m.get("ref"))
        if not outer or any(k not in ways for k in outer + inner):
            if key in SUPPLEMENTS:
                raise ValueError(f"Missing boundary for {key}")
            skipped.append(key)
            continue
        area = union_all([face(r) for r in rings([ways[i] for i in outer])])
        if inner:
            holes = union_all([face(r) for r in rings([ways[i] for i in inner])])
            area = area.difference(holes)
        add("relation/" + key, kind, tags, area)
        used.update(outer)

    for item in standalone:
        key = item.get("id")
        line = ways[key]
        if key in used or len(line) < 4 or line[0] != line[-1]:
            continue
        tags = {t.get("k"): t.get("v") for t in item.findall("tag")}
        kind = classify(tags)
        if kind:
            add("way/" + key, kind, tags, face(line))
    features.sort(key=lambda f: LAYERS.index(f["properties"]["kind"]))
    meta = dict(
        attribution="© OpenStreetMap contributors",
        license="ODbL 1.0",
        url="https://www.openstreetmap.org/copyright",
        sources=sources,
        incomplete_relations=skipped,
        counts=Counter(f["properties"]["kind"] for f in features),
    )
    return dict(type="FeatureCollection", bbox=BBOX, metadata=meta, features=features)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=WORK)
    result = generate(parser.parse_args().folder)
    raw = json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    DATA.write_bytes(gzip.compress(raw.encode(), mtime=0))
    print(result["metadata"]["counts"])
