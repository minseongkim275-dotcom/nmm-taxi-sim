"""아직 없는 A·B·C·E 실물 자리에 끼우는 모의 어댑터. 이름에 MOCK을 남긴다.

실물이 준비되면 같은 인자를 받는 함수로 바꾸면 된다. 여기의 규칙은 02 설계를 옮긴 실험용이며
팀 서버의 운영 규칙이 아니다. 견적은 예측을 읽지 않고, 예측도 견적을 읽지 않는다.
"""

from itertools import combinations, permutations

from .contract import between, shift

SOURCES = dict(
    A="A_MATCH_MOCK", B="B_MOCK", C="C_ROUTE_SIM", QUOTE="E_QUOTE_MOCK", FORECAST="BASELINE-01"
)


def rank_key(seats, limits, detour, pickup_wait, requested, calls, point):
    """02 §3.2. Smaller is better."""
    return -seats, min(limits), detour, pickup_wait, sorted(requested), sorted(calls), point


def select(request, result, state, known_bays=None):
    """(selection, notes) of the 02 rules. Pure: reads no clock, file, forecast or fare."""
    job, notes = state["job_id"], []

    def answer(action, chosen=()):
        rows = [dict(candidate_id=c["candidate_id"], vehicle_id=v, bay_id=b) for c, v, b in chosen]
        return dict(job_id=job, action=action, selected=rows), notes

    now = state["now"]
    if (
        request is None
        or request["job_id"] != job
        or result["job_id"] != job
        or result.get("error")
        or now >= request["deadline"]
        or result["route_cost_version"] != state["route_cost_version"]
    ):
        return answer("DROP_RESULT")
    asked = {c["call_id"]: c for c in request["calls"]}
    latest = {c["call_id"]: c for c in state["latest_calls"]}

    def live(call_id, version=None, route=None):
        c, a = latest.get(call_id), asked.get(call_id)
        return (
            c is not None
            and a is not None
            and c["status"] == "REQUESTED"
            and now < c["wait_limit_at"]
            and c["version"] == (version or a["version"])
            and c["party_route_version"] == (route or a["party_route_version"])
        )

    bays = []
    for bay in state["bays"]:
        if known_bays is not None and bay["bay_id"] not in known_bays:
            notes.append(dict(bay_id=bay["bay_id"], reason="UNMAPPED_BAY"))
        elif bay["available"]:
            bays.append(bay)
    stop_s = state["required_stop_seconds"]
    options, usable = [], 0
    for c in result["candidates"]:
        plan = c["route_plan"]
        pickup, ids = plan["pickup_at"], [x["call_id"] for x in c["calls"]]
        if not all(live(x["call_id"], x["version"], x["party_route_version"]) for x in c["calls"]):
            notes.append(dict(candidate_id=c["candidate_id"], reason="CALL_CHANGED"))
            continue
        if any(pickup >= latest[i]["wait_limit_at"] for i in ids) or pickup < now:
            notes.append(dict(candidate_id=c["candidate_id"], reason="PICKUP_TOO_LATE"))
            continue
        usable += 1
        cars = [
            (v["eta"], v["vehicle_id"])
            for v in state["vehicles"]
            if v["eligible"]
            and v["pickup_point_id"] == c["pickup_point_id"]
            and v["free_seats"] >= c["seat_count"]
            and v["eta"] <= pickup
        ]
        until = shift(pickup, stop_s)
        places = [
            b["bay_id"]
            for b in bays
            if b["pickup_point_id"] == c["pickup_point_id"]
            and b["free_from"] <= pickup
            and b["free_until"] >= until
        ]
        if not cars or not places:
            notes.append(dict(candidate_id=c["candidate_id"], reason="NO_VEHICLE" if not cars else "NO_BAY"))
            continue
        requested = [asked[i]["requested_at"] for i in ids]
        key = rank_key(
            c["seat_count"],
            [latest[i]["wait_limit_at"] for i in ids],
            max(p["detour_seconds"] for p in plan["passenger_times"]),
            sum(between(r, pickup) for r in requested),
            requested,
            ids,
            c["pickup_point_id"],
        )
        options.append((key, c, sorted(cars), sorted(places), set(ids)))
    options.sort(key=lambda o: o[0])
    best = None
    for size in range(1, len(options) + 1):
        for group in combinations(options, size):
            if sum(len(g[4]) for g in group) != len(set().union(*(g[4] for g in group))):
                continue
            plan = _resources(group)
            if plan is None:
                continue
            rank = -sum(g[1]["seat_count"] for g in group), [g[0] for g in group], plan
            if best is None or rank < best[0]:
                best = rank, [(g[1], v, b) for g, (_, v, b) in zip(group, plan)]
    if best:
        return answer("PREPARE_PROPOSAL", best[1])
    if usable:
        return answer("RESELECT_RESOURCE")
    if any(
        u["reason"] == "DEADLINE_EXCEEDED" and all(live(i) for i in u["call_ids"])
        for u in result["unevaluated"]
    ):
        return answer("RETRY_MATCH")
    return answer("WAIT_NEXT_BATCH")


