"""한 회차의 외생 세계. 관객 → 퇴장 → 일행 → 접수, 초기 택시와 배경 교통.

여기서 만든 것은 환경만 읽는다. 배차 정책과 예측기는 공개된 사건만 받는다.
people()은 도로망 없이 계산하고, prepare()가 지도와 SUMO 입력 파일을 붙인다.
"""

import hashlib
import math
import random

from . import config as cfg

PICKUP_GAP_M = 10.0
SKEWED = {"A": 0.8, "B": 0.1, "C": 0.1}
CROSSING_S = 60  # 횡단 대기 최대. 가정값
BAND_MIX = {"outer": "far"}  # 5km 밖은 외곽 하차 도로에 내린 것으로 두고 외부 운행 시간을 더한다


def _gamma2(x, scale):
    """CDF of a gamma distribution with shape 2, in minutes."""
    return 0.0 if x <= 0 else 1 - math.exp(-x / scale) * (1 + x / scale)


def _parts(c):
    """[(share, function minute -> CDF, sampler)] relative to the actual end."""
    wave = lambda scale, late: (
        lambda x: _gamma2(x - late, scale),
        lambda rng: late + rng.gammavariate(2, scale),
    )
    main = {
        "dispersed": [(1.0, *wave(5.0, 0))],
        "concentrated": [(1.0, *wave(1.5, 0))],
        "skewed": [(1.0, *wave(1.5, 0))],
        "second_wave": [(0.7, *wave(1.5, 0)), (0.3, *wave(5.0, 15))],
    }[c["exit_pattern"]]
    early = (lambda x: min(1.0, max(0.0, (x + 10) / 10)), lambda rng: rng.uniform(-10, 0))
    rest = 1 - c["early_share"]
    return [(c["early_share"], *early), *((share * rest, f, g) for share, f, g in main)]


def gate_flow(arrivals, capacity):
    """People through one gate per minute, carrying a queue over. Returns (passed, left)."""
    passed, queue = [], 0
    for n in arrivals:
        queue += n
        out = min(queue, capacity)
        passed.append(out)
        queue -= out
    return passed, queue


class Gate:
    """Delay of one gate for a crowd that follows the exit pattern."""

    START = -10

    def __init__(self, people, parts, capacity, minutes=240):
        curve = [
            round(people * sum(s * f(self.START + m) for s, f, _ in parts)) for m in range(minutes + 1)
        ]
        self.arrivals = [b - a for a, b in zip(curve, curve[1:])]
        self.passed, self.left = gate_flow(self.arrivals, capacity)

    def leave(self, x):
        """Minute at which someone reaching the gate at minute x gets through."""
        place = x - self.START
        m = min(int(place), len(self.arrivals) - 1)
        position = sum(self.arrivals[:m]) + (place - m) * self.arrivals[m]
        done = 0
        for k, n in enumerate(self.passed):
            if n and done + n >= position:
                return max(x, self.START + k + (position - done) / n)
            done += n
        return max(x, self.START + len(self.passed))


def _pick(rng, shares):
    x = rng.random()
    for name, share in shares.items():
        x -= share
        if x < 0:
            return name
    return max(shares, key=shares.get)


def _opaque(prefix, *parts):
    return prefix + hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:8]


