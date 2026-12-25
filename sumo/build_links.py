import collections
import gzip
import heapq
import json
import math
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import pyproj

HERE = Path(__file__).resolve().parent
MAX_MISSING_M = 50


def points(text):
    return [tuple(map(float, p.split(",")[:2])) for p in text.split()]


class Net:
    def __init__(self, path):
        self.length, self.shape, self.inner = {}, {}, {}
        self.next, self.after = collections.defaultdict(dict), {}
        with gzip.open(path) as source:
            for _, e in ET.iterparse(source):
                if e.tag == "location":
                    projection = pyproj.Proj(e.get("projParameter"))
                    ox, oy = map(float, e.get("netOffset").split(","))
                    self.lonlat = lambda x, y: projection(x - ox, y - oy, inverse=True)
                    self.xy = lambda lon, lat: tuple(u + o for u, o in zip(projection(lon, lat), (ox, oy)))
                elif e.tag == "edge":
                    for lane in e.findall("lane"):
                        if e.get("function") == "internal":
                            self.inner[lane.get("id")] = points(lane.get("shape"))
                        elif lane.get("index") == "0":
                            self.length[e.get("id")] = float(lane.get("length"))
                            self.shape[e.get("id")] = points(lane.get("shape"))
                    e.clear()
                elif e.tag == "connection":
                    self._connection(e.attrib)
                    e.clear()
                elif e.tag in ("junction", "tlLogic"):
                    e.clear()

    def _connection(self, a):
        if a["from"].startswith(":"):
            self.after[f'{a["from"]}_{a["fromLane"]}'] = a.get("via")
            return
        side = int(a["fromLane"]) + int(a["toLane"])
        if a["to"] not in self.next[a["from"]] or side < self.next[a["from"]][a["to"]][0]:
            self.next[a["from"]][a["to"]] = (side, a.get("via"))

    def turn(self, a, b):
        line, via = [], self.next[a][b][1]
        while via:
            line += self.inner[via][1 if line else 0 :]
            via = self.after.get(via)
        start, end = self.shape[a][-1], self.shape[b][0]
        if len(line) < 2:
            return []
        along = [0.0]
        for p, q in zip(line, line[1:]):
            along.append(along[-1] + math.dist(p, q))
        size = along[-1] or 1
        first = [start[i] - line[0][i] for i in (0, 1)]
        last = [end[i] - line[-1][i] for i in (0, 1)]
        return [
            tuple(p[i] + first[i] * (1 - d / size) + last[i] * d / size for i in (0, 1))
            for p, d in list(zip(line, along))[1:-1]
        ]

    def between(self, a, b):
        heap, done = [(0.0, a, ())], set()
        while heap:
            d, road, path = heapq.heappop(heap)
            if road in done:
                continue
            done.add(road)
            if b in self.next.get(road, {}):
                return path
            for other in self.next.get(road, {}):
                if other not in done and d + self.length[other] <= MAX_MISSING_M:
                    heapq.heappush(heap, (d + self.length[other], other, (*path, other)))
        return None

    def link(self, a, b):
        middle = self.between(a, b)
        if middle is None:
            return None
        steps, line = (a, *middle, b), []
        for i, (p, q) in enumerate(zip(steps, steps[1:])):
            line += self.turn(p, q) if i == 0 else [*self.shape[p], *self.turn(p, q)]
        return line


def script(path):
    return json.loads(path.read_text(encoding="utf-8").split("]=" if path.stem != "meta" else "=", 1)[1].rstrip(";\n"))


def road_names(net, edges):
    known = collections.defaultdict(list)
    for name, shape in net.shape.items():
        known[round(net.length[name], 1), len(shape)].append(name)
    names = []
    for size, line in edges:
        found = [
            n for n in known[size, len(line)]
            if all(max(abs(u - v) for u, v in zip(net.lonlat(*p), q)) < 5e-6 for p, q in zip(net.shape[n], line))
        ]  # fmt: skip
        if len(found) != 1:
            raise ValueError(f"도로망에서 도로를 하나로 찾지 못했습니다. {line[0]} {found}")
        names += found
    return names


def main(path):
    net, meta = Net(path), script(HERE / "meta.js")
    names, pairs = road_names(net, meta["edges"]), set()
    for key in meta["keys"]:
        run = script(HERE / f"{key}.js")
        for track in [t["kf"] for t in run["taxis"]] + run["bg"]:
            pairs.update((a[1], b[1]) for a, b in zip(track, track[1:]) if a[1] != b[1])
    links = {}
    for a, b in sorted(pairs):
        line = net.link(names[a], names[b])
        if line is not None:
            links[f"{a},{b}"] = [[round(c, 6) for c in net.lonlat(*p)] for p in line]
    text = json.dumps(links, separators=(",", ":"))
    (HERE / "links.js").write_text(f"window.SUMO_LINKS={text};\n", encoding="utf-8", newline="\n")
    print(f"이은 도로 쌍 {len(links):,} / {len(pairs):,}, {len(text) / 1e6:.1f} MB")


if __name__ == "__main__":
    main(sys.argv[1])