def _resources(group, used=frozenset()):
    """Lexicographically smallest (eta, vehicle, bay) list with distinct cars and bays."""
    if not group:
        return []
    _, _, cars, places, _ = group[0]
    for eta, car in cars:
        for bay in places:
            if car in used or bay in used:
                continue
            rest = _resources(group[1:], used | {car, bay})
            if rest is not None:
                return [(eta, car, bay), *rest]
    return None


# 요금 견적 -----------------------------------------------------------------


def quote_problem(quote, now):
    """None when an external shared ride may be proposed. Forecasts play no part."""
    if quote is None:
        return "QUOTE_MISSING"
    if now >= quote["valid_until"]:
        return "QUOTE_EXPIRED"
    if any(p["pooled_estimate_krw"] >= p["solo_estimate_krw"] for p in quote["parties"]):
        return "NOT_CHEAPER"
    return None


class QuoteMock:
    """Assumed fare: 4,800원 + 1원/m. mode: ok, missing or expired."""

    name = SOURCES["QUOTE"]

    def __init__(self, clock, mode="ok", valid_s=120):
        self.clock, self.mode, self.valid_s = clock, mode, valid_s

    def quote(self, t, candidate_id, parties, pooled_m):
        """parties: [(call_id, people, solo metres)]. pooled_m: length of the shared route."""
        if self.mode == "missing":
            return None
        solo = {c: 4800 + round(m) for c, _, m in parties}
        whole = 4800 + round(pooled_m)
        people = sum(n for _, n, _ in parties)
        until = t if self.mode == "expired" else t + self.valid_s
        return dict(
            quote_id=f"Q-{candidate_id}",
            source=self.name,
            valid_until=self.clock.at(until),
            parties=[
                dict(call_id=c, solo_estimate_krw=solo[c], pooled_estimate_krw=round(whole * n / people))
                for c, n, _ in parties
            ],
        )


# 동승 후보 -----------------------------------------------------------------


class MatchMock:
    """Pairs of parties that fit one medium taxi, from free-flow route costs."""

    name = SOURCES["A"]

    def __init__(self, cost, max_people=3, detour_s=300):
        self.cost, self.max_people, self.detour_s = cost, max_people, detour_s

    def order(self, zone, first, second):
        """(max detour, total seconds, stop order) or None. first/second: call objects."""
        best = None
        for a, b in permutations((first, second)):
            solo_a, solo_b = self.cost(zone, a), self.cost(zone, b)
            leg = self.cost(a, b)
            if None in (solo_a, solo_b, leg):
                continue
            detour = solo_a + leg - solo_b
            if detour <= self.detour_s:
                row = max(0, detour), solo_a + leg, (a.id, b.id)
                best = min(best, row) if best else row
        return best