def people(c, roads, walk_s=None):
    """Exogenous people and taxis. roads: {waits: [...], drops: {band: [...]}} of the map."""
    if walk_s is None:
        from ..demand import load_settings

        walk_s = load_settings()["walk_s"]
    seed = cfg.seeds(c["seed"])
    rng = {name: random.Random(value) for name, value in seed.items()}
    show = rng["show"]
    attended = round(c["attendance"] * min(1.0, max(0.0, c["turnout"] + show.gauss(0, 0.02))))
    spread = c["usage_spread"]
    usage = min(1.0, c["usage_rate"] * math.exp(show.gauss(0, spread) - spread**2 / 2))
    target = round(attended * usage)
    end = c["plan_end_s"] + c["actual_end_offset_s"]
    shares = SKEWED if c["exit_pattern"] == "skewed" else c["gate_shares"]
    parts = _parts(c)
    gates = {
        g: Gate(attended * share, parts, c["gate_capacity_per_min"]) for g, share in shares.items()
    }
    calls, after, total = [], 0, 0
    while total < target:
        i = len(calls) + after
        size = min(int(_pick(rng["parties"], c["party_mix"])), target - total)
        consent = rng["parties"].random() < c["pool_consent"]
        total += size
        gate = _pick(rng["gates"], shares)
        x = rng["gates"].random()
        for share, _, sample in parts:
            x -= share
            if x < 0:
                break
        exit_s = end + round(60 * gates[gate].leave(sample(rng["gates"])))
        timing = _pick(rng["calls"], c["request_timing"])
        low, high = dict(early=(-600, -120), exit=(0, 180), curb=(240, 600))[timing]
        request_s = max(1, exit_s + rng["calls"].randint(low, high))
        limit = int(_pick(rng["calls"], c["wait_limits_s"]))
        factor = rng["walks"].uniform(*c["walk_factor"])
        walks = {
            z: round(walk_s[gate][z] * factor + rng["walks"].uniform(0, CROSSING_S)) for z in cfg.ZONES
        }
        near = sorted((w, z) for z, w in walks.items() if w <= c["max_walk_s"])
        x, y = rng["calls"].random(), rng["calls"].random()
        others = near[1:]
        chosen = near[0] if x < c["nearest_preference"] or not others else others[int(y * len(others))]
        band = _pick(rng["destinations"], c["destination_mix"])
        places = roads["drops"][BAND_MIX.get(band, band)]
        place = places[rng["destinations"].randrange(len(places))]
        extra = rng["destinations"].randint(*c["outer_service_s"])
        late = rng["calls"].random() < c["late_report_share"]
        # 신청 때 일행이 말한 준비 시각. 실제 퇴장은 환경만 안다.
        declared = max(request_s, exit_s + rng["calls"].randint(-90, 90))
        if request_s > c["intake_until_s"]:
            after += 1
            calls.append(dict(headcount=size, request_s=request_s, outside=True))
            continue
        name = _opaque("C-", seed["calls"], i)
        calls.append(
            dict(
                call_id=name,
                party_id=_opaque("P-", seed["calls"], i),
                headcount=size,
                gate_id=gate,
                preferred_zone_id=chosen[1],
                eligible_zones=[z for _, z in near],
                walks=walks,
                exit_s=exit_s,
                declared_ready_s=declared,
                request_s=request_s,
                request_timing=timing,
                wait_limit_s=request_s + limit,
                pool_consent=consent,
                destination=dict(place, band=band),
                outside_s=extra if band == "outer" else 0,
                report_delay_s=c["late_report_s"] if late else 0,
            )
        )
    outside = sum(r["headcount"] for r in calls if r.get("outside"))
    calls = sorted((r for r in calls if not r.get("outside")), key=lambda r: (r["request_s"], r["call_id"]))
    taxis = _taxis(c, roads, rng["supply"])
    return dict(
        show=dict(
            attended=attended,
            usage_rate_drawn=usage,
            service_people=total,
            people_after_intake=outside,
            actual_end_s=end,
            gate_people_left=sum(g.left for g in gates.values()),
        ),
        calls=calls,
        taxis=taxis,
        demand_group_id=cfg.digest(calls)[:16],
        seeds=seed,
        gates={
            g: dict(arrivals=x.arrivals, passed=x.passed, start_s=end + 60 * Gate.START)
            for g, x in gates.items()
        },
    )


def _taxis(c, roads, rng):
    """Start places on legal waiting roads 1~3 km away. Some start at a stand's waiting area."""
    rows = []
    n = c["taxis"]
    onsite = round(n * c["onsite_share"])
    for i in range(n):
        place = roads["waits"][rng.randrange(len(roads["waits"]))]
        zone = cfg.ZONES[i % 3] if i < onsite else None
        a, b, d = rng.random(), rng.random(), rng.random()
        from_s = rng.randrange(0, 3600)
        until_s = rng.randrange(3600, c["end_s"])
        job_s = rng.randrange(0, 5400)
        job_length = rng.randrange(300, 1200)
        rows.append(
            dict(
                taxi_id=f"V-{i:03d}",
                edge=place["edge"],
                radius_m=place["radius_m"],
                stage_zone=zone,
                seats=3,
                shift_from_s=from_s if zone is None and a < c["late_shift_share"] else 0,
                shift_until_s=until_s if b < c["early_leave_share"] else c["end_s"] + 1,
                other_jobs=[[job_s, job_s + job_length]] if zone is None and d < c["other_job_share"] else [],
            )
        )
    return rows


# SUMO 입력 ------------------------------------------------------------------

