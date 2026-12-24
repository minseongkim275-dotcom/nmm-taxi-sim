"""Build the concert district from the local OSM snapshot, isolated from the 30 km cache."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from . import build_map, live_network, live
from .demand import load_settings


def district(settings):
    base = load_settings()
    if settings["center"] != base["center"] or settings["radius_m"] != 5000:
        raise ValueError("잠실 공연장 중심 반경 5km 설정만 사용할 수 있습니다.")
    version = subprocess.check_output([build_map.executable("netconvert"), "--version"],
                                      text=True).splitlines()[0]
    bundled = build_map.bundled_extract(build_map.map_key(base, version))
    if not bundled:
        raise ValueError("data/radius30km.osm.pbf와 원본 snapshot.json이 필요합니다.")
    source, info = bundled
    key = dict(build_map.map_key(settings, version), source_hash=info["osm_sha256"],
               inputs={p.name: build_map.fingerprint(p)
                       for p in [*live_network.INPUTS, Path(build_map.__file__), Path(__file__)]})
    ident = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:16]
    root = build_map.MAP / "concert5"
    root.mkdir(parents=True, exist_ok=True)
    target = root / ident
    net = target / "jamsil-live.net.xml.gz"
    if target.exists():
        meta = live.read(target / "manifest.json")
        if meta["key"] != key or build_map.fingerprint(net) != meta["net_sha256"]:
            raise ValueError(f"기존 5km 지도와 저장된 체크섬이 다릅니다. {target}")
        return net, meta
    with TemporaryDirectory(dir=root) as tmp:
        work = Path(tmp)
        small = work / "radius5km.osm.pbf"
        center = settings["center"]
        counts = build_map.extract(source, small, (center["lon"], center["lat"]), 5000)
        live.say("5km", f"공연장 중심 도로 {counts['ways']:,}개 추출 완료")
        provenance = dict(source=info["source"], raw_sha256=info["raw_sha256"],
                          osm_sha256=build_map.fingerprint(small), extract=counts)
        meta = live_network.build(settings, small, provenance, key, work)
        complete = work / "complete"
        complete.mkdir()
        for file in (net.name, "turns.con.xml", "junctions.nod.xml", "first.log", "second.log"):
            if (work / file).is_file():
                shutil.move(str(work / file), str(complete / file))
        live.write(complete / "manifest.json", meta)
        complete.rename(target)
    return net, meta


if __name__ == "__main__":
    print(district(dict(load_settings(), radius_m=5000))[0])
