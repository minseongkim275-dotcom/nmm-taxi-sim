"""Extend the fork lane change limits of live_forks from 3.5 km to the whole 5 km district.

live_network plans these limits inside CORE_M only. The same rule is applied here to the
finished concert_map network, which stays untouched. Running netconvert again could move
roads or renumber turns, so a derived copy gets nothing but changeLeft/changeRight on the
internal lanes concerned. A byte comparison then proves that nothing else differs.

The limits are a model assumption. No survey of the actual lane markings was available.
"""

from collections import defaultdict
import gzip
import hashlib
from html import unescape
from itertools import zip_longest
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from . import build_map, concert_map, live, live_forks, live_junctions, live_network, roads

VERSION = 1
RADIUS_M = 5000
JOIN_M = 1.0  # A path must meet its two lanes this closely, well below a lane width.
NOTE = (
    "분기 안 차로 변경 제한은 상충을 막기 위한 모형 가정이며 실제 노면 표시를 조사한 값이 아님. "
    "도로, 연결, 신호, 속도, 수요는 원본과 같음"
)
LANE = re.compile(rb'<lane\s+id="([^"]*)"[^>]*?(?=\s*/?>)')
SIDE = re.compile(rb'\s+(changeLeft|changeRight)="([^"]*)"')


def _obstacle(graph, vias, link, side):
    """Why the limit cannot be placed on the internal lane of this turn, or None."""
    ends, path = graph.ends(link), live_junctions._path(link)
    if not ends or not path:
        return "교차로 내부 선형을 확인하지 못함"
    if math.dist(path[0], ends[0]) > JOIN_M or math.dist(path[-1], ends[1]) > JOIN_M:
        return "내부 차로 하나가 접근 차로와 진출 차로를 바로 잇지 않음"
    name, index = link.get("via").rsplit("_", 1)
    step = 1 if side == "changeLeft" else -1
    beside = vias.get(f"{name}_{int(index) + step}")
    if beside is None or beside.get("to") != link.get("to"):
        return "변경할 방향에 같은 도로로 가는 이웃 내부 차로가 없음"
    return None


def plan(root):
    """Return (plan for live_forks.confirm, new limits, limits already present)."""
    planned = live_forks.plan(root, ET.Element("connections"))
    graph = live_junctions.Roads(root)
    links = {live_junctions._key(c): c for c in graph.links}
    vias = {c.get("via"): c for c in root.findall("connection") if c.get("via")}
    changes, kept = [], 0
    for node, row in planned.items():
        reasons = {row["reason"]} if row["reason"] else set()
        for item in list(row["close"]):
            key, side = item
            link = links[key]
            if live_forks._closed(link, side):
                kept += 1
                continue
            reason = _obstacle(graph, vias, link, side)
            if reason:
                row["close"].remove(item)
                row["open"].append(item)
                reasons.add(reason)
                continue
            changes.append(
                dict(
                    junction=node,
                    connection=list(key),
                    lane=link.get("via"),
                    side=side,
                    before=link.get(side),
                    after=live_forks.CLOSED,
                )
            )
        row["reason"] = " · ".join(sorted(reasons)) or None
    return planned, changes, kept


def patch(source, output, changes):
    """Copy the network line by line and set only the planned attributes."""
    pending = defaultdict(dict)
    for c in changes:
        pending[c["lane"]][c["side"].encode()] = c["after"].encode()

    def edit(found):
        sides = pending.pop(unescape(found[1].decode()), None)
        if not sides:
            return found[0]
        text = SIDE.sub(lambda m: b"" if m[1] in sides else m[0], found[0])
        return text + b"".join(b' %s="%s"' % row for row in sorted(sides.items()))

    with gzip.open(source, "rb") as reader, output.open("wb") as raw:
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=5, mtime=0) as writer:
            for line in reader:
                writer.write(LANE.sub(edit, line) if b'<lane id=":' in line else line)
    if pending:
        raise ValueError(f"내부 차로를 도로망에서 찾지 못했습니다. {sorted(pending)[:5]}")


