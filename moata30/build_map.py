"""Extract referenced OSM roads within a WGS84 circle and compile a SUMO network."""

from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.request import urlopen
import shutil

import osmium
import pyproj

HERE = Path(__file__).resolve().parent
MAP = HERE / "map"
SOURCE = "https://download.geofabrik.de/asia/south-korea-latest.osm.pbf"
GEOD = pyproj.Geod(ellps="WGS84")


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def inside(lon0, lat0, radius, lon, lat):
    return GEOD.inv(lon0, lat0, lon, lat)[2] <= radius


def extract(source, output, center, radius):
    # Cache node positions in C++. Keep whole ways, including nodes across the
    # rim. Routing eligibility is checked independently after netconvert.
    lon0, lat0 = center
    ids = osmium.IdTracker()
    ways = (
        osmium.FileProcessor(source, osmium.osm.NODE | osmium.osm.WAY)
        .with_locations("sparse_mem_array")
        .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
        .with_filter(osmium.filter.KeyFilter("highway"))
    )
    for way in ways:
        for ref in way.nodes:
            p = ref.location
            if not p.valid():
                continue
            # A latitude prefilter is conservative even along a meridian.
            if abs(p.lat - lat0) <= radius / 110000 and inside(lon0, lat0, radius, p.lon, p.lat):
                ids.add_way(way.id)
                ids.add_references(way)
                break
    del ways
    selected = ids.way_ids()
    rules = osmium.FileProcessor(source, osmium.osm.RELATION).with_filter(
        osmium.filter.TagFilter(("type", "restriction"))
    )
    for relation in rules:
        members = [m.ref for m in relation.members if m.type == "w"]
        if members and all(w in selected for w in members):
            ids.add_relation(relation.id)
            ids.add_references(relation)
    if len(selected) == 0:
        raise ValueError("No roads intersect the configured circle")
    # Omit editor metadata and non-traffic contact information from the shareable PBF.
    out = (
        osmium.io.File(str(output), "pbf,add_metadata=false")
        if output.suffix == ".pbf"
        else str(output)
    )
    with osmium.SimpleWriter(out, overwrite=True) as writer:
        for obj in osmium.FileProcessor(source).with_filter(ids.id_filter()):
            if obj.tags:
                tags = {
                    k: v
                    for k, v in obj.tags
                    if k.split(":")[0] not in ("contact", "email", "phone", "website", "addr")
                }
                if len(tags) != len(obj.tags):
                    writer.add(obj.replace(tags=tags))
                    continue
            writer.add(obj)
    return {
        "ways": len(selected),
        "nodes": len(ids.node_ids()),
        "restrictions": len(ids.relation_ids()),
    }


def conversion_flags():
    return [
        "--keep-edges.by-vclass",
        "passenger",
        "--keep-edges.components",
        "1",
        "--remove-edges.isolated",
        "--geometry.remove",
        "--junctions.join",
        "--junctions.join-dist",
        "12",
        "--osm.turn-lanes",
        "--osm.lane-access",
        "--no-turnarounds.except-turnlane",
        "--tls.guess-signals",
        "--tls.default-type",
        "static",
        "--output.street-names",
        "--output.original-names",
        "--proj.utm",
        "--xml-validation",
        "never",
        "--verbose",
    ]


# Preserve source tags. Only the temporary conversion input receives estimated values.
DEFAULT_SPEEDS = dict(
    motorway=80,
    trunk=80,
    primary=50,
    secondary=50,
    tertiary=40,
    residential=30,
    unclassified=30,
    service=20,
    living_street=20,
    motorway_link=60,
    trunk_link=60,
    primary_link=40,
    secondary_link=40,
    tertiary_link=30,
)


def prepare_ways(source, output, speeds):
    def corridor(tags):
        if tags.get("highway") not in ("primary", "secondary") or not tags.get("name"):
            return None
        if tags.get("oneway") not in ("yes", "true", "1", "-1"):
            return None
        return tags["name"], tags["highway"]

    lanes = defaultdict(Counter)
    for w in osmium.FileProcessor(source, osmium.osm.WAY):
        key = corridor(w.tags)
        n = w.tags.get("lanes", "")
        if key and n.isdecimal() and 0 < int(n) <= 10:
            lanes[key][int(n)] += 1
    # Only use a unique modal lane count supported by multiple tagged sections.
    inferred = {}
    for key, counts in lanes.items():
        top = counts.most_common(2)
        if top[0][1] >= 2 and (len(top) == 1 or top[0][1] > top[1][1]):
            inferred[key] = str(top[0][0])
    totals = {"speed_fallbacks": 0, "lane_fallbacks": 0}
    with osmium.SimpleWriter(str(output), overwrite=True) as writer:
        for obj in osmium.FileProcessor(source):
            if not obj.is_way():
                writer.add(obj)
                continue
            tags = dict(obj.tags)
            kind = tags.get("highway")
            if kind in speeds and not any(k.startswith("maxspeed") for k in tags):
                tags["maxspeed"] = str(speeds[kind])
                totals["speed_fallbacks"] += 1
            key = corridor(tags)
            if key in inferred and not any(k.startswith("lanes") or ":lanes" in k for k in tags):
                tags["lanes"] = inferred[key]
                totals["lane_fallbacks"] += 1
            writer.add(obj.replace(tags=tags))
    return totals


