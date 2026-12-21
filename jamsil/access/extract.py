"""Build a WGS84 access layer from OSM XML and Seoul TOPIS taxi-stop JSON."""

import argparse
import json
import math
import sys
from collections import Counter
from datetime import date
from hashlib import sha256
from io import BytesIO
from itertools import groupby
from pathlib import Path
from xml.etree import ElementTree as ET

HERE = Path(__file__).resolve().parent
OSM = HERE.parents[1] / "reports/jamsil/from-overpass.osm"
OSM_URL = "https://overpass-api.de/api/map?bbox=127.0441,37.4929,127.1031,37.5389"
TOPIS_URL = "https://topis.seoul.go.kr/map/taxiMap/selectTaxiStopList.do"
CENTER = (127.0736, 37.5159)
RADIUS_M = 2500

# Reviewed OSM node IDs. Nearby schools, housing and car parks also have gates.
GATES = {
    "complex": {"3975338449", "3975206007", "14158992682"},
    "stadium": {"3975338447", "3975338448"},
    "baseball": {
        "2635350073",
        "3975214597",
        "3975214598",
        "3975214602",
        "3975214604",
        "3975214608",
        "3975214611",
    },
}
VENUES = {node: venue for venue, nodes in GATES.items() for node in nodes}
WALK_TAGS = {
    "highway",
    "footway",
    "cycleway",
    "foot",
    "access",
    "wheelchair",
    "layer",
    "bridge",
    "tunnel",
    "crossing",
    "crossing:signals",
    "crossing:markings",
    "segregated",
    "surface",
    "width",
    "tactile_paving",
    "lit",
    "kerb",
    "incline",
    "barrier",
    "railway",
    "ref",
}


def distance(point):
    """Great-circle distance in metres from the fixed study centre."""
    lon, lat = map(math.radians, point)
    x, y = map(math.radians, CENTER)
    a = math.sin((lat - y) / 2) ** 2 + math.cos(y) * math.cos(lat) * math.sin((lon - x) / 2) ** 2
    return 2 * 6371008.8 * math.asin(math.sqrt(a))


def feature(source, source_id, kind, coordinates, name, suffix="", **details):
    point = isinstance(coordinates[0], (int, float))
    if point:
        details["distance_m"] = round(distance(coordinates), 1)
    return {
        "type": "Feature",
        "id": f"{source}:{source_id}{suffix}",
        "geometry": {"type": "Point" if point else "LineString", "coordinates": coordinates},
        "properties": dict(kind=kind, name=name, source=source, source_id=source_id, **details),
    }


def taxi_features(rows):
    for row in rows:
        if row["layerGubn"] != "TAXI" or row["useYn"] != "Y":
            continue
        # orgXcrd/orgYcrd can refer to an earlier site before relocation.
        point = [float(row["xcrd"]), float(row["ycrd"])]
        if distance(point) <= RADIUS_M:
            yield feature(
                "seoul",
                row["taxiStatnId"],
                "taxi",
                point,
                row["itlpc"],
                address=f"{row['atdrcNm']} {row['adres']}",
                structure=row["taxiStatnTy"],
            )


def way_kind(tags):
    road = tags.get("highway")
    foot = tags.get("foot")
    if tags.get("area") == "yes" or foot in ("no", "private", "destination", "customers"):
        return None
    walking = foot in ("yes", "designated", "permissive")
    if not walking and tags.get("access") in ("private", "no", "customers", "destination"):
        return None
    if road not in ("footway", "pedestrian", "steps", "path") and not (
        road == "cycleway" and walking
    ):
        return None
    if tags.get("footway") == "crossing" or tags.get("cycleway") == "crossing":
        return "crossing"
    return "sidewalk" if tags.get("footway") == "sidewalk" else "footway"


def osm_features(source):
    """Read sorted OSM XML. Only original in-radius vertices become coordinates."""
    nodes = {}
    for _, item in ET.iterparse(source):
        if item.tag not in ("node", "way", "relation"):
            continue
        key = item.get("id")
        tags = {t.get("k"): t.get("v") for t in item.findall("tag")}
        details = {k: v for k, v in tags.items() if k in WALK_TAGS}
        name = tags.get("name:ko") or tags.get("name", "")
        if item.tag == "node":
            point = [float(item.get("lon")), float(item.get("lat"))]
            if distance(point) <= RADIUS_M:
                nodes[key] = point
                ref = "node/" + key
                if tags.get("barrier") == "gate" and key in VENUES:
                    yield feature("osm", ref, "gate", point, name, venue=VENUES[key], **details)
                elif tags.get("railway") == "subway_entrance":
                    label = name or tags.get("description", "")
                    if "종합운동장역" in label:
                        if "아시아공원지하보도" in label and tags.get("ref"):
                            label += " " + tags["ref"] + "번출구"
                        yield feature(
                            "osm", ref, "entrance", point, label, venue="station", **details
                        )
                elif tags.get("highway") == "crossing" and tags.get("crossing") != "no":
                    yield feature("osm", ref, "crossing", point, name, **details)
        elif item.tag == "way" and (kind := way_kind(tags)):
            # Do not draw a shortcut if a way exits and re-enters the study area.
            points = (nodes.get(n.get("ref")) for n in item.findall("nd"))
            part = 0
            for inside, group in groupby(points, key=bool):
                if inside and len(coords := list(group)) >= 2:
                    suffix = f"#{part + 1}" if part else ""
                    yield feature("osm", "way/" + key, kind, coords, name, suffix, **details)
                    part += 1
        item.clear()


def collect(osm_xml, topis_json, retrieved):
    rows = json.loads(topis_json)["rows"]
    features = [*osm_features(BytesIO(osm_xml)), *taxi_features(rows)]
    if len({f["id"] for f in features}) != len(features):
        raise ValueError("Duplicate source identifiers")
    counts = Counter(f["properties"]["kind"] for f in features)
    if counts["gate"] != len(VENUES) or not counts["taxi"]:
        raise ValueError("Check for changes in the Jamsil gate or taxi stop sources")
    return {
        "type": "FeatureCollection",
        "metadata": {
            "center": CENTER,
            "radius_m": RADIUS_M,
            "counts": counts,
            "sources": {
                "osm": {
                    "name": "© OpenStreetMap contributors",
                    "license": "ODbL 1.0",
                    "attribution": "https://www.openstreetmap.org/copyright",
                    "url": OSM_URL,
                    "retrieved": retrieved,
                    "sha256": sha256(osm_xml).hexdigest(),
                },
                "seoul": {
                    "name": "서울특별시 TOPIS 택시승차대정보 조회",
                    "url": "https://topis.seoul.go.kr/map/openTaxiMap.do",
                    "api": TOPIS_URL,
                    "retrieved": retrieved,
                    "sha256": sha256(topis_json).hexdigest(),
                    "rows": len(rows),
                    "filter": "layerGubn=TAXI, useYn=Y, xcrd/ycrd",
                },
            },
        },
        "features": features,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--osm", type=Path, default=OSM)
    parser.add_argument("--topis", default="-", help="TOPIS JSON file or - for stdin")
    parser.add_argument("--retrieved", type=date.fromisoformat, default=date.today())
    parser.add_argument("--output", type=Path, default=HERE / "access.geojson")
    args = parser.parse_args()
    topis = sys.stdin.buffer.read() if args.topis == "-" else Path(args.topis).read_bytes()
    data = collect(args.osm.read_bytes(), topis, args.retrieved.isoformat())
    args.output.write_text(
        json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(dict(data["metadata"]["counts"]))


if __name__ == "__main__":
    main()
