"""Convert one completed live run into seekable, lane-accurate web replay files.

The FCD is streamed twice and the network once. Only lanes that vehicles used, the
short links between observed samples and the Jamsil core stay in memory. Nothing is
published until every file of the new recording has been written.
"""

import argparse
from datetime import datetime, timezone
import gzip
import heapq
import json
import math
from pathlib import Path
import re
import shutil
from statistics import median
from uuid import uuid4
from xml.parsers import expat

import pyproj

from . import live_safety
from .build_map import HERE, fingerprint
from .demand import boundary
from .roads import passenger

FORMAT = 1
CHUNK_S = 45
CELL_M = 100
CORE_M = 2500
MAX_LINK_M = 400
LOOKBACK_STEPS = 2
ORIGIN_CLOCK = "21:30"
UNFINISHED = {"prepared", "preparing", "running", "simulating", "failed"}
EVENT_FIELDS = ("t", "event", "taxi_id", "request_id", "trip_no", "zone")
REQUIRED_FILES = ("run.json", "curb_edges.json", "events.jsonl", "metrics.json")


class _Stop(Exception):
    pass


def _open(path):
    return gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _pack(path, value):
    with path.open("wb") as f:
        with gzip.GzipFile(filename="", fileobj=f, mode="wb", compresslevel=6, mtime=0) as out:
            out.write(_dumps(value).encode())


def _number(attrs, key):
    try:
        value = float(attrs[key])
    except (KeyError, ValueError):
        return None
    return value if math.isfinite(value) else None


def fcd_path(folder):
    for name in ("fcd.xml.gz", "fcd.xml"):
        if (folder / name).is_file():
            return folder / name
    raise ValueError(f"주행 기록 fcd.xml 또는 fcd.xml.gz가 없습니다. {folder}")


def read_fcd(path, start, end, on_step, on_vehicle):
    """Stream time steps inside [start, end] without building a tree."""
    active = False

    def handle(name, a):
        nonlocal active
        if name == "vehicle":
            if active:
                on_vehicle(a)
        elif name == "timestep":
            t = float(a["time"])
            if end is not None and t > end + 1e-6:
                raise _Stop
            active = start is None or t >= start - 1e-6
            if active:
                on_step(t)

    reader = expat.ParserCreate()
    reader.StartElementHandler = handle
    try:
        with _open(path) as source:
            reader.ParseFile(source)
    except _Stop:
        pass
    except (expat.ExpatError, EOFError) as error:
        raise ValueError(f"주행 기록이 중간에 끊겼거나 손상되었습니다. {error}") from error


def kind_of(attrs):
    return "taxi" if attrs.get("type", "").split("@")[0].startswith("taxi") else "background"


def cell_of(x, y):
    return math.floor(x / CELL_M), math.floor(y / CELL_M)


class Scan:
    """First FCD pass: what was used, and which lane pairs need a real connection."""

    def __init__(self, path, start=None, end=None):
        self.lanes = {}
        self.times = []
        self.pairs = {}
        self.cells = set()
        self.probes = []
        self.kinds = {}
        self.taxis = {}
        self.missing = 0
        self._previous = {}
        read_fcd(path, start, end, self._step, self._vehicle)
        del self._previous
        if len(self.times) < 2:
            raise ValueError("재생 구간에 주행 기록이 두 시점 이상 필요합니다.")
        self.step = min(b - a for a, b in zip(self.times, self.times[1:]))
        if self.step <= 0:
            raise ValueError("주행 기록의 시각이 순서대로 증가하지 않습니다.")
        if not self.lanes:
            raise ValueError("재생 구간에 차로 위치가 있는 차량이 없습니다.")
        self.gaps = [
            [a, b] for a, b in zip(self.times, self.times[1:]) if b - a > 1.5 * self.step
        ]

    def _step(self, t):
        self.times.append(t)

    def _vehicle(self, a):
        lane, pos, speed = a.get("lane"), _number(a, "pos"), _number(a, "speed")
        x, y = _number(a, "x"), _number(a, "y")
        if not lane or None in (pos, speed, x, y):
            self.missing += 1
            return
        t = self.times[-1]
        name = a["id"]
        index = self.lanes.get(lane)
        if index is None:
            index = self.lanes[lane] = len(self.lanes)
            if len(self.probes) < 100:
                self.probes.append((index, pos, x, y))
        kind = self.kinds.get(name)
        if kind is None:
            kind = self.kinds[name] = kind_of(a)
        if kind == "taxi":
            self.taxis.setdefault(name, [t, t])[1] = t
        before = self._previous.get(name)
        if before is not None and before[1] != index:
            dt = t - before[0]
            budget = min(MAX_LINK_M, max(before[2], speed) * dt * 1.5 + 5)
            key = before[1], index
            if budget > self.pairs.get(key, 0):
                self.pairs[key] = budget
            # Skipped short lanes begin somewhere around these two positions.
            if math.dist((x, y), before[3:]) <= MAX_LINK_M:
                x0, y0 = cell_of(min(x, before[3]), min(y, before[4]))
                x1, y1 = cell_of(max(x, before[3]), max(y, before[4]))
                for i in range(x0 - 1, x1 + 2):
                    for j in range(y0 - 1, y1 + 2):
                        self.cells.add((i, j))
        self._previous[name] = (t, index, speed, x, y)


