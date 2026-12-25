"""실험용 1초 제어기. 일행·제안·확보·확정·공동 운행·구역 추천을 원장에 남긴다.

기존 Controller는 호출 하나와 차 하나를 묶고 최초 배정에서 승차대를 고정하므로 고치지 않고
따로 둔다. 도로 비용(RoutePlan), 관측 지연(Traffic), 우회(Detours)는 기존 것을 읽기만 한다.
세션은 insert, go, resume, withdraw, parked_at, lane_speed를 제공하면 된다.
"""

from collections import defaultdict
from types import SimpleNamespace

from ..dispatch import Traffic, can_turn
from ..live_control import CommandError
from ..trip_safety import Detours
from . import behavior, config, minutes
from .adapters import MatchMock, QuoteMock, quote_problem
from .exchange import ForecastCache
from .policies import recommend

DISPATCH_S = 5
HOLD_S = 90
REP_S = (5, 40)  # 대표 응답. 한도 45초
DRIVER_S = (3, 14)  # 기사 응답. 한도 15초
RECOMMEND_S = (5, 20)
EXIT_S = 10  # 칸을 비우는 데 잡아 두는 여유
MARGIN_S = 30  # 승객 준비 시각보다 이만큼 먼저 칸에 도착
QUEUE_S = 5
DROPOFF_S = 10
ENTRY_LIMIT_S = 60
RETRY_S = 15
CANDIDATES = 8
RECOMMEND_BEFORE_S = 300
DETOUR_EVERY_S, MAX_DETOURS = 30, 5
AVAILABLE = ("IDLE", "STAGED", "TO_STAGE", "RETURNING")  # FREE는 옛 목적지가 남아 있어 돌린 뒤에 쓴다
OFFERING = ("REPS", "DRIVER")
AT_BAY = ("BAY", "SERVICE", "EXIT")


class Call:
    """One party. Fields in _hidden belong to the environment, never to a policy."""

    PUBLIC = ("id", "people", "preferred", "eligible", "walks", "ready_s", "request_s", "limit_s",
              "pool_consent", "destination")  # fmt: skip

    def __init__(self, row, no_show):
        self.id = row["call_id"]
        self.people = row["headcount"]
        self.preferred = row["preferred_zone_id"]
        self.eligible = tuple(row["eligible_zones"])
        self.walks = dict(row["walks"])
        self.ready_s = row["declared_ready_s"]
        self.request_s = row["request_s"]
        self.limit_s = row["wait_limit_s"]
        self.pool_consent = row["pool_consent"]
        self.destination = row["destination"]
        self._hidden = dict(
            exit_s=row["exit_s"], no_show=no_show, outside_s=row["outside_s"], report_s=row["report_delay_s"]
        )
        self.state = "HIDDEN"
        self.trip = None
        self.zone = None  # 걸어가는 승차대
        self.walk_from = None  # (시작 초, 걸린다고 본 초)
        self.expect_s = self.arrive_s = None
        self.present = False
        self.retry_s = 0
        self.proposals = 0
        self.refused = set()

    def public(self):
        return SimpleNamespace(**{k: getattr(self, k) for k in self.PUBLIC})

    @property
    def waiting(self):
        return self.state in ("UNASSIGNED", "HELD", "ASSIGNED")


class Taxi:
    def __init__(self, row, origin):
        self.id = row["taxi_id"]
        self.origin = origin
        self.home_radius = row["radius_m"]
        self.seats = row["seats"]
        self.shift = row["shift_from_s"], row["shift_until_s"]
        self.jobs = row["other_jobs"]
        self.stage = row["stage_zone"]
        self.state = "IDLE"
        self.trip = None
        self.entered = False
        self.commanded = None  # 이동 명령을 낸 초
        self.moved = False
        self.path = []
        self.label = None
        self.offers = 0
        self.recommended = 0
        self.recommended_s = -10**9
        self.odometer = None
        self.blocking = None  # 예약 없이 서 있는 칸
        self.metres = defaultdict(float)

    def duty(self, t):
        return self.shift[0] <= t < self.shift[1] and not any(a <= t < z for a, z in self.jobs)


class Trip:
    def __init__(self, name, calls, zone, bay, cars, detour):
        self.id, self.calls, self.zone, self.bay = name, calls, zone, bay
        self.cars, self.detour = cars, detour
        self.phase = "DRIVER"
        self.taxi = None
        self.asked = 0
        self.respond_s = None
        self.answers = {}
        self.expires_s = None
        self.boarded = []
        self.dropped = []
        self.plan = self.logged = None  # (from, until)
        self.board_s = None
        self.arrive_s = None
        self.go = False
        self.deadline = None
        self.bay_s = None
        self.service_end = None
        self.drop_at = None
        self.path, self.at = [], 0
        self.detours, self.check_s = 0, 0
        self.steer = False
        self.must_leave = False  # 빈 차로 칸을 떠나야 하는데 아직 길을 못 받음


