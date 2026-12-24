"""Taxi and request states for the live run. Pure bookkeeping, no SUMO dependency.

A taxi moves through idle -> held -> approach -> curb -> service -> leaving ->
onboard -> dropping -> free -> returning -> idle. ``held`` means the call and a
berth are reserved but the car has not yet turned towards the curb. ``free`` is
the moment after a drop-off, when the car may take another call where it stands.
Every trip is identified by (taxi_id, trip_no), every passenger by request_id.
"""

import math
from statistics import median

IDLE = "idle"
HELD = "held"
APPROACH = "approach"
CURB = "curb"
SERVICE = "service"
LEAVING = "leaving"
ONBOARD = "onboard"
DROPPING = "dropping"
FREE = "free"
RETURNING = "returning"
LOST = "lost"

AVAILABLE = (IDLE, FREE, RETURNING)
BEFORE_BOARDING = (HELD, APPROACH, CURB)
AT_BERTH = (CURB, SERVICE, LEAVING)
CARRYING = (SERVICE, LEAVING, ONBOARD, DROPPING)

# Requests: hidden until their call time, then in exactly one of the others.
REQUEST_STATES = ("hidden", "waiting", "assigned", "onboard", "dropped", "lost")


def p95(values):
    """Nearest-rank percentile, as in the fixed-plan runner."""
    return sorted(values)[math.ceil(0.95 * len(values)) - 1] if values else None


class Request:
    def __init__(self, row):
        self.id = row["request_id"]
        self.request_s = row["request_s"]
        self.gate = row["gate"]
        self.walks = dict(row["walks"])
        self.destination = row["destination"]
        self.status = "hidden"
        self.taxi = None
        self.zone = None  # fixed by the first assignment, the passenger walks there
        self.curb_s = None  # when the walk to that curb ends
        self.present = False
        self.boarded_s = None
        self.dropped_s = None
        self.cancelled = 0


class Taxi:
    def __init__(self, row):
        self.id = row["taxi_id"]
        self.origin = row["edge"]
        self.home_radius = row["radius_m"]
        self.state = IDLE
        self.trip_no = 0
        self.request = None
        self.zone = None
        self.entered = False  # present in SUMO
        self.blocked_until = 0
        self.previous = IDLE  # state to restore if an assignment is cancelled
        self.odometer = None
        self.metres = dict(approach=0.0, occupied=0.0, returning=0.0)


