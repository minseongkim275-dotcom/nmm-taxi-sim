from math import sqrt
from statistics import fmean
from xml.etree import ElementTree as ET

SMOOTH_KMH, JAM_KMH, BLOCK = 25, 15, 15
LIMITS = dict(valid=0.7, normal=0.2, busy=0.1)
LEAST = dict(valid=15, normal=3, busy=3, last=3)
LONG_STOP = 0.02
GEH, GEH_SHARE, HOUR, HOUR_S = 5, 0.85, "22", (1800, 5400)


def entrance(rows, metres, idle):
    rows = sorted(rows, key=lambda r: r["bucket_at"])
    seconds = [r["y_travel_seconds_5m"] for r in rows]
    known = [s for s in seconds if s is not None]
    speeds = [3.6 * metres / s for s in known if s]
    n = dict(valid=len(known), normal=sum(v >= SMOOTH_KMH for v in speeds), busy=sum(v < JAM_KMH for v in speeds))
    empty, longest, run = 0, 0, 0
    for r in rows:
        run = run + 1 if r["bucket_at"] in idle else 0
        empty, longest = empty + (run > 0), max(longest, run)
    size = dict(valid=len(rows) - empty, normal=len(known), busy=len(known))
    blocks = [[s for s in seconds[i : i + BLOCK] if s is not None] for i in range(0, len(rows), BLOCK)]
    means = [fmean(b) if b else None for b in blocks]
    recovered = len(blocks[-1]) >= LEAST["last"] and means[-1] < max(m for m in means if m is not None)
    share = {k: n[k] / size[k] if size[k] else 0.0 for k in n}
    free = rows[0]["free_flow_seconds"]
    return dict(
        minutes=len(rows), no_entrants=empty, longest_no_entrants=longest, counts=n,
        **{k: round(v, 3) for k, v in share.items()}, valid_of_all=round(n["valid"] / len(rows), 3),
        block_delay_s=[None if m is None else round(m - free, 1) for m in means], recovered=recovered,
        enough=n["valid"] >= LEAST["valid"],
        ok=recovered and all(n[k] >= LEAST[k] and share[k] >= LIMITS[k] for k in n),
    )  # fmt: skip


def volumes(path, sites):
    """Cars counted from 22:00 to 23:00 at the measured sites against the planned share of the real volume."""
    seen = {}
    for _, e in ET.iterparse(path):
        if e.tag == "interval" and HOUR_S[0] <= float(e.get("begin")) < HOUR_S[1]:
            seen[e.get("id")] = seen.get(e.get("id"), 0) + int(e.get("nVehEntered"))
    rows = []
    for s in sites:
        if s["basis"] == "TOPIS":
            want, got = s["rates"][HOUR], sum(seen.get(d, 0) for d in s["detectors"])
            rows.append(dict(site=s["label"], planned=round(want), counted=got,
                             geh=round(sqrt(2 * (got - want) ** 2 / (got + want)), 1) if got + want else 0.0))  # fmt: skip
    close = sum(r["geh"] < GEH for r in rows)
    return dict(sites=len(rows), close=close, ok=bool(rows) and close >= GEH_SHARE * len(rows),
                far=sorted((r for r in rows if r["geh"] >= GEH), key=lambda r: -r["geh"]))  # fmt: skip


def check(rows, metres, quality=()):
    groups, idle = {}, {}
    for r in rows:
        groups.setdefault(r["entrance_id"], []).append(r)
    for q in quality:
        if q["target"] == "travel_seconds" and q["horizon_min"] == 5 and q["reason"] == "NO_ENTRANTS":
            idle.setdefault(q["entrance_id"], set()).add(q["bucket_at"])
    return {name: entrance(group, metres[name], idle.get(name, set())) for name, group in sorted(groups.items())}