def verify(source, output, changes):
    """Fail unless the two files differ in exactly the planned attributes."""
    found = set()
    with gzip.open(source, "rb") as a, gzip.open(output, "rb") as b:
        for old, new in zip_longest(a, b):
            if old == new:
                continue
            lane = LANE.search(old) if old and new else None
            if lane is None or SIDE.sub(b"", old) != SIDE.sub(b"", new):
                raise ValueError("파생 도로망에서 차로 변경 제한 외의 내용이 달라졌습니다.")
            before, after = dict(SIDE.findall(old)), dict(SIDE.findall(new))
            name = unescape(lane[1].decode())
            for side in before.keys() | after.keys():
                if before.get(side) != after.get(side):
                    values = (v and v.decode() for v in (before.get(side), after.get(side)))
                    found.add((name, side.decode(), *values))
    if found != {(c["lane"], c["side"], c["before"], c["after"]) for c in changes}:
        raise ValueError("파생 도로망의 차로 변경 제한이 계획과 다릅니다.")


def _build(source, base, key, center, folder):
    """Write the derived network and its manifest to folder. Return the manifest."""
    planned, changes, kept = plan(live_network.survey(source, center, RADIUS_M))
    net = folder / source.name
    patch(source, net, changes)
    verify(source, net, changes)
    # Judge the written file with the same check as the original build.
    confirmed, held = live_forks.confirm(live_network.survey(net, center, RADIUS_M), planned)
    failed = [r["junction"] for r in confirmed if not r["applied"]]
    if failed:
        raise ValueError(f"분기 차로 변경 제한이 적용되지 않았습니다. {failed[:5]}")
    if build_map.fingerprint(source) != base["net_sha256"]:
        raise ValueError("작업 중 원본 5km 도로망이 바뀌었습니다.")
    warnings = list(base.get("warnings", ()))
    if held:
        warnings.append(dict(step="5km 분기 안 차로 변경 제한 보류", count=len(held), rows=held[:20]))
    meta = dict(
        base,
        key=key,
        net_sha256=build_map.fingerprint(net),
        warnings=warnings,
        district_forks=dict(
            version=VERSION,
            assumption=True,
            note=NOTE,
            radius_m=RADIUS_M,
            source_net=f"{source.parent.name}/{source.name}",
            source_net_sha256=base["net_sha256"],
            already_closed=kept,
            changed=len(changes),
            changes=changes,
            confirmed=confirmed,
            held=held,
        ),
    )
    live.write(folder / "manifest.json", meta)
    live.say("5km", f"분기 차로 변경 제한 {len(changes)}개 추가, 기존 {kept}개 유지, 보류 분기 {len(held)}곳")
    return meta


def district(settings):
    """Return (network path, manifest) like concert_map.district, with all forks covered."""
    source, base = concert_map.district(settings)
    source = Path(source)
    key = dict(
        base["key"],
        district_forks=dict(
            version=VERSION,
            source_net_sha256=base["net_sha256"],
            inputs={
                p.name: build_map.fingerprint(p)
                for p in (
                    Path(m.__file__) for m in (live_forks, live_junctions, live_network, roads)
                )
            },
            code=build_map.fingerprint(Path(__file__)),
        ),
    )
    ident = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:16]
    root = build_map.MAP / "concert5-forks"
    root.mkdir(parents=True, exist_ok=True)
    target = root / ident
    net = target / source.name
    if target.exists():
        meta = live.read(target / "manifest.json")
        if meta["key"] != key or build_map.fingerprint(net) != meta["net_sha256"]:
            raise ValueError(f"분기 보정 5km 지도와 저장된 체크섬이 다릅니다. {target}")
        return net, meta
    center = settings["center"]["lon"], settings["center"]["lat"]
    with TemporaryDirectory(dir=root) as tmp:
        complete = Path(tmp) / "complete"
        complete.mkdir()
        meta = _build(source, base, key, center, complete)
        complete.rename(target)
    return net, meta


if __name__ == "__main__":
    print(district(dict(concert_map.load_settings(), radius_m=RADIUS_M))[0])