def _rank(kind):
    family = kind.removeprefix("highway.").removesuffix("_link")
    if family in ("motorway", "trunk", "primary", "secondary"):
        return 1
    return 2 if family in ("tertiary", "unclassified") else 3


def _shape(text):
    return [tuple(map(float, p.split(",")[:2])) for p in text.split()]


def _flat(points, digits):
    result = []
    for x, y in points:
        pair = [round(x, digits), round(y, digits)]
        if result[-2:] != pair:
            result.extend(pair)
    return result


class LaneMap:
    """One streaming pass over the executed SUMO network."""

    def __init__(self, path, settings, scan, roads_path, net_sha256):
        self.ids = dict(scan.lanes)
        self.rows = [None] * len(self.ids)
        self.next = [[] for _ in self.rows]
        self.edges = {}
        self.members = []
        self.names = []
        self.junctions = []
        self.center = None
        self.road_count = 0
        self._settings = settings
        self._cells = scan.cells
        self._used_edges = {lane.rsplit("_", 1)[0] for lane in self.ids}
        self._edge = {}
        self._drawn = False
        with roads_path.open("wb") as raw:
            with gzip.GzipFile(filename="", fileobj=raw, mode="wb", compresslevel=5, mtime=0) as out:
                self._out = out
                reader = expat.ParserCreate()
                reader.StartElementHandler = self._handle
                try:
                    with _open(path) as source:
                        reader.ParseFile(source)
                except (expat.ExpatError, EOFError) as error:
                    raise ValueError(f"SUMO 도로망을 읽지 못했습니다. {error}") from error
                if self.center is None:
                    raise ValueError("SUMO 도로망에 투영 정보가 없습니다.")
                tail = dict(
                    edge_count=self.road_count,
                    source="© OpenStreetMap contributors · Geofabrik",
                    net_sha256=net_sha256,
                )
                out.write(("]," + _dumps(tail)[1:]).encode())
                self._out = None
        missing = [lane for lane, i in self.ids.items() if self.rows[i] is None]
        if missing:
            raise ValueError(f"주행 차로 {len(missing)}개가 도로망에 없습니다. 예: {missing[0]}")

    def _handle(self, name, a):
        if name == "connection":
            i = self.ids.get(a["from"] + "_" + a["fromLane"])
            if i is not None:
                j = self.ids.get(a.get("via") or a["to"] + "_" + a["toLane"])
                if j is not None and j not in self.next[i]:
                    self.next[i].append(j)
        elif name == "lane":
            self._lane(a)
        elif name == "edge":
            self._edge = a
            self._drawn = False
        elif name == "junction":
            if a.get("type") == "internal" or len(a.get("shape", "").split()) < 3:
                return
            x, y = float(a["x"]), float(a["y"])
            if self._core(x, y) or cell_of(x, y) in self._cells:
                self.junctions.append(_flat(_shape(a["shape"]), 1))
        elif name == "location":
            self._location(a)

    def _location(self, a):
        projection = pyproj.Proj(a["projParameter"])
        dx, dy = map(float, a["netOffset"].split(","))

        def xy(lon, lat):
            x, y = projection(lon, lat)
            return x + dx, y + dy

        self.center = xy(self._settings["center"]["lon"], self._settings["center"]["lat"])
        ring = boundary(self._settings)["geometry"]["coordinates"][0]
        head = dict(
            center=[round(v, 1) for v in self.center],
            boundary=[[round(v, 1) for v in xy(*p[:2])] for p in ring],
        )
        self._out.write((_dumps(head)[:-1] + ',"roads":[').encode())

    def _core(self, x, y):
        return math.dist((x, y), self.center) <= CORE_M

    def _lane(self, a):
        edge = self._edge
        function = edge.get("function")
        lane = a["id"]
        index = self.ids.get(lane)
        if index is None and (function not in (None, "", "internal") or not passenger(a)):
            return
        if self.center is None:
            raise ValueError("SUMO 도로망에 투영 정보가 없습니다.")
        internal = function == "internal"
        text = a["shape"]
        x, y = map(float, text.split(" ", 1)[0].split(",")[:2])
        points = None
        if not internal and not self._drawn and passenger(a):
            self._drawn = True
            if math.dist((x, y), self.center) <= self._settings["radius_m"] * 1.002:
                points = _shape(text)
                flat = _flat(points, 1)
                if len(flat) >= 4:
                    row = _dumps([_rank(edge.get("type", "")), *flat])
                    self._out.write((("," if self.road_count else "") + row).encode())
                    self.road_count += 1
        key = edge["id"]
        if not (
            index is not None
            or key in self._used_edges
            or self._core(x, y)
            or cell_of(x, y) in self._cells
        ):
            return
        if index is None:
            index = self.ids[lane] = len(self.rows)
            self.rows.append(None)
            self.next.append([])
        group = self.edges.get(key)
        if group is None:
            group = self.edges[key] = len(self.members)
            self.members.append([])
            self.names.append("" if internal else edge.get("name", ""))
        self.members[group].append(index)
        # Keep even degenerate shapes drawable; SUMO has a few 0.1 m links.
        flat = _flat(points or _shape(text), 2)
        if len(flat) < 4:
            flat = flat + flat
        width = float(a.get("width", "3.2"))
        order = int(a.get("index", "0"))
        self.rows[index] = [group, int(internal), width, float(a["length"]), flat, order]

    def connect(self, start, end, budget):
        """Shortest legal lane sequence, or None. Never bridge an unlinked pair."""
        rows = self.rows
        heap = [(0.0, 0, start, (start,))]
        done = set()
        serial = 0
        while heap:
            cost, _, lane, steps = heapq.heappop(heap)
            if lane == end:
                return list(steps)
            if lane in done or len(steps) > 24:
                continue
            done.add(lane)
            options = [(j, 0 if j == end else rows[j][3]) for j in self.next[lane]]
            options += [(j, 0.5) for j in self.members[rows[lane][0]] if j != lane]
            for j, extra in options:
                if j not in done and cost + extra <= budget:
                    serial += 1
                    heapq.heappush(heap, (cost + extra, serial, j, steps + (j,)))
        return None

    def travel(self, steps, start, end):
        """Distance along connected lanes; a sibling change happens at entry position."""
        total = 0.0
        entry = start
        for lane, after in zip(steps, steps[1:]):
            if self.rows[lane][0] == self.rows[after][0]:
                entry = min(entry, self.rows[after][3])
            else:
                total += max(0.0, self.rows[lane][3] - entry)
                entry = 0.0
        return total + end - entry

    def side(self, index, pos, x, y):
        """Signed distance to the right of the lane at a longitudinal position."""
        length, flat = self.rows[index][3:5]
        points = list(zip(flat[::2], flat[1::2]))
        spans = [math.dist(p, q) for p, q in zip(points, points[1:])]
        remain = max(0.0, min(1.0, pos / length if length else 0)) * sum(spans)
        for (ax, ay), (bx, by), d in zip(points, points[1:], spans):
            if d > 0 and (remain <= d or (bx, by) == points[-1]):
                ux, uy = (bx - ax) / d, (by - ay) / d
                px, py = ax + ux * remain, ay + uy * remain
                return (x - px) * uy - (y - py) * ux, math.dist((x, y), (px, py))
            remain -= d
        return 0.0, math.dist((x, y), points[0])