def bundled_extract(key, data=HERE / "data"):
    path = data / "radius30km.osm.pbf"
    manifest = data / "snapshot.json"
    if not path.exists() or not manifest.exists():
        return None
    info = json.loads(manifest.read_bytes())
    if any(info["key"][k] != key[k] for k in ("center", "radius_m", "extract_format")):
        return None
    if fingerprint(path) != info["osm_sha256"]:
        raise ValueError(
            "Bundled OSM checksum mismatch. Restore the original extract or supply a local PBF."
        )
    return path, info


def map_key(s, version):
    return dict(
        center=s["center"],
        radius_m=s["radius_m"],
        netconvert=version,
        flags=conversion_flags(),
        extract_format=2,
        speeds=s.get("speed_fallback_kmh", DEFAULT_SPEEDS),
        lane_method=1,
    )


def executable(name):
    return str(Path(sys.executable).parent / name)


def ensure_map(settings, force=False):
    MAP.mkdir(exist_ok=True)
    pbf = MAP / "south-korea-latest.osm.pbf"
    meta = MAP / "source.json"
    src = MAP / "radius30km.osm.pbf"
    dst = MAP / "jamsil.net.xml.gz"
    version = subprocess.check_output(
        [executable("netconvert"), "--version"], text=True
    ).splitlines()[0]
    key = map_key(settings, version)
    prev = json.loads(meta.read_bytes()) if meta.exists() else {}
    raw_id = fingerprint(pbf) if pbf.exists() else None
    if (
        not force
        and prev.get("key") == key
        and dst.exists()
        and raw_id in (None, prev["raw_sha256"])
    ):
        if fingerprint(dst) == prev["net_sha256"]:
            return dst, prev
    bundled = bundled_extract(key) if not pbf.exists() else None
    if bundled:
        src, snapshot = bundled
        raw_id = snapshot["raw_sha256"]
        provenance = snapshot["source"]
        info = dict(stats=snapshot["extract"], sha256=snapshot["osm_sha256"])
    else:
        url_path = MAP / "download.json"
        if not pbf.exists():
            print("Downloading South Korea from Geofabrik", flush=True)
            part = pbf.with_suffix(".pbf.part")
            with urlopen(SOURCE, timeout=180) as response, part.open("wb") as out:
                shutil.copyfileobj(response, out)
                size = response.headers.get("Content-Length")
                if size and out.tell() != int(size):
                    raise OSError("Incomplete PBF download")
                provenance = dict(
                    url=response.geturl(), last_modified=response.headers.get("Last-Modified")
                )
            part.replace(pbf)
            raw_id = fingerprint(pbf)
            url_path.write_text(json.dumps(dict(**provenance, sha256=raw_id)))
        cached = json.loads(url_path.read_bytes()) if url_path.exists() else {}
        provenance = (
            {k: cached.get(k) for k in ("url", "last_modified")}
            if cached.get("sha256") == raw_id
            else {"url": None}
        )
        extract_key = dict(
            raw_sha256=raw_id,
            center=key["center"],
            radius_m=key["radius_m"],
            format=key["extract_format"],
        )
        info_path = MAP / "extract.json"
        info = json.loads(info_path.read_bytes()) if info_path.exists() else {}
        if (
            force
            or not src.exists()
            or info.get("key") != extract_key
            or info.get("sha256") != fingerprint(src)
        ):
            print("Extracting roads and turn restrictions", flush=True)
            point = settings["center"]
            temp = MAP / "extracting.osm.pbf"
            stats = extract(pbf, temp, (point["lon"], point["lat"]), settings["radius_m"])
            temp.replace(src)
            info = dict(key=extract_key, stats=stats, sha256=fingerprint(src))
            info_path.write_text(json.dumps(info))
    prepared = MAP / "prepared.osm.gz"
    estimates = prepare_ways(src, prepared, key["speeds"])
    print("Converting OSM roads to a SUMO network", info["stats"], flush=True)
    temp = MAP / "building.net.xml.gz"
    proj = pyproj.datadir.get_data_dir()
    args = [
        executable("netconvert"),
        "--osm-files",
        prepared.name,
        "-o",
        temp.name,
        *conversion_flags(),
    ]
    with (MAP / "netconvert.log").open("w") as log:
        subprocess.run(
            args,
            cwd=MAP,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=True,
            env=dict(os.environ, PROJ_DATA=proj, PROJ_LIB=proj),
        )
    temp.replace(dst)
    manifest = dict(
        key=key,
        source=provenance,
        provider="© OpenStreetMap contributors via Geofabrik",
        license="https://www.openstreetmap.org/copyright",
        raw_sha256=raw_id,
        estimates=estimates,
        extract=info["stats"],
        osm_sha256=info["sha256"],
        net_sha256=fingerprint(dst),
    )
    meta.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    return dst, manifest


if __name__ == "__main__":
    ensure_map(json.loads((HERE / "settings.json").read_bytes()))