# 이 항목은 같은 외생 세계에서 정책·관측·전달만 바꾸므로 pair_id에 넣지 않는다.
RUN_KEYS = (
    "recommend_accept", "sensor_gaps", "report_gaps", "forecast_delay_s", "forecast_outages", "quote_mode",
)  # fmt: skip


def pair_id(c, map_key):
    parts = {k: v for k, v in c.items() if k not in RUN_KEYS}
    return "W-" + cfg.digest([cfg.VERSION, map_key, parts])[:12]


def drivable(plan, path):
    from ..trip_safety import follow_lanes

    links = plan.links
    pairs = (links.pairs(a, b) for a, b in zip(path, path[1:]))
    lengths = (float(plan.length[i]) for i in path[:-1])
    return len(path) > 1 and follow_lanes(pairs, lengths, dict.fromkeys(range(8), 0.0)) == len(path)


def pickup_spot(zone):
    from . import registry

    z = registry.ZONES[zone]
    return z["lane"], round(z["end"] + PICKUP_GAP_M, 2)


def event_cars(c, folk, roads, plan, paths):
    """Private cars leaving the venue and pick-up cars at the stands. All assumed."""
    rng = random.Random(folk["seeds"]["event_cars"])
    exits = [
        (g["start_s"] + 60 * m, n) for g in folk["gates"].values() for m, n in enumerate(g["passed"]) if n
    ]
    attended = folk["show"]["attended"]
    counts = dict(ev=round(attended * c["private_share"] / 2.5), pk=round(attended * c["pickup_share"] / 1.5))
    if not exits:
        return []
    begins = rng.choices([t for t, _ in exits], [n for _, n in exits], k=sum(counts.values()))
    far = roads["drops"]["mid"] + roads["drops"]["far"]
    rows, begins = [], iter(begins)
    for kind, count in counts.items():
        for i in range(count):
            left = next(begins) + rng.randrange(60)
            depart = left + rng.randint(300, 1200) if kind == "ev" else left - rng.randint(0, 600)
            route = None
            for _ in range(20):
                goal = plan.index[rng.choice(far)["edge"]]
                if kind == "ev":
                    route = paths.between(plan.index[rng.choice(roads["crowd"])], goal)
                else:
                    zone = rng.choice(cfg.ZONES)
                    start = plan.to_curb(plan.index[rng.choice(roads["waits"])["edge"]], zone)
                    route = start and start + plan.from_curb(zone, goal)[1:]
                if route and drivable(plan, route):
                    break
                route = None
            if route and depart < c["end_s"]:
                row = dict(id=f"{kind}_{i:05d}", depart=max(0, depart), route=plan.names(route))
                if kind == "pk":
                    draw = random.Random(f"{folk['seeds']['event_cars']}/{row['id']}").random()
                    if draw < c["pickup_stop_share"][zone]:
                        lane, pos = pickup_spot(zone)
                        row["stop"] = dict(lane=lane, startPos=round(pos - 5, 2), endPos=pos, duration=c["pickup_stop_s"])
                rows.append(row)
    return rows


def _add_rerouting(path, share):
    from xml.etree import ElementTree as ET

    tree = ET.parse(path)
    kind = next(k for k in tree.getroot().iter("vType") if k.get("id") == "background")
    ET.SubElement(kind, "param", key="device.rerouting.probability", value=str(share))
    tree.write(path, encoding="utf-8")


def _add_pickups(path, cars):
    """Pick-up cars keep their way to the stand, and some stop there."""
    fixed = '<param key="has.rerouting.device" value="false"/></vehicle>'
    left = {r["id"]: r.get("stop") for r in cars if r["id"].startswith("pk_")}
    count, lines = sum(s is not None for s in left.values()), []
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        name = line.split('"', 2)[1] if line.startswith("<vehicle ") else None
        if name in left and "</vehicle>" in line:
            stop = left.pop(name)
            place = "<stop " + " ".join(f'{k}="{v}"' for k, v in stop.items()) + ' parking="false"/>' if stop else ""
            line = line.replace("</vehicle>", place + fixed)
        lines.append(line)
    if left:
        raise ValueError(f"픽업차가 경로 파일에 없습니다. {sorted(left)[:3]}")
    path.write_text("".join(lines), encoding="utf-8")
    return count