class ChunkWriter:
    """Second FCD pass. At most two adjacent chunks are held in memory."""

    def __init__(self, folder, scan, lanes, links, chunk_s, identity):
        self.folder, self.scan, self.lanes, self.links = folder, scan, lanes, links
        self.identity = identity
        first, last = scan.times[0], scan.times[-1]
        count = max(1, math.ceil((last - first) / chunk_s - 1e-9))
        if count > 1 and last - (first + (count - 1) * chunk_s) < 2 * scan.step:
            count -= 1
        self.bounds = [
            (first + k * chunk_s, last if k == count - 1 else first + (k + 1) * chunk_s)
            for k in range(count)
        ]
        self.done = []
        self.breaks = dict(gap=0, disconnected=0, jump=0, backward=0)
        self.peak = dict(taxi=0, background=0)
        self._open = {}
        self._low = 0
        self._now = dict(taxi=0, background=0)

    def step(self, t):
        self._count()
        self.t = t
        step = self.scan.step
        while self._low < len(self.bounds) and t > self.bounds[self._low][1] + step + 1e-6:
            self._flush(self._low)
            self._low += 1
        self._targets = []
        for k in range(self._low, len(self.bounds)):
            if t < self.bounds[k][0] - LOOKBACK_STEPS * step - 1e-6:
                break
            self._targets.append(self._open.setdefault(k, {}))

    def _count(self):
        for kind, n in self._now.items():
            self.peak[kind] = max(self.peak[kind], n)
            self._now[kind] = 0

    def vehicle(self, a):
        lane, pos, speed = a.get("lane"), _number(a, "pos"), _number(a, "speed")
        x, y = _number(a, "x"), _number(a, "y")
        if not lane or None in (pos, speed, x, y):
            return
        name = a["id"]
        kind = self.scan.kinds[name]
        self._now[kind] += 1
        index = self.scan.lanes[lane]
        side = 0
        if kind == "taxi" and speed < 0.1:
            offset, _ = self.lanes.side(index, pos, x, y)
            # A roadside bay is a recorded position, not a displaced driving lane.
            if 1 <= abs(offset) <= 20:
                side = round(offset, 1)
        sample = (self.t, index, pos, speed, side)
        for chunk in self._targets:
            chunk.setdefault(name, []).append(sample)

    def close(self):
        self._count()
        for k in range(self._low, len(self.bounds)):
            self._flush(k)

    def problem(self, a, b):
        dt = b[0] - a[0]
        if dt > 1.5 * self.scan.step:
            return "gap"
        if a[1] == b[1]:
            distance = b[2] - a[2]
        else:
            steps = self.links.get((a[1], b[1]))
            if steps is None:
                return "disconnected"
            distance = self.lanes.travel(steps, a[2], b[2])
        if distance < -1:
            return "backward"
        return "jump" if distance > max(a[3], b[3]) * dt * 1.5 + 5 else None

    def _flush(self, k):
        low, high = self.bounds[k]
        vehicles = []
        count = 0
        for name, samples in self._open.pop(k, {}).items():
            segments = []
            current = [samples[0]]
            for a, b in zip(samples, samples[1:]):
                reason = self.problem(a, b)
                if reason:
                    if low < b[0] <= high:
                        self.breaks[reason] += 1
                    segments.append(current)
                    current = []
                current.append(b)
            segments.append(current)
            encoded = [encode(compress(s), low) for s in segments]
            count += sum(len(s[0]) for s in encoded)
            vehicles.append([name, int(self.scan.kinds[name] == "taxi"), encoded])
        path = f"chunk-{k:04d}.json.gz"
        _pack(self.folder / path, dict(**self.identity, start=low, end=high, vehicles=vehicles))
        self.done.append(
            dict(file=path, start=low, end=high, vehicles=len(vehicles), samples=count)
        )


