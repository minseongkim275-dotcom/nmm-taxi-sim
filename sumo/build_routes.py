import heapq
import json
import math
from pathlib import Path
import sys

import numpy as np
from scipy.spatial import cKDTree

from build_links import Net

ROOT = Path(__file__).resolve().parent.parent
WIDTHS_M = (80, 200, 500, 1500)
END_M = 150
STRAY = 12
KEEP_M = 1.5


def dense(line, step=10):
    out = []
    for a, b in zip(line, line[1:]):
        n = max(1, int(math.dist(a, b) // step))
        out += [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(n)]
    return np.array([*out, line[-1]])


def thin(line):
    keep, stack = {0, len(line) - 1}, [(0, len(line) - 1)]
    pts = np.array(line)
    while stack:
        i, j = stack.pop()
        if j - i < 2:
            continue
        d, rest = pts[j] - pts[i], pts[i + 1 : j] - pts[i]
        along = np.clip(rest @ d / ((d @ d) or 1), 0, 1)
        off = np.linalg.norm(rest - along[:, None] * d, axis=1)
        k = int(off.argmax())
        if off[k] > KEEP_M:
            keep.add(i + 1 + k)
            stack += [(i, i + 1 + k), (i + 1 + k, j)]
    return [line[i] for i in sorted(keep)]


class Matcher:
    def __init__(self, net):
        self.net, self.names = net, list(net.shape)
        self.number = {n: i for i, n in enumerate(self.names)}
        mids = [dense(net.shape[n], 60) for n in self.names]
        self.owner = np.repeat(np.arange(len(mids)), [len(m) for m in mids])
        self.points = np.vstack(mids)
        self.size = np.bincount(self.owner)

    def stray(self, guide, width):
        line = dense(guide)
        near = np.flatnonzero(((self.points >= line.min(0) - width) & (self.points <= line.max(0) + width)).all(1))
        gap = np.full(len(self.points), np.inf)
        gap[near] = cKDTree(line).query(self.points[near], distance_upper_bound=width)[0]
        return np.bincount(self.owner, gap) / self.size

    def ends(self, stray, point):
        gap = np.linalg.norm(self.points - point, axis=1)
        out = {}
        for i in np.flatnonzero((gap < END_M) & np.isfinite(stray[self.owner])):
            name = self.names[self.owner[i]]
            out[name] = min(out.get(name, END_M), float(gap[i]))
        return out

    def roads(self, guide, width):
        stray = self.stray(guide, width)
        weight = stray.tolist()
        cost = lambda n: self.net.length[n] * (1 + weight[self.number[n]] / STRAY)
        goal = self.ends(stray, guide[-1])
        heap = [(gap * 5 + cost(n), n, "") for n, gap in self.ends(stray, guide[0]).items()]
        heapq.heapify(heap)
        came = {}
        while heap:
            d, road, before = heapq.heappop(heap)
            if not road:
                path = [before]
                while came[path[-1]]:
                    path.append(came[path[-1]])
                return path[::-1]
            if road in came:
                continue
            came[road] = before
            if road in goal:
                heapq.heappush(heap, (d + goal[road] * 5, "", road))
            for other in self.net.next.get(road, {}):
                if other not in came and math.isfinite(weight[self.number[other]]):
                    heapq.heappush(heap, (d + cost(other), other, road))
        return None

    def line(self, guide):
        for width in WIDTHS_M:
            path = self.roads(guide, width)
            if path:
                break
        else:
            raise ValueError(f"도로망에서 경로를 찾지 못했습니다. {guide[0]} → {guide[-1]}")
        line = [*self.net.shape[path[0]]]
        for a, b in zip(path, path[1:]):
            line += [*self.net.turn(a, b), *self.net.shape[b]]
        pts = dense(line, 5)
        i = int(np.linalg.norm(pts[: max(2, len(pts) // 2)] - guide[0], axis=1).argmin())
        j = len(pts) // 2 + int(np.linalg.norm(pts[len(pts) // 2 :] - guide[-1], axis=1).argmin())
        return thin([tuple(p) for p in pts[i : j + 1]])


def main(net_path, routes_path, part="0/1"):
    net = Net(net_path)
    matcher = Matcher(net)
    guides = json.loads(Path(routes_path).read_text(encoding="utf-8"))
    pick, parts = map(int, part.split("/"))
    found = {}
    for key in sorted(guides)[pick::parts]:
        guide = [net.xy(*p) for p in guides[key]]
        a, b = key.split("-")
        for name, line in ((f"{a}-{b}", guide), (f"{b}-{a}", guide[::-1])):
            found[name] = [[round(c, 5) for c in net.lonlat(*p)] for p in matcher.line(line)]
    return found


if __name__ == "__main__":
    if sys.argv[1] == "join":
        routes = {}
        for name in sys.argv[2:]:
            routes.update(json.loads(Path(name).read_text(encoding="utf-8")))
        text = json.dumps(dict(sorted(routes.items())), separators=(",", ":"))
        (ROOT / "routes.js").write_text(f"window.SIM_ROUTES={text};\n", encoding="utf-8", newline="\n")
        print(f"경로 {len(routes):,}개, {len(text) / 1e6:.1f} MB")
    else:
        Path(sys.argv[4]).write_text(json.dumps(main(sys.argv[1], sys.argv[2], sys.argv[3])), encoding="utf-8")
