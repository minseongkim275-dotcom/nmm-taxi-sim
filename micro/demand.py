"""Shared arrivals and local curb assignment for the two-sided Olympic-ro model.

This proxy checks coarse destination direction, consent, gender and capacity.
It does not establish fare, detour, or door-to-door feasibility.
"""

import json
import math
import random
from collections import defaultdict, deque
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]


def _js_data(filename, variable):
    data = (ROOT / filename).read_text(encoding="utf-8").strip()
    return json.loads(data.removeprefix(f"window.{variable}=").removesuffix(";"))


PARAMS = {e["key"]: e["value"] for e in json.loads((ROOT / "params/registry.yaml").read_bytes())}
# Only the archived SUMO scenarios include a background traffic assumption.
if "bg_veh_per_h" not in PARAMS:
    PARAMS["bg_veh_per_h"] = _js_data("sumo/meta.js", "SUMO_META")["params"]["bg_veh_per_h"]
PROFILE = json.loads((ROOT / "pedestrian/profile.json").read_bytes())
# Corridor-only assumptions. Travel times include the expected crossing wait on S.
NORTH_SHARE = 0.80
BERTHS = 4
WALK_S = {"N": 140, "S": 300 + 60}


class Party(NamedTuple):
    release: int
    size: int
    side: str
    gender: str
    destination: str
    optin: bool


@lru_cache(maxsize=1)
def _directions():
    """Combine the existing 30 population-weighted destinations into compass sectors."""
    game = _js_data("data.js", "SIM")["game"]
    lat, lon = game["stadium"]
    weights = dict.fromkeys("NSEW", 0.0)
    for dest in game["dests"]:
        x = (dest["lon"] - lon) * math.cos(math.radians(lat))
        y = dest["lat"] - lat
        side = ("E" if x >= 0 else "W") if abs(x) > abs(y) else ("N" if y >= 0 else "S")
        km = 111.2 * math.hypot(x, y)
        weights[side] += dest["pop_k"] * math.exp(-km / PARAMS["distance_decay_km"])
    return tuple(weights), tuple(weights.values())


def _arrivals(seed, people, optin):
    rng = random.Random(seed)
    weights = PROFILE["weights"]
    step = 60 * PROFILE["resolution_min"]
    if (
        len(weights) * step != 3600
        or not math.isclose(sum(weights), 1)
        or any(not math.isfinite(w) or w < 0 for w in weights)
    ):
        raise ValueError("Expected normalized hourly release weights")
    sizes = PARAMS["party_size_p"]
    directions, mass = _directions()
    parties = []
    while people:
        size = min(people, rng.choices(range(1, len(sizes) + 1), weights=sizes)[0])
        if size > PARAMS["seats"]:
            raise ValueError("Party exceeds taxi capacity")
        release = rng.choices(range(len(weights)), weights=weights)[0] * step + rng.randrange(step)
        side = "N" if rng.random() < NORTH_SHARE else "S"
        gender = "M" if rng.random() < PARAMS["male_p"] else "F"
        if size > 1 and rng.random() >= PARAMS["same_gender_p"]:
            gender = "X"
        dest = rng.choices(directions, weights=mass)[0]
        parties.append(Party(release, size, side, gender, dest, rng.random() < optin))
        people -= size
    return sorted(parties, key=lambda p: p.release)


class _Curb:
    """Predict berth availability using only existing reservations, in request order."""

    def __init__(self):
        self.queues = {side: [[] for _ in range(BERTHS)] for side in WALK_S}
        self.free = {side: [0] * BERTHS for side in WALK_S}
        self.reservations = {}

    def assign(self, group):
        t = group["release"]
        start, _, side, berth = min(
            (max(t + WALK_S[s], free), s != group["side"], s, index)
            for s, times in self.free.items()
            for index, free in enumerate(times)
        )
        group["side"] = side
        queue = self.queues[side][berth]
        self.reservations[group["id"]] = (berth, len(queue))
        end = start + PARAMS["board_s"]
        queue.append((group, end))
        self.free[side][berth] = end

    def extend(self, group):
        # Later bookings can delay a reservation. Already-assigned sides stay fixed.
        side = group["side"]
        berth, first = self.reservations[group["id"]]
        queue = self.queues[side][berth]
        free = queue[first - 1][1] if first else 0
        for i in range(first, len(queue)):
            item = queue[i][0]
            ready = item["departures"][-1] + WALK_S[side]
            dwell = PARAMS["board_s"] + (len(item["parties"]) - 1) * PARAMS["board_extra_s"]
            free = max(ready, free) + dwell
            queue[i] = (item, free)
        self.free[side][berth] = free


def _assign(parties, policy):
    # Preserve identical B/C matches by using *requested* sides as the pool key.
    pending = defaultdict(deque)
    curb = _Curb() if policy == "C" else None
    groups = []
    for party_id, party in enumerate(parties):
        eligible = policy != "A" and party.optin and party.gender in ("M", "F")
        opens = pending[party.side, party.gender, party.destination]
        while opens and party.release - opens[0]["release"] > PARAMS["pool_window_s"]:
            opens.popleft()
        group = None
        if eligible:
            group = next((g for g in opens if g["size"] + party.size <= PARAMS["seats"]), None)
        if group is None:
            group = dict(
                id=len(groups),
                side=party.side,
                release=party.release,
                size=party.size,
                parties=[party_id],
                departures=[party.release] * party.size,
            )
            groups.append(group)
            if curb:
                curb.assign(group)
            if eligible and party.size < PARAMS["seats"]:
                opens.append(group)
        else:
            group["size"] += party.size
            group["parties"].append(party_id)
            group["departures"].extend([party.release] * party.size)
            if curb:
                curb.extend(group)
    return groups


def demand(seed, people, policy, optin):
    """Return groups by first request. Departures retain every person's release second."""
    if policy not in ("A", "B", "C"):
        raise ValueError("Policy must be A, B or C")
    if type(seed) is not int or type(people) is not int or people <= 0:
        raise ValueError("Use an integer seed and positive integer people")
    if type(optin) not in (float, int) or not 0 <= optin <= 1:
        raise ValueError("optin must be a probability between 0 and 1")
    return _assign(_arrivals(seed, people, optin), policy)