def compress(samples):
    """Drop the inside of a standstill while retaining its first and last sample."""
    result = samples[:1]
    for i in range(1, len(samples)):
        sample = samples[i]
        if i + 1 < len(samples):
            still = all(
                s[1:3] == sample[1:3] and s[3] < 0.05 and s[4] == sample[4]
                for s in (samples[i - 1], sample, samples[i + 1])
            )
            if still:
                continue
        result.append(sample)
    return result


def encode(samples, origin):
    """Columns: time deltas (cs), lane, position (cm), speed (dm/s), optional side (m)."""
    ticks = [round((s[0] - origin) * 100) for s in samples]
    row = [
        [ticks[0], *(b - a for a, b in zip(ticks, ticks[1:]))],
        [s[1] for s in samples],
        [round(s[2] * 100) for s in samples],
        [round(s[3] * 10) for s in samples],
    ]
    if any(s[4] for s in samples):
        row.append([s[4] for s in samples])
    return row


def read_events(path):
    rows = []
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
                t = float(item["t"])
                if not math.isfinite(t) or not isinstance(item["event"], str):
                    raise ValueError
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError(f"배차 사건 {number}번째 줄을 읽을 수 없습니다.") from error
            row = [t, *(item.get(key) for key in EVENT_FIELDS[1:])]
            if item["event"] == "assigned" and item.get("candidates"):
                row.append(options(item["candidates"]))
            rows.append(row)
    # Python's sort is stable, so same-second events keep the engine's order.
    rows.sort(key=lambda r: r[0])
    return rows