class Fleet:
    def __init__(self, taxis, requests, emit):
        self.taxis = {row["taxi_id"]: Taxi(row) for row in taxis}
        self.requests = {row["request_id"]: Request(row) for row in requests}
        if len(self.taxis) != len(taxis) or len(self.requests) != len(requests):
            raise ValueError("택시 또는 호출 ID 중복")
        self.queue = sorted(self.requests.values(), key=lambda r: (r.request_s, r.id))
        self.released = 0
        self.emit = emit
        self.boardings = []
        self.cancellations = 0

    def _event(self, t, name, taxi=None, request=None, zone=None, **extra):
        self.emit(
            dict(
                t=t,
                event=name,
                taxi_id=taxi.id if taxi else None,
                request_id=request.id if request else None,
                trip_no=taxi.trip_no if taxi and taxi.trip_no else None,
                zone=zone,
                **extra,
            )
        )

    def _expect(self, taxi, *states):
        if taxi.state not in states:
            raise ValueError(f"{taxi.id} 상태 {taxi.state}에서 허용되지 않는 전이")

    def _pair(self, taxi_id, *states):
        taxi = self.taxis[taxi_id]
        self._expect(taxi, *states)
        return taxi, self.requests[taxi.request]

    # Requests and walking -------------------------------------------------

    def reveal(self, t):
        """Publish only calls already made. Later calls stay invisible to dispatch."""
        while self.released < len(self.queue) and self.queue[self.released].request_s <= t:
            request = self.queue[self.released]
            self.released += 1
            request.status = "waiting"
            self._event(t, "requested", request=request, gate=request.gate)

    def walk(self, t):
        for request in self.queue[: self.released]:
            if request.curb_s is not None and not request.present and request.curb_s <= t:
                request.present = True
                self._event(t, "passenger_arrived", request=request, zone=request.zone)

    def waiting(self):
        return [r for r in self.queue[: self.released] if r.status == "waiting"]

    # Taxi transitions -----------------------------------------------------

    def available(self, t):
        return [
            x for x in self.taxis.values() if x.state in AVAILABLE and x.blocked_until <= t
        ]

    def assign(self, t, request_id, taxi_id, zone, **detail):
        taxi, request = self.taxis[taxi_id], self.requests[request_id]
        self._expect(taxi, *AVAILABLE)
        if request.status != "waiting" or taxi.blocked_until > t:
            raise ValueError(f"{request_id} 또는 {taxi_id} 이중 배정")
        if request.zone not in (None, zone):
            raise ValueError(f"{request_id} 이동 중 승차장 변경")
        if request.zone is None:
            request.zone = zone
            request.curb_s = t + request.walks[zone]
        taxi.previous = taxi.state
        taxi.state, taxi.request, taxi.zone = HELD, request_id, zone
        taxi.trip_no += 1
        request.status, request.taxi = "assigned", taxi_id
        self._event(t, "assigned", taxi, request, zone, **detail)

    def approach(self, t, taxi_id):
        taxi, request = self._pair(taxi_id, HELD)
        taxi.state = APPROACH
        self._event(t, "approaching", taxi, request, taxi.zone)

    def cancel(self, t, taxi_id, reason, *, parked, block_s=60):
        """Undo a reservation before boarding. The passenger keeps the same curb."""
        taxi, request = self._pair(taxi_id, HELD, APPROACH)
        self._event(t, "assignment_cancelled", taxi, request, taxi.zone, reason=reason)
        request.status, request.taxi = "waiting", None
        request.cancelled += 1
        self.cancellations += 1
        if not taxi.entered:
            taxi.state = IDLE
        elif parked:
            taxi.state = FREE if taxi.previous == FREE else IDLE
        else:
            taxi.state = RETURNING
        taxi.request = taxi.zone = None
        taxi.blocked_until = t + block_s

    def at_curb(self, t, taxi_id):
        taxi, request = self._pair(taxi_id, APPROACH)
        taxi.state = CURB
        self._event(t, "at_curb", taxi, request, taxi.zone)

    def board(self, t, taxi_id):
        """True once, when both the parked car and its passenger are present."""
        taxi, request = self._pair(taxi_id, CURB)
        if not request.present:
            return False
        taxi.state = SERVICE
        request.status, request.boarded_s = "onboard", t
        self.boardings.append((taxi.id, taxi.trip_no, request.id))
        wait = t - request.request_s
        self._event(t, "boarded", taxi, request, taxi.zone, wait_s=wait)
        return True

    def pull_out(self, taxi_id):
        taxi, _ = self._pair(taxi_id, SERVICE)
        taxi.state = LEAVING

    def depart(self, t, taxi_id):
        taxi, request = self._pair(taxi_id, LEAVING)
        taxi.state = ONBOARD
        self._event(t, "departed", taxi, request, taxi.zone)

    def stop_to_drop(self, taxi_id):
        taxi, _ = self._pair(taxi_id, ONBOARD)
        taxi.state = DROPPING

    def drop(self, t, taxi_id, **detail):
        taxi, request = self._pair(taxi_id, DROPPING)
        request.status, request.dropped_s = "dropped", t
        self._event(t, "dropped", taxi, request, taxi.zone, **detail)
        taxi.state, taxi.request, taxi.zone = FREE, None, None

    def go_back(self, t, taxi_id):
        taxi = self.taxis[taxi_id]
        self._expect(taxi, FREE)
        taxi.state = RETURNING
        self._event(t, "returning", taxi)

    def rest(self, t, taxi_id):
        taxi = self.taxis[taxi_id]
        self._expect(taxi, FREE, RETURNING)
        taxi.state = IDLE
        self._event(t, "idle", taxi)

    def lose(self, t, taxi_id, reason):
        """A car that left SUMO unexpectedly never counts as an arrival."""
        taxi = self.taxis[taxi_id]
        request = self.requests[taxi.request] if taxi.request else None
        self._event(t, "lost", taxi, request, taxi.zone, reason=reason)
        if request and taxi.state in BEFORE_BOARDING:
            request.status, request.taxi = "waiting", None
            request.cancelled += 1
            self.cancellations += 1
        elif request:
            request.status = "lost"
        taxi.state, taxi.request, taxi.zone, taxi.entered = LOST, None, None, False

    def measure(self, taxi_id, odometer):
        """Add observed movement to the current leg. Unknown readings add nothing."""
        taxi = self.taxis[taxi_id]
        if odometer is None or not math.isfinite(odometer) or odometer < 0:
            return
        if taxi.odometer is not None and odometer > taxi.odometer:
            if taxi.state in CARRYING:
                leg = "occupied"
            elif taxi.state in (APPROACH, CURB):
                leg = "approach"
            else:
                leg = "returning"
            taxi.metres[leg] += odometer - taxi.odometer
        taxi.odometer = odometer

    # Closing account ------------------------------------------------------

    def summary(self):
        counts = {name: 0 for name in REQUEST_STATES}
        for request in self.requests.values():
            counts[request.status] += 1
        released = len(self.requests) - counts["hidden"]
        waits = [
            r.boarded_s - r.request_s for r in self.requests.values() if r.boarded_s is not None
        ]
        rides = [r.dropped_s - r.boarded_s for r in self.requests.values() if r.dropped_s is not None]
        states = {}
        for taxi in self.taxis.values():
            states[taxi.state] = states.get(taxi.state, 0) + 1
        cabs = {taxi for taxi, _, _ in self.boardings}
        metres = {
            leg: round(sum(x.metres[leg] for x in self.taxis.values()), 1)
            for leg in ("approach", "occupied", "returning")
        }
        return dict(
            requests=len(self.requests),
            released=released,
            not_released=counts["hidden"],
            request_status={k: v for k, v in counts.items() if k != "hidden"},
            boarded=len(waits),
            dropped=counts["dropped"],
            unserved=counts["waiting"] + counts["assigned"],
            not_dropped=counts["onboard"] + counts["lost"],
            pickup_wait_s=dict(
                median=median(waits) if waits else None,
                p95=p95(waits),
                completed=len(waits),
                denominator=released,
            ),
            ride_s=dict(median=median(rides) if rides else None, completed=len(rides)),
            taxis=len(self.taxis),
            taxis_used=len(cabs),
            reused_trips=len(self.boardings) - len(cabs),
            taxi_status=states,
            returning_unfinished=states.get(RETURNING, 0) + states.get(FREE, 0),
            assignment_cancellations=self.cancellations,
            distance_m=metres,
            empty_distance_m=round(metres["approach"] + metres["returning"], 1),
        )
