"""사실 원장. 사건을 한 번만 쓰고, 상태는 사건을 다시 읽어 만든다.

모순된 사건은 쓰지 않고 LedgerError로 거부한다. 인원은 호출의 일행 단위로 옮기며
희망 구역, 현재 소속 구역, 실제 탑승을 따로 둔다.
"""

from collections import Counter, defaultdict
import json

# 같은 초 안의 처리 순서. 취소·통제·만료가 늦은 수락보다 먼저다.
PHASES = ("motion", "reveal", "control", "expiry", "response", "action")
ENDINGS = ("boarded", "canceled", "expired", "no_show", "ineligible", "lost")
PEOPLE = ("requested", "held", "hold_released", "assigned", "assignment_released", *ENDINGS)
BAY = (
    "bay_reserved", "bay_rescheduled", "bay_released", "bay_occupied", "bay_left",
    "bay_disabled", "bay_enabled", "zone_closed", "zone_opened",
)  # fmt: skip


class LedgerError(ValueError):
    pass


def _check(ok, text):
    if not ok:
        raise LedgerError(text)


class Accounts:
    """State derived from events only. One instance per reader."""

    def __init__(self, bays):
        self.zones = tuple(bays)
        self.bays = {name: zone for zone, names in bays.items() for name in names}
        self.calls = {}  # call -> dict(people, preferred, zone, state, trip)
        self.reserved = {name: {} for name in self.bays}  # bay -> {trip: (from, until)}
        self.occupied = {name: None for name in self.bays}
        self.disabled = set()
        self.closed = set()
        self.vehicles = {}
        self.endings = Counter()
        self.flow = defaultdict(Counter)

    def apply(self, event, counted=True):
        """Validate completely, then change. counted=False keeps it out of minute flows."""
        kind = event["event_type"]
        if kind in PEOPLE:
            self._people(kind, event, counted)
        elif kind in BAY:
            self._bay(kind, event)
        elif kind == "vehicle":
            self.vehicles[event["entity_id"]] = event["state"], event["zone_id"]

    def _people(self, kind, e, counted):
        name = e["entity_id"]
        if kind == "requested":
            zone = e["preferred_zone_id"]
            _check(name not in self.calls, f"{name} 접수 중복")
            _check(zone in self.zones, f"모르는 희망 구역 {zone}")
            _check(type(e["headcount"]) is int and e["headcount"] > 0, f"{name} 인원 오류")
            self.calls[name] = dict(
                people=e["headcount"], preferred=zone, zone=zone, state="UNASSIGNED", trip=None
            )
            self._count(zone, "new", e["headcount"], counted)
            return
        call = self.calls.get(name)
        _check(call is not None, f"{name} 접수 전 사건 {kind}")
        state = call["state"]
        allowed = dict(
            held=("UNASSIGNED",),
            hold_released=("HELD",),
            assigned=("UNASSIGNED", "HELD"),
            assignment_released=("ASSIGNED",),
            boarded=("ASSIGNED",),
            canceled=("UNASSIGNED", "ASSIGNED"),
            expired=("UNASSIGNED",),
            no_show=("ASSIGNED",),
            ineligible=("UNASSIGNED",),
            lost=("UNASSIGNED", "ASSIGNED"),
        )[kind]
        _check(state in allowed, f"{name} {state} 상태에서 {kind} 불가")
        people, zone = call["people"], call["zone"]
        if kind == "held":
            call["state"] = "HELD"
        elif kind == "hold_released":
            call["state"] = "UNASSIGNED"
        elif kind == "assigned":
            _check(e["zone_id"] in self.zones, f"모르는 배정 구역 {e['zone_id']}")
            call.update(state="ASSIGNED", trip=e["trip_id"])
            self._move(call, e["zone_id"], counted)
        elif kind == "assignment_released":
            call.update(state="UNASSIGNED", trip=None)
            self._move(call, call["preferred"], counted)
        else:
            if kind == "boarded":
                _check(e["trip_id"] == call["trip"], f"{name} 다른 운행에 탑승")
            call["state"] = kind.upper()
            self.endings[kind] += people
            self._count(zone, kind, people, counted)

    def _move(self, call, zone, counted):
        if zone != call["zone"]:
            self._count(call["zone"], "out", call["people"], counted)
            self._count(zone, "in", call["people"], counted)
            call["zone"] = zone

    def _count(self, zone, name, people, counted):
        if counted:
            self.flow[zone][name] += people

    def _bay(self, kind, e):
        name = e["entity_id"]
        if kind in ("zone_closed", "zone_opened"):
            _check(name in self.zones, f"모르는 구역 {name}")
            _check((name in self.closed) == (kind == "zone_opened"), f"{name} 통제 중복")
            (self.closed.add if kind == "zone_closed" else self.closed.discard)(name)
            return
        _check(name in self.bays, f"UNMAPPED_BAY {name}")
        plans = self.reserved[name]
        if kind == "bay_disabled":
            self.disabled.add(name)
        elif kind == "bay_enabled":
            self.disabled.discard(name)
        elif kind == "bay_reserved":
            _check(e["trip_id"] not in plans, f"{name} 예약 중복")
            _check(e["from_s"] < e["until_s"], f"{name} 빈 예약 구간")
            plans[e["trip_id"]] = e["from_s"], e["until_s"]
        elif kind == "bay_rescheduled":
            _check(e["trip_id"] in plans and e["from_s"] < e["until_s"], f"{name} 예약 없음")
            plans[e["trip_id"]] = e["from_s"], e["until_s"]
        elif kind == "bay_released":
            _check(e["trip_id"] in plans, f"{name} 확보 반환 중복")
            del plans[e["trip_id"]]
        elif kind == "bay_occupied":
            _check(self.occupied[name] is None, f"{name} 물리 점유 중복")
            self.occupied[name] = e["trip_id"]
            plans.pop(e["trip_id"], None)
        else:
            _check(self.occupied[name] == e["trip_id"], f"{name} 점유하지 않은 차의 출차")
            self.occupied[name] = None

    # 읽기 -------------------------------------------------------------

    def bays_now(self, zone, t):
        mine = [b for b, z in self.bays.items() if z == zone]
        used = {b for b in mine if self.occupied[b] is not None}
        blocked = {
            b for b in mine if any(a <= t < z for a, z in self.reserved[b].values())
        } | (self.disabled & set(mine))
        free = 0 if zone in self.closed else len(mine) - len(used | blocked)
        return len(used), free

    def people(self, zone):
        state = Counter()
        for call in self.calls.values():
            if call["zone"] == zone:
                state[call["state"]] += call["people"]
        return state

    def snapshot(self, zone, t):
        """The minute row without identifiers. Flows since the previous take_flows()."""
        state, flow = self.people(zone), self.flow[zone]
        used, free = self.bays_now(zone, t)
        cars = Counter(s for s, z in self.vehicles.values() if z == zone)
        unassigned = state["UNASSIGNED"] + state["HELD"]
        return dict(
            new_people=flow["new"],
            canceled_people=flow["canceled"],
            expired_people=flow["expired"],
            boarded_people=flow["boarded"],
            unassigned_people=unassigned,
            provisional_people=state["HELD"],
            assigned_not_boarded_people=state["ASSIGNED"],
            waiting_people=unassigned + state["ASSIGNED"],
            available_vehicles=cars["AVAILABLE"],
            inbound_vehicles=cars["INBOUND"],
            occupied_bays=used,
            free_bays=free,
            is_closed=int(zone in self.closed),
        )

    def take_flows(self):
        flow, self.flow = self.flow, defaultdict(Counter)
        return flow