def options(records):
    """Condense the logged candidates to each curb's best taxi and rejection counts."""
    zones = {}
    for r in records:
        if not isinstance(r, dict) or r.get("zone") is None:
            continue
        row = zones.setdefault(r["zone"], dict(zone=r["zone"], usable=0, rejected={}))
        if r.get("walk_s") is not None:
            row["walk_s"] = r["walk_s"]
        if r.get("rejected") or r.get("board_s") is None:
            reason = str(r.get("rejected") or "unknown")
            row["rejected"][reason] = row["rejected"].get(reason, 0) + 1
            continue
        row["usable"] += 1
        if row.get("board_s") is None or r["board_s"] < row["board_s"]:
            row.update({k: r.get(k) for k in ("taxi_id", "eta_s", "delay_s", "board_s")})
    return clean(list(zones.values()))


def summarize(events):
    """Whole-run outcomes from observed events. Percentiles carry their sample size."""
    asked, boarded, dropped, trips = {}, {}, {}, {}
    for t, event, taxi, request, trip, *_ in events:
        if event == "requested" and request is not None:
            asked.setdefault(request, t)
        elif event == "boarded" and request is not None:
            boarded.setdefault(request, t)
            trips.setdefault(taxi, set()).add(trip if trip is not None else request)
        elif event == "dropped" and request is not None:
            dropped.setdefault(request, t)
    waits = sorted(t - asked[r] for r, t in boarded.items() if r in asked)
    return dict(
        requests=len(asked),
        boarded=len(boarded),
        dropped=len(dropped),
        not_boarded=len(asked.keys() - boarded.keys()),
        not_dropped=len(boarded.keys() - dropped.keys()),
        reused_taxis=sum(len(v) > 1 for v in trips.values()),
        extra_trips=sum(len(v) - 1 for v in trips.values()),
        wait_samples=len(waits),
        wait_median_s=median(waits) if waits else None,
        wait_p95_s=waits[math.ceil(0.95 * len(waits)) - 1] if waits else None,
    )


def clean(value):
    """JSON-safe copy; an engine NaN is a missing observation, not a number."""
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def vehicle_sizes(folder):
    """Read vType dimensions, stopping before the potentially large vehicle list."""
    sizes = {k: dict(length=5.0, width=1.8, source="SUMO passenger 기본값") for k in ("taxi", "background")}

    def handle(name, a):
        if name in ("vehicle", "trip", "flow", "route"):
            raise _Stop
        if name == "vType":
            kind = a.get("id", "")
            if kind in sizes and _number(a, "length"):
                sizes[kind].update(length=_number(a, "length"), source=path.name)
                sizes[kind]["width"] = _number(a, "width") or 1.8

    for path in sorted(folder.glob("*.xml*")):
        if not re.search(r"\.(rou|add)\.xml(\.gz)?$", path.name):
            continue
        reader = expat.ParserCreate()
        reader.StartElementHandler = handle
        try:
            with _open(path) as source:
                reader.ParseFile(source)
        except _Stop:
            pass
        except (expat.ExpatError, EOFError):
            continue
    return sizes


def _check_coordinates(scan, lanes):
    for index, pos, x, y in scan.probes:
        _, distance = lanes.side(index, pos, x, y)
        if distance > 40:
            raise ValueError("주행 좌표와 도로망 좌표가 다릅니다. FCD는 SUMO 투영 XY(m)여야 합니다.")


