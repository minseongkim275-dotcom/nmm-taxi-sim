"""배차 정책과 구역 추천. 공개된 상태(view)만 받고 할 일을 돌려준다.

P0_CHOOSE  기존 moata30.dispatch.choose를 그대로 쓴다. 단독 배차만 한다.
B_MOCK     02 설계의 순위 규칙을 옮긴 모의 B. 팀 실물이 아니다.
P2, P3은 P1에 구역 추천만 더한다. P3은 학습된 예측기가 있어야 만들 수 있다.
"""

from math import ceil
from types import SimpleNamespace

from ..dispatch import choose
from .adapters import SOURCES, rank_key
from .registry import POINTS

DRIVERS = 3  # 한 제안에서 차례로 묻는 기사 수
PARTNERS = 8
SHARE_DELAY_S = 300  # 동승 때문에 단독보다 이만큼 넘게 늦어지면 묶지 않는다. 가정값
PEOPLE_PER_CAR = 1.7  # 추천용 고정 환산. 예측 성적과 무관하게 고정한다. 가정값
PER_MINUTE = 5
REPEAT_S = 300


class NotAvailable(ValueError):
    pass


class P0:
    name = "P0_CHOOSE"

    def propose(self, view, call):
        now, taxis, berths = view.now, {}, {}
        for zone in view.open_zones(call):
            taxis[zone] = [(name, trip, None) for name, trip in view.cars(zone, call)]
            berths[zone] = view.berths(zone)
        if not taxis:
            return None
        lead = max(0, call.ready_s - now)
        request = SimpleNamespace(walks={z: lead + call.walks[z] for z in taxis}, zone=None, curb_s=None)
        best, records = choose(now, request, taxis, berths, dict(max_walk_s=float("inf")))
        if best is None:
            return None
        rows = sorted(
            (r["board_s"], r["taxi_id"]) for r in records if r["zone"] == best["zone"] and not r["rejected"]
        )
        return dict(calls=[call.id], zone=best["zone"], cars=[n for _, n in rows[:DRIVERS]], detour_s=0)


class BMock:
    name = SOURCES["B"]

    def propose(self, view, call):
        options = [o for z in view.open_zones(call) for o in [self._option(view, z, [call], 0, [call.id])] if o]
        if not options:
            return None
        alone = min(o["board_s"] for o in options)
        if call.pool_consent:
            for other in view.partners(call)[:PARTNERS]:
                if other.people + call.people > 3 or (call.id, other.id) in view.excluded:
                    continue
                for zone in set(view.open_zones(call)) & set(view.open_zones(other)):
                    plan = view.match(zone, call, other)
                    if plan is None:
                        continue
                    detour, _, order = plan
                    option = self._option(view, zone, [call, other], detour, order)
                    if option is None or option["board_s"] > alone + SHARE_DELAY_S:
                        continue
                    if view.may_share(zone, call, other, order):
                        options.append(option)
        best = min(options, key=lambda o: o["key"])
        return {k: best[k] for k in ("calls", "zone", "cars", "detour_s")}

    def _option(self, view, zone, calls, detour, order):
        people = sum(c.people for c in calls)
        cars = view.cars(zone, *calls)
        ready = max(max(view.now, c.ready_s) + c.walks[zone] for c in calls)
        if not cars:
            return None
        slot = view.slot(zone, view.now + cars[0][1]["eta_s"], ready)
        if slot is None:
            return None
        board = slot["board_s"]
        point = next(p for p, z in POINTS.items() if z == zone)
        key = rank_key(
            people,
            [c.limit_s for c in calls],
            round(detour),
            round(sum(board - c.request_s for c in calls)),
            [c.request_s for c in calls],
            [c.id for c in calls],
            point,
        )
        return dict(
            key=key, calls=list(order), zone=zone, cars=[n for n, _ in cars[:DRIVERS]],
            detour_s=round(detour), board_s=board,
        )  # fmt: skip


def cars_for(parties, people_left=0):
    """Cars for known parties of at most three seats, then for people still expected."""
    cars = []
    for people in sorted(parties, reverse=True):
        for k, used in enumerate(cars):
            if used + people <= 3:
                cars[k] += people
                break
        else:
            cars.append(people)
    return len(cars), ceil(round(people_left / PEOPLE_PER_CAR, 9))


def recommend(now, zones, cars):
    """zones: {zone: forecasts, new_since, parties, supply, room, eta}. One zone per car.

    Known unassigned parties and forecast new people are counted once each. The waiting
    forecast is never added. Returns [(taxi, zone, horizon_min)], best first.
    """
    result, taken = [], set()
    for k, horizon in enumerate((5, 10)):
        wants = []
        for zone, z in zones.items():
            new = z["forecasts"][k]["new_request_people"]
            left = 0 if new is None else max(0, new - z["new_since"])
            known, future = cars_for(z["parties"], left)
            sent = sum(x[1] == zone for x in result)
            need = min(known + future - z["supply"] - sent, z["room"] - sent)
            if need > 0:
                wants.append((-need, zone, z["left_s"][k]))
        for need, zone, left_s in sorted(wants):
            near = sorted((eta, name) for name, eta in cars.get(zone, {}).items() if eta <= left_s)
            for _, name in near:
                if need == 0 or len(result) >= PER_MINUTE:
                    break
                if name not in taken:
                    taken.add(name)
                    result.append((name, zone, horizon))
                    need += 1
    return result


def make(name, c, model=None):
    """name: P0, P1, P2 or P3. model: predictor of P3."""
    if name not in ("P0", "P1", "P2", "P3"):
        raise ValueError(f"모르는 정책 {name}")
    if name == "P3" and model is None:
        raise NotAvailable("P3는 학습된 E 예측기가 없어 실행하지 않습니다.")
    policy = P0() if name == "P0" else BMock()
    policy.label, policy.recommends = name, name in ("P2", "P3")
    return policy