class Ledger:
    """Append-only events of one run, checked before they are written."""

    def __init__(self, run_id, episode_id, show_id, clock, bays, write=None):
        self.ids = dict(run_id=run_id, episode_id=episode_id, show_id=show_id)
        self.clock = clock
        self.accounts = Accounts(bays)
        self.events = []
        self.write = write
        self.now = 0
        self.versions = Counter()

    def add(self, t, kind, entity, *, phase="action", available_s=None, reason=None, **data):
        _check(t >= self.now and t == int(t), f"사건 시각 역행 또는 소수 {t}")
        _check(phase in PHASES, f"모르는 단계 {phase}")
        available = t if available_s is None else available_s
        _check(available >= t, "발생보다 빠른 인지")
        event = dict(
            self.ids,
            sim_s=t,
            phase=phase,
            sequence=len(self.events),
            event_id=f"{self.ids['run_id']}:{len(self.events)}",
            event_type=kind,
            entity_id=entity,
            entity_version=self.versions[entity] + 1,
            occurred_at=self.clock.at(t),
            available_s=available,
            available_at=self.clock.at(available),
            source="SIMULATION",
            reason=reason,
            **data,
        )
        self.accounts.apply(event)
        self.now = t
        self.versions[entity] += 1
        self.events.append(event)
        if self.write:
            self.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")
        return event


def read(path):
    with open(path, encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]