def _curbs(source, lanes):
    result = {}
    for zone, curb in source.items():
        index = lanes.ids.get(curb["lane"])
        if index is None:
            raise ValueError(f"{zone} 승차장 차로가 도로망에 없습니다.")
        keys = ("name", "street", "edge", "start", "end", "x", "y", "slots", "offset_m")
        result[zone] = dict(lane=index, **{k: curb.get(k) for k in keys})
    return result


def export_replay(folder, net_path, output_dir, *, start=None, end=None, chunk_s=CHUNK_S):
    """Publish output_dir/manifest.json last. The recorded range is kept unless clipped."""
    folder, net_path, output_dir = Path(folder), Path(net_path), Path(output_dir)
    absent = [name for name in REQUIRED_FILES if not (folder / name).is_file()]
    if absent:
        raise ValueError(f"완료된 실행 폴더에 필요한 파일이 없습니다. {', '.join(absent)}")
    if chunk_s <= 0 or (start is not None and end is not None and start >= end):
        raise ValueError("재생 시작·종료 시각과 청크 길이를 확인해 주세요.")
    run = _load(folder / "run.json")
    if run.get("policy") != "live":
        raise ValueError("실시간 배차(live) 기록만 주행 재생으로 변환할 수 있습니다.")
    if run.get("stage") in UNFINISHED:
        raise ValueError(f"아직 완료되지 않은 실행입니다. stage={run['stage']}")
    fcd = fcd_path(folder)
    digest = fingerprint(net_path)
    if digest != run["network"]["net_sha256"]:
        raise ValueError("실행에 사용한 도로망과 지정한 도로망의 해시가 다릅니다.")

    print("[변환 1/4] 배차 사건과 주행 차로 확인", flush=True)
    events = read_events(folder / "events.jsonl")
    metrics = clean(_load(folder / "metrics.json"))
    scan = Scan(fcd, start, end)
    # Recomputed from the raw files, so runs saved with the old counts are corrected here.
    safety = live_safety.analyse(folder, run, metrics, window=(scan.times[0], scan.times[-1]))
    if safety["status"] == "unavailable":
        metrics = dict(metrics, safety=safety)  # the old counts stay, described by ``safety``
    else:
        metrics = live_safety.overlay(metrics, safety)
    safe =re.sub(r"[^A-Za-z0-9_.-]", "_", str(run["run_id"])).lstrip(".") or "run"
    name = f"{safe}-{uuid4().hex[:8]}"
    output_dir.mkdir(parents=True, exist_ok=True)
    work = output_dir / f".partial-{name}"
    work.mkdir()
    final = output_dir / name
    identity = dict(format=FORMAT, run_id=run["run_id"], net_sha256=digest)
    try:
        print("[변환 2/4] 같은 도로망에서 차로와 광역 지도 추출", flush=True)
        lanes = LaneMap(net_path, run["settings"], scan, work / "roads.json.gz", digest)
        _check_coordinates(scan, lanes)
        curbs = _curbs(_load(folder / "curb_edges.json"), lanes)
        links = {}
        for (a, b), budget in scan.pairs.items():
            steps = lanes.connect(a, b, budget)
            if steps:
                links[a, b] = steps
        _pack(
            work / "lanes.json.gz",
            dict(
                **identity,
                lanes=lanes.rows,
                names=lanes.names,
                links=list(links.values()),
                junctions=lanes.junctions,
            ),
        )
        print("[변환 3/4] 시간별 주행 기록 작성", flush=True)
        writer = ChunkWriter(work, scan, lanes, links, chunk_s, identity)
        read_fcd(fcd, start, end, writer.step, writer.vehicle)
        writer.close()
        _pack(work / "events.json.gz", dict(**identity, fields=EVENT_FIELDS, events=events))
        _pack(work / "metrics.json.gz", dict(**identity, metrics=metrics))

        print("[변환 4/4] 재생 목록 공개", flush=True)
        kinds = list(scan.kinds.values())
        manifest = dict(
            **identity,
            policy="live",
            seed=run.get("seed"),
            pattern=run.get("pattern"),
            supply=run.get("supply"),
            level=run.get("level"),
            stage=run.get("stage"),
            exported_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            origin_clock=ORIGIN_CLOCK,
            simulation=dict(
                start=0,
                end=metrics.get("end_s") or run.get("end_s"),
                planned_end=run["settings"].get("end_s"),
            ),
            window=dict(start=scan.times[0], end=scan.times[-1], step=scan.step, gaps=scan.gaps),
            center=[round(v, 1) for v in lanes.center],
            counts=dict(
                taxi=kinds.count("taxi"),
                background=kinds.count("background"),
                background_total=run.get("background_count"),
                peak=writer.peak,
                missing_samples=scan.missing,
                breaks=writer.breaks,
            ),
            vehicles=vehicle_sizes(folder),
            taxis=[[k, *v] for k, v in sorted(scan.taxis.items())],
            curbs=curbs,
            files={
                key: f"{name}/{key}.json.gz" for key in ("roads", "lanes", "events", "metrics")
            },
            chunks=[dict(c, file=f"{name}/{c['file']}") for c in writer.done],
            summary=summarize(events),
            safety=live_safety.for_web(safety),
            metrics={
                k: v
                for k, v in metrics.items()
                if v is None or isinstance(v, (int, float, str, bool))
            },
            traffic={
                k: v for k, v in (metrics.get("traffic") or {}).items() if k != "sites"
            },
            sources=["© OpenStreetMap contributors (ODbL 1.0) · Geofabrik", "SUMO FCD · 배차 사건 기록"],
        )
        payload = _dumps(manifest)
        work.rename(final)
        pending = output_dir / f".manifest-{name}.tmp"
        try:
            pending.write_text(payload, encoding="utf-8")
            pending.replace(output_dir / "manifest.json")
        finally:
            if pending.exists():
                pending.unlink()
    except BaseException:
        for path in (work, final):
            if path.exists():
                shutil.rmtree(path)
        raise
    print(
        f"재생 {scan.times[0]:g}~{scan.times[-1]:g}초 · 택시 {manifest['counts']['taxi']}대 · "
        f"일반차 {manifest['counts']['background']}대 · 끊긴 이동 {sum(writer.breaks.values())}건",
        flush=True,
    )
    for line in live_safety.lines(safety):
        print(f"[안전] {line}", flush=True)
    return manifest