def _additional(path, map_info):
    """One parking area per bay, one waiting area per zone, curb queues and passage lines."""
    from xml.etree import ElementTree as ET

    from . import registry

    root = ET.Element("additional")

    def parking(name, lane, start, end, slots):
        ET.SubElement(
            root, "parkingArea", id=name, lane=lane, startPos=str(start), endPos=str(end),
            roadsideCapacity=str(slots), onRoad="false",
        )  # fmt: skip

    for zone, z in registry.ZONES.items():
        for bay in registry.BAYS[zone]:
            parking(bay, z["lane"], *registry.bay_span(bay), 1)
        ET.SubElement(
            root, "laneAreaDetector", id=zone, lane=z["lane"], pos="0", length=str(z["end"]), period="60", file="queue.xml"
        )
    for lot in map_info["lots"].values():
        parking(lot["id"], f"{lot['edge']}_{lot['lane']}", lot["start"], lot["end"], lot["slots"])
    for name, loop in registry.loops().items():
        ET.SubElement(root, "inductionLoop", id=name, lane=loop["lane"], pos=str(loop["pos"]), period="300", file="loops.xml")
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def prepare(folder, c, map_folder):
    """Write every exogenous input once. Policies later read copies, never this folder."""
    import gzip
    import json
    from pathlib import Path
    import shutil

    from .. import live, live_traffic
    from ..dispatch import RoutePlan
    from ..roads import RoadGraph
    from . import mapping, registry

    map_folder, folder = Path(map_folder), Path(folder)
    roads = live.read(map_folder / "map.json")
    curbs = live.read(map_folder / "curb_edges.json")
    folk = people(c, roads)
    folder.mkdir(parents=True)
    settings = mapping.base_settings()
    settings.update(
        warmup_s=c["warmup_s"], demand_s=c["intake_until_s"] - c["warmup_s"], drain_s=c["end_s"] - c["intake_until_s"],
        end_s=c["end_s"], background_vph=dict(normal=c["background_vph"]),
        live_traffic=dict(core_radius_m=settings["radius_m"], core_scale=c["traffic_scale"], outer_scale=c["traffic_scale"]),
    )  # fmt: skip
    if live_traffic.CLOCK_START != 1800 or c["epoch_utc"][11:16] != "12:30":
        raise ValueError("교통 프로필의 0초는 21:30 KST(12:30Z)입니다.")
    graph = RoadGraph(registry.NET, settings)
    # 이 폴더에는 routes.npz가 없으므로 reroute_taxis가 택시 경로를 미래 교통으로 고치지 않는다.
    rows, summary = live_traffic.prepare_traffic(
        graph, settings, folk["seeds"]["background"], "normal", folder, registry.NET
    )
    del graph
    plan = RoutePlan.load(map_folder, curbs)
    cars = event_cars(c, folk, roads, plan, mapping.Paths(plan))
    count = live.write_routes(folder / "routes.rou.xml", rows + cars, [x["taxi_id"] for x in folk["taxis"]])
    stopping = _add_pickups(folder / "routes.rou.xml", cars)
    with (folder / "routes.rou.xml").open("rb") as a, open(folder / "routes.rou.xml.gz", "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=6) as b:
            shutil.copyfileobj(a, b)
    (folder / "routes.rou.xml").unlink()
    live.write_vehicle_types(folder / "vehicles.add.xml")
    _add_rerouting(folder / "vehicles.add.xml", c["reroute_share"])
    _additional(folder / "lab.add.xml", roads)
    live.write(folder / "config.json", c)
    (folder / "world.json").write_text(json.dumps(folk, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    names = sorted(p.name for p in folder.iterdir())
    files = {n: registry.sha256(folder / n) for n in names}
    result = dict(
        pair_id=pair_id(c, map_folder.name), map_key=map_folder.name, files=files, sha256=cfg.digest(files),
        demand_group_id=folk["demand_group_id"], seeds=folk["seeds"],
        counts=dict(
            calls=len(folk["calls"]), people=sum(x["headcount"] for x in folk["calls"]), taxis=len(folk["taxis"]),
            background=len(rows), event_cars=len(cars), pickup_stops=stopping, vehicles=count,
        ),
        traffic=dict(
            source=summary["source"], source_sha256=summary["source_sha256"], scale=c["traffic_scale"],
            basis="2025년 7·8월 주말 저녁 TOPIS 평균(measured)에 배율(assumed)을 곱한 표본. 공연 당일 실측 아님.",
            unfilled=summary["unfilled"],
        ),
    )  # fmt: skip
    live.write(folder / "inputs.json", result)
    return result