class LabController:
    def __init__(
        self, c, plan, people, roads, session, book, *, pair_id, paths, policy, clock,
        predictor=None, observe_roads=None,
    ):  # fmt: skip
        self.c, self.plan, self.session, self.book = c, plan, session, book
        self.paths, self.policy, self.clock = paths, policy, clock
        self.predictor, self.observe_roads = predictor, observe_roads
        self.fate = behavior.Fate(pair_id)
        self.traffic = Traffic(plan, roads["exits"])
        self.detours = Detours(plan, self.traffic)
        self.bays = {}
        for name, zone in book.accounts.bays.items():
            self.bays.setdefault(zone, []).append(name)
        self.lots = roads["lots"]
        self.calls = {
            r["call_id"]: Call(r, self.fate.yes(c["no_show"], r["call_id"], "no_show", 0))
            for r in people["calls"]
        }
        self.queue = sorted(self.calls.values(), key=lambda r: (r.request_s, r.id))
        self.revealed = 0
        self.taxis = {r["taxi_id"]: Taxi(r, plan.index[r["edge"]]) for r in people["taxis"]}
        self.trips = {}
        self.serial = 0
        self.closed, self.disabled = set(), set()
        self.controls = self._controls()
        self.excluded = set()
        self.match = MatchMock(self._cost)
        self.quotes = QuoteMock(clock, c["quote_mode"])
        self.costs = {}
        self.motion = {}
        self.colliding = set()
        self.notices = config.notices(c)
        self.feeder = minutes.Feeder(book.accounts.bays, known=True)
        self.history = []
        self.published = []  # [(t, b_to_e rows)]
        self.cache = ForecastCache(book.ids["run_id"])
        self.arriving = []
        self.fresh = False
        self.recommendations = {}
        self.mismatches = []
        self.predictions = []

    @property
    def offers(self):
        return {k: x for k, x in self.trips.items() if x.phase in OFFERING}

    def _controls(self):
        rows = []
        for r in self.c["closures"]:
            rows += [(r["from_s"], "zone_closed", r["zone_id"], None), (r["until_s"], "zone_opened", r["zone_id"], None)]
        for r in self.c["disabled_bays"]:
            rows += [(r["from_s"], "bay_disabled", r["bay_id"], None), (r["until_s"], "bay_enabled", r["bay_id"], None)]
        for r in self.c["slow_lanes"]:
            rows += [(r["from_s"], "lane_slowed", r["lane"], r["speed"]), (r["until_s"], "lane_restored", r["lane"], None)]
        return sorted(rows, key=lambda r: (r[0], r[1], r[2]))

    # 한 스텝 ---------------------------------------------------------------

    def step(self, obs):
        t = obs.time
        self.motion = obs.taxis
        if t == 1:
            self._place_first(t)
        self._motion(t, obs)
        self._reveal(t)
        self._apply_controls(t)
        self._leave(t)
        self._expire(t)
        self._responses(t)
        self._walk(t)
        for taxi in self.taxis.values():
            if taxi.trip and self.trips[taxi.trip].phase in ("BAY", "SERVICE"):
                self._serve(t, taxi, self.trips[taxi.trip])
        if t % DISPATCH_S == 0:
            self._replan(t)
            self._dispatch(t)
            self._recommend(t)
            for taxi in self.taxis.values():
                if taxi.trip and self.trips[taxi.trip].phase == "RIDE":
                    self._avoid_blocked_merge(t, taxi, self.trips[taxi.trip])
        for taxi in self.taxis.values():
            trip = self.trips.get(taxi.trip)
            if trip and (trip.phase == "HELD" and trip.go or trip.phase == "APPROACH" and trip.steer):
                self._approach(t, taxi, trip)
            elif trip and trip.phase == "EXIT" and trip.must_leave:
                trip.must_leave = not self._drive_home(t, taxi)
            elif taxi.state == "FREE" and not taxi.trip:
                self._go_home(t, taxi)
        self._labels(t)
        if t % 60 == 0:
            self._minute(t)

    # 물리 관측 --------------------------------------------------------------

    def _place_first(self, t):
        for taxi in self.taxis.values():
            if taxi.stage and taxi.stage in self.lots:
                lot = self.lots[taxi.stage]
                try:
                    self.session.insert(taxi.id, [lot["edge"]], [("park", lot["id"])])
                except CommandError as error:
                    self._refused(t, taxi, "insert", error)
                    continue
                taxi.state, taxi.path = "TO_STAGE", [self.plan.index[lot["edge"]]]

    def _refused(self, t, taxi, action, error):
        self.book.add(t, "command_rejected", taxi.id, reason=str(error)[:200], action=action)

    def _motion(self, t, obs):
        for name in obs.departed:
            if name in self.taxis:
                self.taxis[name].entered = True
        for name, m in obs.taxis.items():
            self._measure(self.taxis[name], m)
        pairs = {tuple(sorted(p)) for p in obs.collisions}
        for pair in sorted(pairs - self.colliding):
            self.book.add(t, "collision", pair[0], phase="motion", vehicles=list(pair), taxi=any(v in self.taxis for v in pair))
        for pair in sorted(self.colliding - pairs):
            self.book.add(t, "collision_ended", pair[0], phase="motion", vehicles=list(pair), taxi=any(v in self.taxis for v in pair))
        self.colliding = pairs
        for kind, names in (("teleport", obs.teleported), ("emergency_stop", obs.emergency)):
            for name in names:
                self.book.add(t, kind, name, phase="motion", taxi=name in self.taxis)
        for name in obs.arrived:
            if name in self.taxis:
                self._lose(t, self.taxis[name])
        queues = {}
        for zone, (ids, halted, _) in obs.zones.items():
            own = 0
            for name in ids:
                taxi = self.taxis.get(name)
                trip = self.trips.get(taxi.trip) if taxi else None
                m = obs.taxis.get(name)
                own += bool(trip and m and trip.zone == zone and trip.phase == "APPROACH" and m.speed < 0.1)
            queues[zone] = max(0, halted - own)
        self.traffic.observe(obs.edges, queues)
        for taxi in self.taxis.values():
            m = self.motion.get(taxi.id)
            if m is None:
                continue
            if taxi.commanded is not None and m.speed > 0.1:
                taxi.moved = True
            self._watch_bay(t, taxi, m)
            if taxi.trip:
                self._advance(t, taxi, self.trips[taxi.trip], m)
            elif m.stopped and taxi.state in ("RETURNING", "TO_STAGE") and m.edge == self.plan.keys[taxi.path[-1]]:
                staged = taxi.state == "TO_STAGE"
                taxi.state = "STAGED" if staged else "IDLE"
                self.book.add(t, "staged" if staged else "idle", taxi.id, phase="motion", zone_id=taxi.stage)

    def _watch_bay(self, t, taxi, m):
        """A car standing in a bay it does not hold is a fault to see, not to hide."""
        if taxi.blocking is None:
            if taxi.state == "FREE" and m.stopped:
                place = self.session.parked_at(taxi.id)
                if place in self.book.accounts.bays:
                    taxi.blocking = place
                    self.book.add(t, "bay_blocked", place, phase="motion", taxi_id=taxi.id)
        elif not m.stopped:
            self.book.add(t, "bay_cleared", taxi.blocking, phase="motion", taxi_id=taxi.id)
            taxi.blocking = None

    def _measure(self, taxi, m):
        if m.distance is None or m.distance < 0:
            return
        if taxi.odometer is not None and m.distance > taxi.odometer:
            phase = self.trips[taxi.trip].phase if taxi.trip else None
            leg = {"APPROACH": "approach", "BAY": "approach", "RIDE": "occupied", "DROP": "occupied",
                   "EXIT": "occupied"}.get(phase)  # fmt: skip
            leg = leg or ("staging" if taxi.state == "TO_STAGE" else "returning")
            taxi.metres[leg] += m.distance - taxi.odometer
        taxi.odometer = m.distance

    def _lose(self, t, taxi):
        self.book.add(t, "vehicle_lost", taxi.id, phase="motion", trip_id=taxi.trip)
        trip = self.trips.get(taxi.trip)
        taxi.state, taxi.entered = "LOST", False
        if not trip:
            return
        for call in list(trip.calls):
            if call.id in trip.boarded and call.id not in trip.dropped:
                call.state = "LOST_ON_BOARD"
                self.book.add(t, "ride_lost", call.id, phase="motion", trip_id=trip.id)
        if trip.phase in AT_BAY:
            self.book.add(t, "bay_left", trip.bay, phase="motion", trip_id=trip.id)
        self._release_trip(t, trip, "VEHICLE_LOST")

    def _advance(self, t, taxi, trip, m):
        curb = self.plan.curbs[trip.zone]["edge"]
        if trip.phase == "APPROACH" and m.stopped:
            place = self.session.parked_at(taxi.id)
            if m.edge == curb and place == trip.bay:
                trip.phase, trip.bay_s = "BAY", t
                self.book.add(t, "bay_occupied", trip.bay, phase="motion", trip_id=trip.id, taxi_id=taxi.id)
            elif m.edge != curb or place is not None:
                self._release_trip(t, trip, "MISSED_BAY")
        elif trip.phase == "EXIT" and not m.stopped and (m.speed > 0.1 or m.edge != curb):
            self.traffic.left_berth(trip.zone, t - trip.service_end)
            self.book.add(t, "bay_left", trip.bay, phase="motion", trip_id=trip.id, taxi_id=taxi.id)
            if trip.boarded:
                trip.phase = "RIDE"
                self.book.add(t, "departed", taxi.id, phase="motion", trip_id=trip.id, zone_id=trip.zone)
            else:
                self._finish(taxi, trip, "RETURNING")
        elif trip.phase == "RIDE" and m.stopped:
            call = self._next_drop(trip)
            if m.edge == call.destination["edge"]:
                trip.phase = "DROP"
                trip.drop_at = t + DROPOFF_S + call._hidden["outside_s"]
        elif trip.phase == "DROP" and t >= trip.drop_at:
            call = self._next_drop(trip)
            trip.dropped.append(call.id)
            call.state = "DROPPED"
            self.book.add(t, "dropped", call.id, phase="motion", trip_id=trip.id, taxi_id=taxi.id, people=call.people)
            if self._next_drop(trip) is None:
                self._finish(taxi, trip, "FREE")
            else:
                self.session.resume(taxi.id)
                trip.phase = "RIDE"

    def _next_drop(self, trip):
        return next((c for c in trip.calls if c.id in trip.boarded and c.id not in trip.dropped), None)

    def _finish(self, taxi, trip, state):
        del self.trips[trip.id]
        taxi.trip, taxi.state, taxi.commanded, taxi.moved = None, state, None, False

    # 공개, 통제, 이탈 -----------------------------------------------------------

    def _reveal(self, t):
        while self.revealed < len(self.queue) and self.queue[self.revealed].request_s <= t:
            call = self.queue[self.revealed]
            self.revealed += 1
            call.state = "UNASSIGNED"
            self.book.add(
                t, "requested", call.id, phase="reveal", available_s=t + call._hidden["report_s"],
                headcount=call.people, preferred_zone_id=call.preferred, wait_limit_s=call.limit_s,
                eligible_zones=list(call.eligible),
            )  # fmt: skip
        while self.arriving and self.arriving[0][0] <= t:
            _, rows = self.arriving.pop(0)
            offer = self.cache.offer(rows, self.clock.at(t))
            self.fresh |= offer.accepted
            self.book.add(
                t, "forecast_received", rows[0]["as_of"], phase="reveal", reason=offer.reason, zones=list(offer.zones)
            )

    def _apply_controls(self, t):
        while self.controls and self.controls[0][0] <= t:
            _, kind, name, value = self.controls.pop(0)
            if kind.startswith("lane"):
                self.session.lane_speed(name, value)
                self.book.add(t, kind, name, phase="control", speed=value)
                continue
            zone = name.partition("-")[0]
            if zone not in self.bays:
                continue
            self.book.add(t, kind, name, phase="control")
            if kind == "zone_closed":
                self.closed.add(name)
                self._withdraw_trips(t, lambda x: x.zone == name, "ZONE_CLOSED")
            elif kind == "zone_opened":
                self.closed.discard(name)
            elif kind == "bay_enabled":
                self.disabled.discard(name)
            else:
                self.disabled.add(name)
                self._withdraw_trips(t, lambda x: x.bay == name, "BAY_DISABLED")

    def _withdraw_trips(self, t, chosen, reason):
        for trip in [x for x in self.trips.values() if chosen(x)]:
            if trip.phase in OFFERING:
                self._release_hold(t, trip, reason, phase="control")
            elif trip.phase in ("HELD", "APPROACH"):
                self._release_trip(t, trip, reason, phase="control")

    def _leave(self, t):
        for call in self.queue[: self.revealed]:
            waited = t - call.request_s
            if not call.waiting or waited <= 0 or waited % 60:
                continue
            p = behavior.cancel_probability(self.c, waited, call.state == "ASSIGNED")
            if self.fate.yes(p, call.id, "cancel", waited // 60):
                self.cancel(t, call)

    def cancel(self, t, call):
        trip = self.trips.get(call.trip)
        if call.state == "HELD":
            self._release_hold(t, trip, "CALL_CANCELED", phase="control")
            trip = None
        self.book.add(t, "canceled", call.id, phase="control")
        self._gone(t, call, "CANCELED", trip)

    def _gone(self, t, call, state, trip):
        call.state, call.trip, call.present = state, None, False
        if trip:
            trip.calls.remove(call)
            if not trip.calls:
                self._release_trip(t, trip, "NO_PARTY_LEFT")

    def _expire(self, t):
        for trip in list(self.offers.values()):
            if t >= trip.expires_s:
                self._release_hold(t, trip, "HOLD_EXPIRED", phase="expiry")
        for call in self.queue[: self.revealed]:
            if call.state in ("UNASSIGNED", "HELD") and t >= call.limit_s:
                if call.state == "HELD":
                    self._release_hold(t, self.trips[call.trip], "CALL_DEADLINE", phase="expiry")
                self.book.add(t, "expired", call.id, phase="expiry")
                call.state = "EXPIRED"

    # 제안과 응답 ---------------------------------------------------------------

    def _open(self, t, proposal):
        """Hold parties and one bay, then ask. A proposal reserves nobody's taxi yet."""
        calls = [self.calls[i] for i in proposal["calls"]]
        zone = proposal["zone"]
        ready = max(max(t, x.ready_s) + x.walks[zone] for x in calls)
        eta = self._eta(self.taxis[proposal["cars"][0]], zone, {})
        slot = eta and self._slot(t, zone, t + eta["eta_s"], ready)
        if not slot:
            return
        self.serial += 1
        trip = Trip(f"T{self.serial:04d}", calls, zone, slot["bay"], proposal["cars"], proposal["detour_s"])
        trip.plan = trip.logged = slot["from_s"], slot["until_s"]
        trip.board_s, trip.arrive_s = slot["board_s"], t + eta["eta_s"]
        trip.expires_s = min([t + HOLD_S, *(x.limit_s for x in calls)])
        self.trips[trip.id] = trip
        for call in calls:
            call.state, call.trip = "HELD", trip.id
            self.book.add(
                t, "held", call.id, trip_id=trip.id, zone_id=zone, policy=self.policy.name,
                expires_s=trip.expires_s, planned_board_s=round(slot["board_s"]), detour_s=trip.detour,
            )  # fmt: skip
        self.book.add(
            t, "bay_reserved", trip.bay, trip_id=trip.id, from_s=trip.plan[0], until_s=trip.plan[1]
        )
        if len(calls) > 1:
            trip.phase = "REPS"
            for call in calls:
                call.proposals += 1
                wait = self.fate.seconds(*REP_S, call.id, "rep", call.proposals)
                yes = self.fate.yes(self.c["rep_accept"], call.id, "rep", call.proposals)
                trip.answers[call.id] = [t + wait, yes, False]
        else:
            self._ask(t, trip)

    def _ask(self, t, trip):
        trip.phase = "DRIVER"
        while trip.asked < len(trip.cars):
            taxi = self.taxis[trip.cars[trip.asked]]
            trip.asked += 1
            if not self._usable(taxi, t):
                continue
            taxi.trip, taxi.offers = trip.id, taxi.offers + 1
            trip.taxi = taxi
            trip.respond_s = t + self.fate.seconds(*DRIVER_S, taxi.id, "offer", taxi.offers)
            self.book.add(t, "driver_offered", taxi.id, phase="response", trip_id=trip.id, zone_id=trip.zone)
            return
        self._release_hold(t, trip, "DRIVER_REJECTED" if trip.answers.get("asked") else "NO_DRIVER")

    def _responses(self, t):
        for trip in list(self.offers.values()):
            if trip.phase == "REPS":
                for call in trip.calls:
                    at, yes, told = trip.answers[call.id]
                    if at <= t and not told:
                        trip.answers[call.id][2] = True
                        self.book.add(t, "rep_accepted" if yes else "rep_rejected", call.id, phase="response", trip_id=trip.id)
                        if not yes:
                            a, b = (x.id for x in trip.calls)
                            self.excluded |= {(a, b), (b, a)}
                            self._release_hold(t, trip, "REP_REJECTED", phase="response")
                            break
                else:
                    if all(told for _, _, told in trip.answers.values()):
                        trip.answers = {}
                        self._ask(t, trip)
            elif trip.respond_s <= t:
                taxi = trip.taxi
                if self.fate.yes(self.c["driver_accept"], taxi.id, "offer", taxi.offers):
                    self._confirm(t, trip, taxi)
                    continue
                self.book.add(t, "driver_rejected", taxi.id, phase="response", trip_id=trip.id)
                trip.answers["asked"] = True
                for call in trip.calls:
                    call.refused.add(taxi.id)
                taxi.trip = trip.taxi = None
                self._ask(t, trip)

    def _release_hold(self, t, trip, reason, phase="action"):
        """Return everything the hold had taken, exactly once."""
        del self.trips[trip.id]
        if trip.taxi:
            trip.taxi.trip = None
        self.book.add(t, "bay_released", trip.bay, phase=phase, trip_id=trip.id, reason=reason)
        for call in trip.calls:
            self.book.add(t, "hold_released", call.id, phase=phase, trip_id=trip.id, reason=reason)
            call.state, call.trip, call.retry_s = "UNASSIGNED", None, t + RETRY_S

    def _confirm(self, t, trip, taxi):
        problem = (
            "ZONE_CLOSED" if trip.zone in self.closed
            else "BAY_DISABLED" if trip.bay in self.disabled
            else "CALL_DEADLINE" if any(t >= c.limit_s for c in trip.calls)
            else None
        )  # fmt: skip
        if problem:
            self._release_hold(t, trip, problem, phase="response")
            return
        self.book.add(t, "driver_accepted", taxi.id, phase="response", trip_id=trip.id)
        self._drop_recommendation(t, taxi, "SUPERSEDED")
        trip.phase = "HELD"
        for call in trip.calls:
            call.state = "ASSIGNED"
            self.book.add(
                t, "assigned", call.id, phase="response", trip_id=trip.id, taxi_id=taxi.id,
                zone_id=trip.zone, bay_id=trip.bay, planned_board_s=round(trip.board_s),
            )  # fmt: skip
            self._start_walk(t, call, trip.zone)

    def _start_walk(self, t, call, zone):
        """From the gate, or back from another stand if the party was already walking."""
        if call.zone == zone:
            return  # 계속 걷거나 이미 그 승차대에 있다
        back = 0
        if call.walk_from is not None:
            back = min(max(0, t - call.walk_from[0]), call.walk_from[1])
        call.zone, call.present = zone, False
        begin = max(t, call._hidden["exit_s"])
        seconds = call.walks[zone]
        call.walk_from = begin + back, seconds
        call.arrive_s = begin + back + seconds
        call.expect_s = max(t, call.ready_s) + back + seconds
        self.book.add(t, "walk_started", call.id, zone_id=zone, expected_s=call.expect_s)

    def _release_trip(self, t, trip, reason, phase="action"):
        """Undo a confirmed trip before anyone boarded, or close it after its last party left."""
        taxi = trip.taxi
        parties = [c for c in trip.calls if c.id not in trip.boarded]
        self.trips.pop(trip.id, None)
        if trip.phase in ("HELD", "APPROACH"):
            self.book.add(t, "bay_released", trip.bay, phase=phase, trip_id=trip.id, reason=reason)
        for call in parties:
            self.book.add(t, "assignment_released", call.id, phase=phase, trip_id=trip.id, reason=reason)
            call.state, call.trip, call.retry_s = "UNASSIGNED", None, t
        taxi.trip = None
        if taxi.state == "LOST":
            return
        if trip.phase == "APPROACH":
            taxi.state, taxi.commanded, taxi.moved = "FREE", None, False
        elif trip.phase in ("BAY", "SERVICE"):
            # 칸에 서 있던 빈 차는 움직임이 관측될 때까지 칸을 계속 차지한다.
            trip.calls, trip.boarded, trip.service_end = [], [], t
            self.trips[trip.id] = trip
            taxi.trip, trip.phase = trip.id, "EXIT"
            trip.must_leave = not self._drive_home(t, taxi)

    # 승객과 승차 ----------------------------------------------------------------

    def _walk(self, t):
        for call in self.queue[: self.revealed]:
            if call.waiting and call.zone and not call.present and not call._hidden["no_show"]:
                if call.arrive_s <= t:
                    call.present = True
                    self.book.add(t, "passenger_arrived", call.id, zone_id=call.zone)

    def _serve(self, t, taxi, trip):
        if trip.phase == "BAY":
            for call in list(trip.calls):
                if call.id in trip.boarded:
                    continue
                if call.present and call.zone == trip.zone:
                    self.book.add(
                        t, "boarded", call.id, trip_id=trip.id, taxi_id=taxi.id, zone_id=trip.zone,
                        bay_id=trip.bay, people=call.people, wait_s=t - call.request_s,
                    )  # fmt: skip
                    call.state = "ONBOARD"
                    trip.boarded.append(call.id)
                elif t >= max(trip.bay_s, call.expect_s) + self.c["no_show_grace_s"]:
                    self.book.add(t, "no_show", call.id, trip_id=trip.id, taxi_id=taxi.id)
                    self._gone(t, call, "NO_SHOW", trip)
            if trip.phase == "BAY" and trip.boarded and len(trip.boarded) == len(trip.calls):
                trip.phase, trip.service_end = "SERVICE", t + self.c["dwell_s"]
        elif t >= trip.service_end:
            path = self._ride_path(trip)
            try:
                if path == trip.path[trip.at :]:
                    self.session.resume(taxi.id)
                else:
                    self.session.go(taxi.id, self.plan.names(path), self._drops(trip), True)
                    trip.path, trip.at = path, 0
            except CommandError as error:
                self._refused(t, taxi, "leave", error)
                return
            trip.phase = "EXIT"

    def _drops(self, trip):
        return [("road", c.destination) for c in trip.calls if c.id not in trip.dropped]

    def _ride_path(self, trip):
        """Curb to every remaining stop, in the agreed order."""
        stops = [self.plan.index[c.destination["edge"]] for c in trip.calls]
        path = self.plan.from_curb(trip.zone, stops[0])
        for a, b in zip(stops, stops[1:]):
            if a != b or trip.calls[1].destination["pos"] <= trip.calls[0].destination["pos"]:
                path = path + self.paths.between(a, b)[1:]
        return path

    # 위치와 이동 명령 -------------------------------------------------------------

    def locate(self, taxi):
        """(road, position, speed, parked) or None while off the known roads."""
        if not taxi.entered:
            return taxi.origin, 0.0, 0.0, True
        m = self.motion.get(taxi.id)
        if m is None or m.edge not in self.plan.index:
            return None
        return self.plan.index[m.edge], max(0.0, m.pos), m.speed, m.parked

    def _turnable(self, taxi, place, path):
        i, pos, speed, parked = place
        if parked:
            return True
        trip = self.trips.get(taxi.trip)
        route = trip.path[trip.at :] if trip and trip.path else taxi.path
        k = route.index(i) if i in route else len(route)
        following = route[k + 1] if k + 1 < len(route) else None
        return can_turn(self.plan, i, pos, speed, following, path[1] if len(path) > 1 else None)

    def _approach(self, t, taxi, trip):
        place = self.locate(taxi)
        if place is None:
            return
        i, pos, _, parked = place
        eta = self.plan.eta(i, pos, trip.zone, self.traffic)
        if eta is None:
            if parked:
                self._release_trip(t, trip, "UNREACHABLE")
            return
        if not self._turnable(taxi, place, eta["path"]):
            return
        after = self._ride_path(trip)
        path = eta["path"] + after[1:]
        stops = [("park", trip.bay), *self._drops(trip)]
        try:
            if taxi.entered:
                self.session.go(taxi.id, self.plan.names(path), stops, parked)
            else:
                self.session.insert(taxi.id, self.plan.names(path), stops)
        except CommandError as error:
            self._refused(t, taxi, "approach", error)
            self._release_trip(t, trip, "COMMAND_REJECTED")
            return
        trip.path, trip.at, trip.steer = path, len(eta["path"]) - 1, False
        trip.deadline = trip.deadline or t + ENTRY_LIMIT_S
        if trip.phase == "HELD":
            trip.phase = "APPROACH"
            taxi.state = "BUSY"
            self.book.add(t, "approaching", taxi.id, trip_id=trip.id, zone_id=trip.zone, bay_id=trip.bay)
        taxi.commanded, taxi.moved = t, False

    def _drive_home(self, t, taxi):
        place = self.locate(taxi)
        if place is None:
            return False
        home = self.plan.resting_place(place[0], taxi.home_radius, taxi.id)
        # 승차대에서는 기존 귀환 규칙이 길을 못 찾으므로 고정 비용으로 가까운 대기 도로를 고른다.
        home = home or self.paths.resting(place[0], taxi.home_radius, taxi.id)
        if home is None or len(home[0]) < 2 or not self._turnable(taxi, place, home[0]):
            return False
        path, pos = home
        stop = dict(edge=self.plan.keys[path[-1]], pos=pos, lane=int(self.plan.lane[path[-1]]))
        try:
            self.session.go(taxi.id, self.plan.names(path), [("road", stop)], place[3])
        except CommandError as error:
            self._refused(t, taxi, "return", error)
            return False
        taxi.path = path
        return True

    def _go_home(self, t, taxi):
        if not taxi.entered:
            taxi.state = "IDLE"
        elif self._drive_home(t, taxi):
            taxi.state = "RETURNING"
            self.book.add(t, "returning", taxi.id)
        else:
            place = self.locate(taxi)
            if place and place[3] and self.plan.wait[place[0]]:
                taxi.state = "IDLE"
                self.book.add(t, "idle", taxi.id)

    def _avoid_blocked_merge(self, t, taxi, trip):
        place = self.locate(taxi)
        if place is None or t < trip.check_s or trip.detours >= MAX_DETOURS:
            return
        i, pos, speed, _ = place
        if i not in trip.path[trip.at :]:
            return
        trip.at = trip.path.index(i, trip.at)
        ahead = trip.path[trip.at :]
        goal = self.plan.index[self._next_drop(trip).destination["edge"]]
        if goal not in ahead:
            return
        k = ahead.index(goal)
        path = ahead[: k + 1]
        if not self.detours.blocked_ahead(path, pos):
            return
        lane = int(self.motion[taxi.id].lane.rsplit("_", 1)[1])
        new, tried = self.detours.from_here(path, lane, pos, speed)
        if not tried:
            return
        trip.check_s = t + DETOUR_EVERY_S
        if new is None:
            return
        whole = new + ahead[k + 1 :]
        try:
            self.session.go(taxi.id, self.plan.names(whole), self._drops(trip), False)
        except CommandError as error:
            self._refused(t, taxi, "detour", error)
            return
        trip.path, trip.at = whole, 0
        trip.detours += 1
        self.book.add(t, "rerouted", taxi.id, trip_id=trip.id, reason="BLOCKED_MERGE")

    # 칸 계획과 배차 ---------------------------------------------------------------

    def _usable(self, taxi, t):
        return taxi.state in AVAILABLE and taxi.trip is None and taxi.duty(t)

    def _eta(self, taxi, zone, memo):
        key = taxi.id, zone
        if key not in memo:
            place = self.locate(taxi)
            memo[key] = self.plan.eta(place[0], place[1], zone, self.traffic) if place else None
        return memo[key]

    def _booked(self, bay):
        return sorted(
            (x for x in self.trips.values() if x.bay == bay and x.phase not in ("RIDE", "DROP")),
            key=lambda x: (x.phase not in AT_BAY, x.plan[0], x.id),
        )

    def _slot(self, t, zone, arrive, ready):
        """Earliest gap of any usable bay that holds the whole stop."""
        if zone in self.closed:
            return None
        best = None
        for bay in self.bays[zone]:
            if bay in self.disabled:
                continue
            start = max(arrive, ready - MARGIN_S, t)
            for trip in self._booked(bay):
                a, z = trip.plan
                if max(start, ready) + self.c["dwell_s"] + EXIT_S <= a:
                    break
                start = max(start, z)
            board = max(start, ready)
            row = dict(
                bay=bay, from_s=int(start), board_s=board, until_s=int(board) + self.c["dwell_s"] + EXIT_S
            )
            if best is None or (board, bay) < (best["board_s"], best["bay"]):
                best = row
        return best

    def _replan(self, t):
        memo = {}
        for zone, bays in self.bays.items():
            for bay in bays:
                free = t
                for trip in self._booked(bay):
                    if trip.phase in OFFERING:
                        ready = max(max(t, c.ready_s) + c.walks[zone] for c in trip.calls)
                    else:
                        ready = max([t, *(c.expect_s for c in trip.calls if c.id not in trip.boarded and not c.present)])
                    if trip.phase in AT_BAY:
                        begin = trip.plan[0]
                        end = max(t, (trip.service_end or ready + self.c["dwell_s"])) + EXIT_S
                    else:
                        if trip.phase not in OFFERING:
                            eta = self._eta(trip.taxi, zone, memo)
                            if eta:
                                trip.arrive_s = t + eta["eta_s"]
                        begin = max(t, trip.arrive_s, ready - MARGIN_S, free)
                        trip.board_s = max(begin, ready)
                        end = trip.board_s + self.c["dwell_s"] + EXIT_S
                        if trip.phase == "HELD":
                            trip.go = trip.arrive_s + MARGIN_S >= trip.board_s and trip.arrive_s + QUEUE_S >= free
                        elif trip.phase == "APPROACH" and not trip.taxi.entered and t >= trip.deadline:
                            self._entry_failed(t, trip)
                            continue
                    trip.plan = int(begin), int(end)
                    if trip.phase not in AT_BAY and max(abs(a - b) for a, b in zip(trip.plan, trip.logged)) >= 30:
                        trip.logged = trip.plan
                        self.book.add(
                            t, "bay_rescheduled", bay, trip_id=trip.id, from_s=trip.plan[0], until_s=trip.plan[1]
                        )
                    free = end

    def _entry_failed(self, t, trip):
        try:
            self.session.withdraw(trip.taxi.id)
        except CommandError as error:
            self._refused(t, trip.taxi, "withdraw", error)
            return
        self._release_trip(t, trip, "ENTRY_TIMEOUT")
        trip.taxi.state = "IDLE"

    def _dispatch(self, t):
        pending = [
            c for c in self.queue[: self.revealed] if c.state == "UNASSIGNED" and c.retry_s <= t < c.limit_s
        ]
        if not pending:
            return
        view = View(self, t, pending)
        for call in pending:
            if call.state != "UNASSIGNED":
                continue
            proposal = self.policy.propose(view, call.public())
            if proposal:
                self._open(t, proposal)
                view.changed()

    def _cost(self, a, b):
        """Free-flow seconds from a stand or a party's stop to another party's stop."""
        key = (a if isinstance(a, str) else a.destination["edge"]), b.destination["edge"]
        if key not in self.costs:
            end = self.plan.index[key[1]]
            if isinstance(a, str):
                path = self.plan.from_curb(a, end)
            else:
                path = self.paths.between(self.plan.index[key[0]], end)
            self.costs[key] = path and self.paths.seconds(path)
        return self.costs[key]

    # 분 경계, 예측, 추천 -------------------------------------------------------------

    def _labels(self, t):
        for taxi in self.taxis.values():
            trip = self.trips.get(taxi.trip)
            zone = None
            if taxi.state == "LOST":
                name = "LOST"
            elif trip and trip.phase in OFFERING:
                name = "OFFERED"
            elif trip and trip.phase == "APPROACH":
                name = "INBOUND" if taxi.entered and taxi.moved else "HELD"
                zone = trip.zone
            elif trip:
                name = dict(HELD="HELD", BAY="AT_BAY", SERVICE="AT_BAY", EXIT="AT_BAY").get(trip.phase, "ONBOARD")
                zone = trip.zone if name != "ONBOARD" else None
            elif taxi.state == "TO_STAGE":
                name, zone = ("INBOUND", taxi.stage) if taxi.moved else ("MOVING", None)
            elif not taxi.duty(t):
                name = "OFF"
            elif taxi.state == "STAGED":
                name, zone = "AVAILABLE", taxi.stage
            else:
                name = taxi.state
            if (name, zone) != taxi.label:
                taxi.label = name, zone
                self.book.add(t, "vehicle", taxi.id, state=name, zone_id=zone)

    def _minute(self, t):
        self._cross_check(t)
        self.feeder.push(self.book.events[self.feeder.taken :])
        accounts = self.feeder.boundary(t)
        meta = dict(scenario_id=None, run_id=self.book.ids["run_id"], show_id=self.book.ids["show_id"], notices=self.notices)
        rows = [
            minutes.row(accounts, zone, t, self.clock, meta)
            for zone in self.bays
            if not minutes.reported_gap(self.c["report_gaps"], zone, t)
        ]
        self.feeder.accounts.take_flows()
        self.history += rows
        roads = self.observe_roads(t) if self.observe_roads else []
        self.published.append((t, rows, roads))
        if not self.policy.recommends or not rows:
            return
        if any(r["from_s"] <= t < r["until_s"] for r in self.c["forecast_outages"]):
            self.predictions.append(dict(t=t, reason="OUTAGE"))
            return
        from .contract import b_to_e

        result = self.predictor(b_to_e(rows), self.history, roads, self.clock.at(t))
        self.predictions.append(dict(t=t, reason=None, rows=result))
        # 전달 지연이 0이어도 다음 제어 단계보다 먼저 쓰지 않는다.
        self.arriving.append((t + max(1, self.c["forecast_delay_s"]), result))

    def _cross_check(self, t):
        """The controller's own objects must agree with the ledger replay."""
        for zone in self.bays:
            state = self.book.accounts.people(zone)
            mine = defaultdict(int)
            for call in self.queue[: self.revealed]:
                at = self.trips[call.trip].zone if call.state == "ASSIGNED" else call.preferred
                if call.waiting and at == zone:
                    mine[call.state] += call.people
            for name in ("UNASSIGNED", "HELD", "ASSIGNED"):
                if state[name] != mine[name]:
                    self.mismatches.append(dict(t=t, zone=zone, state=name, ledger=state[name], control=mine[name]))

    def _recommend(self, t):
        for taxi, row in list(self.recommendations.items()):
            if row["respond_s"] is not None and row["respond_s"] <= t:
                self._answer_recommendation(t, self.taxis[taxi], row)
        plan_end = self.clock.sim(minutes.notice_at(minutes.stamped(self.notices, self.clock), t)[0])
        if not self.policy.recommends or not self.fresh or t < plan_end - RECOMMEND_BEFORE_S:
            return
        self.fresh = False
        now, zones, cars = self.clock.at(t), {}, {}
        for zone, lot in self.lots.items():
            forecast = self.cache.get(self.book.ids["show_id"], zone, now)
            if forecast is None or zone in self.closed:
                continue
            as_of = self.clock.sim(forecast["as_of"])
            known = [c for c in self.queue[: self.revealed] if c.preferred == zone]
            here = [x for x in self.taxis.values() if x.stage == zone and x.state in ("STAGED", "TO_STAGE")]
            zones[zone] = dict(
                forecasts=forecast["forecasts"],
                new_since=sum(c.people for c in known if as_of < c.request_s),
                parties=[c.people for c in known if c.state == "UNASSIGNED"],
                supply=sum(self._usable(x, t) for x in here),
                room=lot["slots"] - len(here),
                left_s=[as_of + 60 * h - t for h in (5, 10)],
            )
            cars[zone] = {}
            for taxi in self.taxis.values():
                if (
                    taxi.state in ("IDLE", "RETURNING")
                    and self._usable(taxi, t)
                    and taxi.id not in self.recommendations
                    and t - taxi.recommended_s >= 300
                ):
                    trip = self._to_lot(taxi, zone)
                    if trip:
                        cars[zone][taxi.id] = trip[1]
        for name, zone, horizon in recommend(t, zones, cars):
            taxi = self.taxis[name]
            taxi.recommended += 1
            taxi.recommended_s = t
            wait = self.fate.seconds(*RECOMMEND_S, name, "recommend", taxi.recommended)
            self.recommendations[name] = dict(zone=zone, respond_s=t + wait)
            self.book.add(t, "recommended", name, zone_id=zone, horizon_min=horizon, eta_s=round(cars[zone][name]))

    def _to_lot(self, taxi, zone):
        """(path, seconds) to the waiting area on the legal approach tree, or None."""
        place = self.locate(taxi)
        lot = self.lots[zone]
        goal = self.plan.index[lot["edge"]]
        if place is None:
            return None
        path = self.plan.to_curb(place[0], zone)
        if path is None or goal not in path[1:]:
            path = self.paths.between(place[0], goal)
            if path is None or len(path) < 2:
                return None
        else:
            path = path[: path.index(goal) + 1]
        return path, self.paths.seconds(path) + sum(self.traffic.delay(i) for i in path)

    def _answer_recommendation(self, t, taxi, row):
        yes = self.fate.yes(self.c["recommend_accept"], taxi.id, "recommend", taxi.recommended)
        place = self.locate(taxi)
        trip = self._to_lot(taxi, row["zone"]) if yes and self._usable(taxi, t) else None
        if not yes or not trip or row["zone"] in self.closed:
            del self.recommendations[taxi.id]
            reason = "IGNORED" if not yes else "ZONE_CLOSED" if row["zone"] in self.closed else "UNAVAILABLE"
            self.book.add(t, "recommendation_closed", taxi.id, reason=reason, zone_id=row["zone"])
            return
        path = trip[0]
        if not self._turnable(taxi, place, path):
            return  # 다음 제어 단계에 다시 본다
        lot = self.lots[row["zone"]]
        try:
            if taxi.entered:
                self.session.go(taxi.id, self.plan.names(path), [("park", lot["id"])], place[3])
            else:
                self.session.insert(taxi.id, self.plan.names(path), [("park", lot["id"])])
        except CommandError as error:
            self._refused(t, taxi, "stage", error)
            del self.recommendations[taxi.id]
            return
        taxi.state, taxi.stage, taxi.path = "TO_STAGE", row["zone"], path
        taxi.commanded, taxi.moved = t, False
        row["respond_s"] = None
        self.book.add(t, "recommendation_accepted", taxi.id, zone_id=row["zone"])

    def _drop_recommendation(self, t, taxi, reason):
        row = self.recommendations.pop(taxi.id, None)
        if row:
            self.book.add(t, "recommendation_closed", taxi.id, reason=reason, zone_id=row["zone"])


class View:
    """What a policy may read during one dispatch step."""

    def __init__(self, control, t, pending):
        self._c, self.now, self._pending = control, t, pending
        self._etas, self._places = {}, {}
        self.excluded = control.excluded
        self.changed()

    def changed(self):
        self._free = [x for x in self._c.taxis.values() if self._c._usable(x, self.now)]

    def open_zones(self, call):
        c = self._c
        return [z for z in call.eligible if z in c.bays and z not in c.closed and set(c.bays[z]) - c.disabled]

    def cars(self, zone, *calls):
        """[(taxi, eta)] of the nearest usable cars that did not refuse these parties."""
        c, people = self._c, sum(x.people for x in calls)
        refused = set().union(*(c.calls[x.id].refused for x in calls))
        ranked = []
        for taxi in self._free:
            if taxi.seats < people or taxi.id in refused:
                continue
            if taxi.id not in self._places:
                self._places[taxi.id] = c.locate(taxi)
            place = self._places[taxi.id]
            if place:
                cost = c.plan.base_cost(place[0], place[1], zone)
                if cost != float("inf"):
                    ranked.append((cost, taxi.id, taxi, place))
        ranked.sort(key=lambda r: r[:2])
        rows = []
        for _, name, taxi, place in ranked[: 2 * CANDIDATES]:
            eta = c._eta(taxi, zone, self._etas)
            if eta and c._turnable(taxi, place, eta["path"]):
                rows.append((name, eta))
                if len(rows) == CANDIDATES:
                    break
        return sorted(rows, key=lambda r: (r[1]["eta_s"], r[0]))

    def berths(self, zone):
        c = self._c
        return sorted(
            max([self.now, *(x.plan[1] for x in c._booked(b))]) for b in c.bays[zone] if b not in c.disabled
        )

    def slot(self, zone, arrive, ready):
        return self._c._slot(self.now, zone, arrive, ready)

    def partners(self, call):
        return [
            x.public() for x in self._pending
            if x.id != call.id and x.state == "UNASSIGNED" and x.pool_consent
            and x.destination["band"] != "outer" and call.destination["band"] != "outer"
        ]  # fmt: skip

    def match(self, zone, first, second):
        return self._c.match.order(zone, first, second)

    def may_share(self, zone, first, second, order):
        """A valid cheaper quote is required before a shared ride is even proposed."""
        c = self._c
        solo = [(x.id, x.people, c._cost(zone, x) * 10) for x in (first, second)]
        by = {x.id: x for x in (first, second)}
        metres = 10 * (c._cost(zone, by[order[0]]) + c._cost(by[order[0]], by[order[1]]))
        quote = c.quotes.quote(self.now, "+".join(order), solo, metres)
        problem = quote_problem(quote, c.clock.at(self.now))
        if problem:
            c.book.add(self.now, "share_blocked", first.id, reason=problem, other=second.id)
        return problem is None


NOT_PHYSICAL = (
    "recommended", "recommendation_closed", "recommendation_accepted", "forecast_received",
)  # fmt: skip


def physical(events):
    """Events without identifiers of the run and without advice nobody followed."""
    keys = ("run_id", "episode_id", "show_id", "event_id", "sequence", "entity_version", "policy")
    return [
        {k: v for k, v in e.items() if k not in keys} for e in events if e["event_type"] not in NOT_PHYSICAL
    ]
