"""Build the Jamsil SUMO network from the bundled ODbL road extract."""

from collections import Counter, defaultdict
import argparse
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pyproj
import sumo

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
WORK = ROOT.parent / "reports" / "jamsil"
BBOX = "127.0441,37.4929,127.1031,37.5389"
SOURCE = "https://overpass-api.de/api/map?bbox=" + BBOX
SPEED = dict(
    motorway=80,
    trunk=80,
    primary=50,
    secondary=50,
    tertiary=40,
    residential=30,
    unclassified=30,
    service=20,
    living_street=20,
)


def tags(e):
    return {t.get("k"): t.get("v") for t in e.findall("tag")}


def extract(raw):
    ways = {w.get("id") for w in raw.findall("way") if "highway" in tags(w)}
    nodes = {
        n.get("ref") for w in raw.findall("way") if w.get("id") in ways for n in w.findall("nd")
    }
    result = ET.Element("osm", version="0.6", generator="Jamsil OSM extract")
    for e in raw:
        if e.tag == "node" and e.get("id") not in nodes:
            continue
        if e.tag == "way" and e.get("id") not in ways:
            continue
        if e.tag == "relation" and tags(e).get("type") != "restriction":
            continue
        for k in ("version", "user", "uid", "timestamp", "changeset"):
            e.attrib.pop(k, None)
        for t in e.findall("tag"):
            if t.get("k").split(":")[0] in ("contact", "phone", "email", "website", "addr"):
                e.remove(t)
        result.append(e)
    return result


def prepare(osm):
    by_road = defaultdict(Counter)
    stats = Counter()
    ways = [(w, tags(w)) for w in osm.findall("way")]

    def key(t):
        return (t.get("name"), t.get("highway"), t.get("oneway") in ("yes", "1", "true", "-1"))

    for w, t in ways:
        if t.get("name") and t.get("lanes", "").isdecimal():
            by_road[key(t)][t["lanes"]] += 1
        for k in ("lanes", "oneway", "maxspeed", "turn:lanes"):
            if k in t:
                stats[k] += 1
    for w, t in ways:
        # The district contains no bicycles. Import shared cycle crossings as
        # pedestrian-only paths so netconvert cannot spend turn lanes on them.
        if (
            t["highway"] == "cycleway"
            and t.get("cycleway") == "crossing"
            and t.get("foot") in ("designated", "yes")
        ):
            w.find("tag[@k='highway']").set("v", "footway")
            w.find("tag[@k='cycleway']").set("k", "footway")
            for tag in w.findall("tag"):
                if tag.get("k") == "bicycle" or (tag.get("k") == "width" and tag.get("v") == "0.3"):
                    w.remove(tag)
            stats["shared_crossings"] += 1
        if not any(k.startswith("lanes") for k in t) and key(t) in by_road:
            lanes = by_road[key(t)].most_common(1)[0][0]
            ET.SubElement(w, "tag", k="lanes", v=lanes)
            stats["lanes_imputed"] += 1
        # Keep a curb-side walk lane for SUMO boarding on divided approaches.
        if (
            t.get("name") in ("올림픽로", "백제고분로")
            and key(t)[2]
            and t["highway"] in ("primary", "secondary")
            and not t.get("tunnel")
            and not any(k.startswith("sidewalk") for k in t)
        ):
            ET.SubElement(w, "tag", k="sidewalk", v="right")
            stats["curb_sidewalks"] += 1
        if "maxspeed" not in t and t["highway"] in SPEED:
            ET.SubElement(w, "tag", k="maxspeed", v=str(SPEED[t["highway"]]))
            stats["speeds_default"] += 1
    stats["restrictions"] = len(osm.findall("relation"))
    stats["signals_osm"] = sum(
        tags(n).get("highway") == "traffic_signals" for n in osm.findall("node")
    )
    stats["ways"] = len(ways)
    return dict(stats)


# Long shallow forks in this snapshot have coincident internal connectors
# for queued straight and exiting cars. The reserved outside lane is a model assumption.
FORKS = {
    "908608594": ("908608595#1", "908608597#0"),
    "475470487": ("46677380#0", "218683625#0"),
    "1595174756#9": ("1336757587#0", "218790197#1"),
}


def separate_forks(root, actions):
    changes = {}
    for approach, (ramp, straight) in FORKS.items():
        links = root.findall(f"connection[@from='{approach}']")
        if not any(
            c.get("to") == ramp and c.get("fromLane") == "0" and c.get("dir") == "R" for c in links
        ):
            continue
        through = [c for c in links if c.get("to") == straight and c.get("dir") == "s"]
        if not any(c.get("fromLane") != "0" for c in through):
            continue
        for link in through:
            if link.get("fromLane") == "0":
                ET.SubElement(
                    actions,
                    "delete",
                    {key: link.get(key) for key in ("from", "to", "fromLane", "toLane")},
                )
                changes[approach] = changes.get(approach, 0) + 1
    return changes


def protect_left_turns(root, actions):
    """Do not let yielding drivers wait partway across the opposing lanes.
    Keep the original curved link, permissions, signal and all recovery edits.
    """
    fields = ("from", "to", "fromLane", "toLane")

    def key(link):
        return tuple(link.get(name) for name in fields)

    changed = {key(c) for c in actions}
    count = 0
    for link in root.iterfind("connection"):
        if (
            link.get("from").startswith(":")
            or link.get("dir") not in ("l", "L")
            or not link.get("via")
            or key(link) in changed
        ):
            continue
        ET.SubElement(actions, "connection", {f: link.get(f) for f in fields}, contPos="0")
        count += 1
    return count