def latest_run(runs):
    """Newest completed live run that still has its FCD."""
    for path in sorted(runs.glob("*/run.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        run = _load(path)
        has_fcd = any((path.parent / n).is_file() for n in ("fcd.xml.gz", "fcd.xml"))
        if run.get("policy") == "live" and run.get("stage") not in UNFINISHED and has_fcd:
            return path.parent
    raise ValueError("다시 변환할 완료된 실시간 배차 기록이 없습니다.")


def find_network(folder, root):
    run = _load(folder / "run.json")
    wanted = run["network"]["net_sha256"]
    if run.get("network_path") and Path(run["network_path"]).is_file():
        return Path(run["network_path"])  # export_replay still verifies its hash
    for path in sorted(root.rglob("*.net.xml*"), key=lambda p: p.stat().st_mtime, reverse=True):
        if path.is_file() and fingerprint(path) == wanted:
            return path
    raise ValueError("실행 기록과 같은 도로망 파일을 찾지 못했습니다. --net으로 지정해 주세요.")


def main(argv=None):
    p = argparse.ArgumentParser(description="SUMO를 다시 실행하지 않고 주행 재생 파일만 다시 만듭니다.")
    p.add_argument("run", nargs="?", type=Path, help="실행 폴더. 생략하면 가장 최근의 완료 기록")
    p.add_argument("--net", type=Path, help="실행한 .net.xml.gz. 생략하면 해시로 찾음")
    p.add_argument("--output", type=Path, default=HERE / "data" / "live")
    p.add_argument("--start", type=float, help="재생 시작(초). 생략하면 기록 전체")
    p.add_argument("--end", type=float, help="재생 종료(초)")
    p.add_argument("--chunk", type=float, default=CHUNK_S, help="청크 길이(초)")
    args = p.parse_args(argv)
    try:
        folder = args.run or latest_run(HERE / "runs")
        net = args.net or find_network(folder, HERE / "map")
        export_replay(
            folder, net, args.output, start=args.start, end=args.end, chunk_s=args.chunk
        )
    except (OSError, ValueError) as error:
        p.exit(1, f"주행 재생 변환 실패: {error}\n")


if __name__ == "__main__":
    main()
