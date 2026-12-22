"""Build the road network once, preserving the Geofabrik input for repeat runs."""
import hashlib
import json
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path


PBF = "south-korea-latest.osm.pbf"
URL = "https://download.geofabrik.de/asia/south-korea/" + PBF
OPTIONS = ["--keep-edges.by-vclass", "passenger", "--keep-edges.components", "1",
           "--geometry.remove", "--no-turnarounds.except-deadend"]


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(2 ** 20), b""):
            h.update(block)
    return h.hexdigest()


def extract(pbf, output, center, radius):
    """Two passes over a node/way/relation ordered Geofabrik extract.

    Select whole ways, not clipped fragments. The router subsequently rejects
    edges with either endpoint outside the geodesic radius.
    """
    import osmium
    from pyproj import Geod

    geod = Geod(ellps="WGS84")
    lat, lon = center
    inside, ways, nodes = set(), set(), set()

    class Select(osmium.SimpleHandler):
        def node(self, n):
            if not n.location.valid():
                return
            # Loose latitude prefilter, followed by the actual ellipsoid test.
            if abs(n.location.lat - lat) * 110000 <= radius:
                if geod.inv(lon, lat, n.location.lon, n.location.lat)[2] <= radius:
                    inside.add(n.id)

        def way(self, w):
            if "highway" not in w.tags or w.tags.get("area") == "yes":
                return
            refs = [n.ref for n in w.nodes]
            if not inside.isdisjoint(refs):
                nodes.update(refs)
                ways.add(w.id)

    Select().apply_file(str(pbf))
    inside.clear()
    if not ways:
        raise ValueError(f"No road ways within {radius} m of {center} in {pbf}")

    class Copy(osmium.SimpleHandler):
        restrictions = 0

        def node(self, n):
            if n.id in nodes:
                out.add_node(n)

        def way(self, w):
            if w.id in ways:
                out.add_way(w)

        def relation(self, r):
            if r.tags.get("type") == "restriction" and all(
                (m.type == "w" and m.ref in ways) or
                (m.type == "n" and m.ref in nodes) for m in r.members
            ):
                out.add_relation(r)
                self.restrictions += 1

    copier = Copy()
    with osmium.SimpleWriter(str(output)) as out:
        copier.apply_file(str(pbf))
    return {"nodes": len(nodes), "ways": len(ways), "restrictions": copier.restrictions}


def ensure_map(root: Path, cfg: dict) -> Path:
    folder = root / "map"
    folder.mkdir(exist_ok=True, parents=True)
    source, meta = folder / PBF, folder / "source.json"
    net = folder / "jamsil.net.xml.gz"
    log = folder / "netconvert.log"
    version = subprocess.check_output(["netconvert", "--version"], text=True).splitlines()[0]
    with tempfile.TemporaryDirectory(dir=folder) as workspace:
        tmp = Path(workspace)
        if not source.exists():
            print(f"Downloading {URL} to {source}", flush=True)
            req = urllib.request.Request(URL, headers={"User-Agent": "moata30/1.0 (SUMO)"})
            with urllib.request.urlopen(req, timeout=180) as response, (tmp / PBF).open("wb") as f:
                shutil.copyfileobj(response, f)
                if response.headers.get("Content-Length") and f.tell() != int(response.headers["Content-Length"]):
                    raise IOError(f"Incomplete download from {URL}")
            (tmp / PBF).replace(source)

        inputs = {"source": PBF, "pbf_sha256": sha256(source), "center": list(cfg["center"]),
                  "radius_m": cfg["radius_m"], "netconvert": version, "options": OPTIONS,
                  "builder_sha256": sha256(Path(__file__))}
        if net.exists() and meta.exists():
            old = json.loads(meta.read_text(encoding="utf-8"))
            if old.get("inputs") == inputs and old.get("net_sha256") == sha256(net):
                return net

        osm = tmp / "roads.osm"
        print(f"Extracting roads within {cfg['radius_m']} m, then running netconvert ({log})", flush=True)
        counts = extract(source, osm, cfg["center"], cfg["radius_m"])
        command = ["netconvert", "--osm-files", str(osm), *OPTIONS, "--output-file", str(tmp / net.name)]
        with log.open("w", encoding="utf-8") as stdout:
            status = subprocess.run(command, stdout=stdout, stderr=subprocess.STDOUT)
        if status.returncode:
            raise RuntimeError(f"netconvert failed, see {log}")
        data = {"inputs": inputs, "default_source_url": URL, "counts": counts,
                "attribution": "© OpenStreetMap contributors https://www.openstreetmap.org/copyright",
                "net_sha256": sha256(tmp / net.name)}
        (tmp / meta.name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        (tmp / net.name).replace(net)
        (tmp / meta.name).replace(meta)
    return net