def convert_args(src, dst):
    types = Path(sumo.__file__).parent / "data" / "typemap"
    maps = ",".join(str(types / ("osmNetconvert" + s + ".typ.xml")) for s in ("", "Pedestrians"))
    return [
        str(Path(sys.executable).parent / "netconvert"),
        "--osm-files",
        str(src),
        "--output-file",
        str(dst),
        "--type-files",
        maps,
        "--keep-edges.in-geo-boundary",
        BBOX,
        "--keep-edges.by-vclass",
        "passenger,taxi,pedestrian",
        "--geometry.remove",
        "--junctions.join",
        "--junctions.join-dist",
        "16",
        "--osm.sidewalks",
        "--osm.crossings",
        "--osm.turn-lanes",
        "--osm.lane-access",
        "--no-turnarounds.except-turnlane",
        "--tls.guess-signals",
        "--tls.default-type",
        "static",
        "--tls.cycle.time",
        "120",
        "--crossings.guess",
        "--output.original-names",
        "--output.street-names",
        "--osm.annotate-defaults",
        "--proj.utm",
        "--xml-validation",
        "never",
        "--aggregate-warnings",
        "10000",
    ]


def build(raw=None, initial=False):
    WORK.mkdir(parents=True, exist_ok=True)
    snapshot = DATA / "roads.osm.gz"
    if raw:
        osm = extract(ET.parse(raw).getroot())
        snapshot.write_bytes(gzip.compress(ET.tostring(osm, encoding="utf-8"), mtime=0))
    osm = ET.fromstring(gzip.decompress(snapshot.read_bytes()))
    meta = dict(source=SOURCE, timestamp=osm.find("meta").get("osm_base"), osm=prepare(osm))
    src = WORK / "roads.osm"
    ET.ElementTree(osm).write(src, encoding="utf-8")
    extra = []
    if not initial:
        from jamsil.official.apply import patch_osm, patch_signals

        meta["approaches"] = patch_osm(src, WORK / "matched.osm")
        from .junction import configure

        site = next(
            s
            for s in json.loads((ROOT / "official/map.json").read_bytes())["intersections"]
            if s["id"] == "126"
        )
        src = WORK / "junction.osm"
        connections = WORK / "movements.con.xml"
        meta["junction"] = configure(WORK / "matched.osm", src, connections, site)
        nodes = WORK / "junction.nod.xml"
        members = (
            "13703134218 13703134219 732440640 732440644 732440863 732440865 "
            "732441289 7530972929 7530972930 7530972931 9593148736 9593148737"
        )
        nodes.write_text(
            f'<nodes><join nodes="{members}" id="seoul126" type="traffic_light"/></nodes>'
        )
        extra = ["--node-files", str(nodes)]
    net = WORK / "network.net.xml"
    proj = pyproj.datadir.get_data_dir()
    with (WORK / "netconvert.log").open("w") as log:
        subprocess.run(
            convert_args(src, net) + extra,
            check=True,
            stderr=log,
            env=dict(os.environ, PROJ_DATA=proj, PROJ_LIB=proj),
        )
    if not initial:
        import re

        logtext = (WORK / "netconvert.log").read_text()
        skipped = sorted(set(re.findall(r"Ignoring restriction relation '([0-9]+)'", logtext)))
        from .junction import overrides
        from .restrictions import recover

        root = ET.parse(net).getroot()
        actions = overrides(root, ET.parse(connections).getroot())
        deletions, meta["turn_recovery"] = recover(root, osm, skipped)
        actions.extend(deletions)
        meta["exit_lane_model"] = separate_forks(root, actions)
        meta["left_turn_stop_lines"] = protect_left_turns(root, actions)
        meta["ignored_restrictions"] = sorted(
            set(skipped) - set(meta["turn_recovery"]["recovered_ids"])
        )
        del root
        ET.ElementTree(actions).write(connections, encoding="utf-8")
        corrected = WORK / "junction.net.xml"
        with (WORK / "connections.log").open("w") as log:
            subprocess.run(
                [
                    str(Path(sys.executable).parent / "netconvert"),
                    "--sumo-net-file",
                    str(net),
                    "--connection-files",
                    str(connections),
                    "--tls.rebuild",
                    "--tls.cycle.time",
                    "120",
                    "--no-turnarounds.except-turnlane",
                    "--output-file",
                    str(corrected),
                    "--xml-validation",
                    "never",
                    "--output.original-names",
                    "--output.street-names",
                ],
                check=True,
                stderr=log,
                env=dict(os.environ, PROJ_DATA=proj, PROJ_LIB=proj),
            )
        meta["signals"] = patch_signals(corrected, WORK / "district.net.xml")
        net = WORK / "district.net.xml"
        body = net.read_bytes()
        (DATA / "district.net.xml.gz").write_bytes(
            gzip.compress(body[body.index(b"<net ") :], mtime=0)
        )
        (DATA / "network.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    print(meta["osm"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--extract", type=Path, help="OSM map download for the documented bbox")
    ap.add_argument(
        "--initial", action="store_true", help="produce an OSM-only intermediate network"
    )
    args = ap.parse_args()
    build(args.extract, args.initial)
