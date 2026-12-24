"""Per-second controller joining observations, dispatch and fleet states.

It drives any session object offering insert, withdraw, redirect, send_back and
resume (see live_session.SumoSession), so the unit tests need no SUMO process.
"""

import math
from collections import defaultdict

from . import fleet as F
from .dispatch import CANDIDATES, Traffic, can_turn, choose, project_berths
from .trip_safety import Detours

HOLD_MARGIN_S = 30  # aim to reach the berth this long before the planned boarding
QUEUE_S = 5  # tolerated arrival before the projected berth is free
DROPOFF_S = 10
ENTRY_LIMIT_S = 60  # retry with another car if SUMO cannot insert this one
DETOUR_EVERY_S = 30  # per taxi, while a merge ahead stays blocked
MAX_DETOURS = 5  # per ride


class CommandError(Exception):
    """SUMO rejected one vehicle command while the connection remains usable."""


class Motion:
    """One observed vehicle state. edge is '' while SUMO has it off the network."""

    __slots__ = ("edge", "lane", "pos", "speed", "distance", "stopped", "parked")

    def __init__(self, edge, lane, pos, speed, distance, stopped=False, parked=False):
        self.edge = edge
        self.lane = lane
        self.pos = pos
        self.speed = speed
        self.distance = distance
        self.stopped = stopped
        self.parked = parked


class Observation:
    """State after one step. zones: {zone: (vehicle ids, halted cars, jam metres)}."""

    def __init__(self, time, taxis=None, **values):
        self.time = time
        self.taxis = taxis or {}
        self.departed = values.get("departed", ())
        self.arrived = values.get("arrived", ())
        self.teleported = values.get("teleported", ())
        self.collisions = values.get("collisions", ())
        self.emergency = values.get("emergency", ())
        self.edges = values.get("edges", {})
        self.zones = values.get("zones", {})


class Trip:
    """Working data of the current assignment."""

    def __init__(self, order, arrive_s):
        self.order = order
        self.arrive_s = arrive_s
        self.go = False
        self.deadline = None
        self.service_end = None
        self.drop_at = None
        self.route = None  # road indices of the last accepted route
        self.at = 0  # progress along it; a road may occur before and after the curb
        self.detours = 0
        self.check_s = 0


class Controller:
    def __init__(self, settings, plan, taxis, requests, exits, session, emit):
        self.settings = settings
        self.plan = plan
        self.session = session
        self.traffic = Traffic(plan, exits)
        self.detours = Detours(plan, self.traffic)
        self.rerouted = dict(rides=0, detours=0, without_option=0)
        self.fleet = F.Fleet(
            [dict(row, edge=plan.index[row["edge"]]) for row in taxis], requests, self._emit
        )
        self.write = emit
        self.trips = {}
        self.home = {}
        self.motion = {}
        self.colliding = set()
        self.incidents = dict(
            collisions=0,
            taxi_collisions=0,
            teleports=0,
            taxi_teleports=0,
            emergency_stops=0,
            taxi_emergency_stops=0,
            rejected_commands=0,
        )
        self.minutes = {zone: [] for zone in plan.curbs}
        self.window = None

    # Events and measurements ----------------------------------------------

    def _emit(self, event):
        self.write(event)
        zone, name = event["zone"], event["event"]
        if zone in self.minutes and name in ("boarded", "departed"):
            self._bucket(event["t"])[zone][name] += 1

    def _bucket(self, t):
        width = self.settings["interval_s"]
        start = int(t // width) * width
        if self.window is None or self.window[0] != start:
            rows = {}
            for zone in self.minutes:
                rows[zone] = dict(
                    start_s=start,
                    samples=0,
                    berths_used_mean=0.0,
                    passengers_waiting_max=0,
                    queue_max_m=None,
                    halted_max=None,
                    boarded=0,
                    departed=0,
                )
                self.minutes[zone].append(rows[zone])
            self.window = start, rows
        return self.window[1]

    def _measure(self, obs):
        rows = self._bucket(obs.time)
        used, waiting = defaultdict(int), defaultdict(int)
        for taxi in self.fleet.taxis.values():
            if taxi.state in F.AT_BERTH:
                used[taxi.zone] += 1
        for r in self.fleet.queue[: self.fleet.released]:
            if r.present and r.status in ("waiting", "assigned"):
                waiting[r.zone] += 1
        for zone, row in rows.items():
            row["samples"] += 1
            row["berths_used_mean"] += (used[zone] - row["berths_used_mean"]) / row["samples"]
            row["passengers_waiting_max"] = max(row["passengers_waiting_max"], waiting[zone])
            if zone in obs.zones:
                _, halted, metres = obs.zones[zone]
                row["queue_max_m"] = max(row["queue_max_m"] or 0, metres)
                row["halted_max"] = max(row["halted_max"] or 0, halted)

    def _incidents(self, obs):
        taxis = self.fleet.taxis
        current = {tuple(sorted(pair)) for pair in obs.collisions}
        # SUMO repeats an overlap every second while the pair remains in contact.
        for pair in sorted(current - self.colliding):
            ours = [v for v in pair if v in taxis]
            self.incidents["collisions"] += 1
            self.incidents["taxi_collisions"] += bool(ours)
            self._incident(obs.time, "collision", ours, vehicles=list(pair))
        self.colliding = current
        for name, key, ids in (
            ("teleport", "teleports", obs.teleported),
            ("emergency_stop", "emergency_stops", obs.emergency),
        ):
            for vehicle in ids:
                ours = [vehicle] if vehicle in taxis else []
                self.incidents[key] += 1
                self.incidents["taxi_" + key] += len(ours)
                self._incident(obs.time, name, ours, vehicles=[vehicle])

    def _incident(self, t, name, ours, **extra):
        taxi = self.fleet.taxis[ours[0]] if ours else None
        self.write(
            dict(
                t=t,
                event=name,
                taxi_id=taxi.id if taxi else None,
                request_id=taxi.request if taxi else None,
                trip_no=taxi.trip_no or None if taxi else None,
                zone=taxi.zone if taxi else None,
                **extra,
            )
        )

    def _rejected(self, t, taxi_id, action, error):
        self.incidents["rejected_commands"] += 1
        self._incident(t, "command_rejected", [taxi_id], action=action, reason=str(error))

    # Main loop -------------------------------------------------------------

    def step(self, obs):
        t = obs.time
        self.motion = obs.taxis
        for name in obs.departed:
            if name in self.fleet.taxis:
                self.fleet.taxis[name].entered = True
        for name, motion in obs.taxis.items():
            self.fleet.measure(name, motion.distance)
        self._incidents(obs)
        for name in obs.arrived:
            if name in self.fleet.taxis:
                self.fleet.lose(t, name, "left_network")
                self.trips.pop(name, None)
        self._observe_roads(obs)
        self.fleet.reveal(t)
        self.fleet.walk(t)
        for taxi in self.fleet.taxis.values():
            if taxi.state not in (F.IDLE, F.FREE, F.LOST):
                self._advance(t, taxi)
        if t % self.settings["dispatch_s"] == 0:
            self._dispatch(t)
            for taxi in self.fleet.taxis.values():
                if taxi.state == F.FREE:
                    self._go_home(t, taxi)
                elif taxi.state == F.ONBOARD:
                    self._avoid_blocked_merge(t, taxi)
        for taxi in self.fleet.taxis.values():
            if taxi.state == F.HELD and self.trips[taxi.id].go:
                self._start(t, taxi)
        self._measure(obs)

    def _observe_roads(self, obs):
        queues = {}
        for zone, (ids, halted, _) in obs.zones.items():
            # Taxis bound for this curb are already counted through their reservations.
            own = 0
            for name in ids:
                taxi, motion = self.fleet.taxis.get(name), obs.taxis.get(name)
                if taxi and motion and taxi.zone == zone and taxi.state == F.APPROACH:
                    own += motion.speed < 0.1
            queues[zone] = max(0, halted - own)
        self.traffic.observe(obs.edges, queues)

    def _advance(self, t, taxi):
        trip = self.trips.get(taxi.id)
        if taxi.state == F.APPROACH and not taxi.entered:
            if t >= trip.deadline:
                try:
                    self.session.withdraw(taxi.id)
                except CommandError as error:
                    self._rejected(t, taxi.id, "withdraw", error)
                    return
                self._cancel(t, taxi, "entry_timeout", parked=True)
            return
        motion = self.motion.get(taxi.id)
        if motion is None:
            return
        if taxi.state == F.RETURNING:
            if motion.stopped and motion.edge == self.plan.keys[self.home[taxi.id][-1]]:
                self.fleet.rest(t, taxi.id)
            return
        if taxi.state == F.HELD:
            return
        curb = self.plan.curbs[taxi.zone]["edge"]
        target = self.fleet.requests[taxi.request].destination
        if taxi.state == F.APPROACH and motion.stopped:
            if motion.edge == curb:
                self.fleet.at_curb(t, taxi.id)
            elif motion.edge == target["edge"]:
                # A forced move carried it past the berth. Nobody boarded.
                taxi.previous = F.FREE
                self._cancel(t, taxi, "missed_curb", parked=True)
                return
        if taxi.state == F.CURB and self.fleet.board(t, taxi.id):
            trip.service_end = t + self.settings["dwell_s"]
        if taxi.state == F.SERVICE and t >= trip.service_end:
            try:
                self.session.resume(taxi.id)
            except CommandError as error:
                self._rejected(t, taxi.id, "resume", error)
            else:
                self.fleet.pull_out(taxi.id)
        elif taxi.state == F.LEAVING:
            # The reservation ends with observed movement, not with the command.
            if not motion.stopped and (motion.speed > 0.1 or motion.edge != curb):
                self.traffic.left_berth(taxi.zone, t - trip.service_end)
                self.fleet.depart(t, taxi.id)
        elif taxi.state == F.ONBOARD:
            if motion.stopped and motion.edge == target["edge"]:
                self.fleet.stop_to_drop(taxi.id)
                trip.drop_at = t + DROPOFF_S
        elif taxi.state == F.DROPPING and t >= trip.drop_at:
            self.fleet.drop(
                t, taxi.id, edge=motion.edge, lane=motion.lane, pos=round(motion.pos, 2)
            )
            del self.trips[taxi.id]

    def _cancel(self, t, taxi, reason, parked):
        self.fleet.cancel(t, taxi.id, reason, parked=parked)
        self.trips.pop(taxi.id, None)

    # Positions and commands -------------------------------------------------

    def locate(self, taxi):
        """(road index, position, speed, parked), or None while turning or off-network."""
        if not taxi.entered:
            return taxi.origin, 0.0, 0.0, True
        motion = self.motion.get(taxi.id)
        if motion is None or motion.edge not in self.plan.index:
            return None
        return self.plan.index[motion.edge], max(0.0, motion.pos), motion.speed, motion.parked

    def _turnable(self, taxi, place, path):
        i, pos, speed, parked = place
        if parked:
            return True
        route = self.home.get(taxi.id, [])
        k = route.index(i) if i in route else len(route)
        following = route[k + 1] if k + 1 < len(route) else None
        return can_turn(self.plan, i, pos, speed, following, path[1] if len(path) > 1 else None)

    def _start(self, t, taxi):
        place = self.locate(taxi)
        if place is None:
            return
        i, pos, _, parked = place
        trip = self.plan.eta(i, pos, taxi.zone, self.traffic)
        if trip is None:
            if parked:
                self._cancel(t, taxi, "unreachable", parked=True)
            return
        if not self._turnable(taxi, place, trip["path"]):
            return
        target = self.fleet.requests[taxi.request].destination
        after = self.plan.from_curb(taxi.zone, self.plan.index[target["edge"]])
        curb = self.plan.curbs[taxi.zone]
        if self.detours.blocked_ahead(after, curb["end"]):
            lane = int(curb["lane"].rsplit("_", 1)[1])
            after = self.detours.from_here(after, lane, curb["end"], 0.0)[0] or after
        path = trip["path"] + after[1:]
        route = self.plan.names(path)
        try:
            if taxi.entered:
                self.session.redirect(taxi.id, route, taxi.zone, target, parked)
            else:
                self.session.insert(taxi.id, route, taxi.zone, target)
        except CommandError as error:
            self._rejected(t, taxi.id, "approach", error)
            self._cancel(t, taxi, "command_rejected", parked=parked)
            if not parked:
                self._drive_home(t, taxi, i, parked)
            return
        work = self.trips[taxi.id]
        work.deadline = t + ENTRY_LIMIT_S
        work.route, work.at = path, len(trip["path"]) - 1  # used again after boarding
        self.fleet.approach(t, taxi.id)

    def _avoid_blocked_merge(self, t, taxi):
        """With a passenger, leave the planned route before a merge nobody can enter."""
        trip, place = self.trips[taxi.id], self.locate(taxi)
        if place is None or t < trip.check_s or trip.detours >= MAX_DETOURS:
            return
        i, pos, speed, _ = place
        if i not in trip.route[trip.at :]:
            return
        trip.at = trip.route.index(i, trip.at)
        path = trip.route[trip.at :]
        if not self.detours.blocked_ahead(path, pos):
            return
        lane = int(self.motion[taxi.id].lane.rsplit("_", 1)[1])
        new, tried = self.detours.from_here(path, lane, pos, speed)
        if not tried:
            return  # too close to the next turn, look again after it
        trip.check_s = t + DETOUR_EVERY_S
        if new is None:
            self.rerouted["without_option"] += 1
            return
        target = self.fleet.requests[taxi.request].destination
        try:
            self.session.detour(taxi.id, self.plan.names(new), target)
        except CommandError as error:
            self._rejected(t, taxi.id, "detour", error)
            return
        trip.route = trip.route[: trip.at] + new
        self.rerouted["rides"] += not trip.detours
        self.rerouted["detours"] += 1
        trip.detours += 1
        self._incident(t, "rerouted", [taxi.id], reason="blocked_merge")

    def _drive_home(self, t, taxi, i, parked):
        place = self.plan.resting_place(i, taxi.home_radius, taxi.id)
        if place is None or len(place[0]) < 2:
            return False
        path, pos = place
        try:
            self.session.send_back(
                taxi.id, self.plan.names(path), pos, int(self.plan.lane[path[-1]]), parked
            )
        except CommandError as error:
            self._rejected(t, taxi.id, "return", error)
            return False
        self.home[taxi.id] = path
        return True

    def _go_home(self, t, taxi):
        place = self.locate(taxi)
        if place is None:
            return
        if self._drive_home(t, taxi, place[0], place[3]):
            self.fleet.go_back(t, taxi.id)
        else:
            self.fleet.rest(t, taxi.id)  # already in the waiting ring, or no legal place

    # Dispatch ----------------------------------------------------------------

    def _eta(self, taxi, zone, memo):
        key = taxi.id, zone
        if key not in memo:
            place = self.locate(taxi)
            memo[key] = self.plan.eta(place[0], place[1], zone, self.traffic) if place else None
        return memo[key]

    def _jobs(self, t, memo):
        jobs = {zone: [] for zone in self.plan.curbs}
        for taxi in self.fleet.taxis.values():
            if taxi.state not in (F.HELD, F.APPROACH, *F.AT_BERTH):
                continue
            trip = self.trips[taxi.id]
            request = self.fleet.requests[taxi.request]
            parked = taxi.state in F.AT_BERTH
            if not parked:
                eta = self._eta(taxi, taxi.zone, memo)
                if eta:
                    trip.arrive_s = t + eta["eta_s"]
            jobs[taxi.zone].append(
                dict(
                    key=taxi.id,
                    order=trip.order,
                    parked=parked,
                    boarded_s=request.boarded_s,
                    arrive_s=trip.arrive_s,
                    ready_s=request.curb_s,
                )
            )
        return jobs

    def _project(self, t, zone, jobs):
        return project_berths(
            t,
            self.plan.curbs[zone]["slots"],
            jobs,
            self.settings["dwell_s"],
            self.traffic.exit_delay(zone),
        )

    def _candidates(self, zone, places, blocked, memo):
        """The nearest usable cars first; ties and scores are left to choose()."""
        ranked = []
        for taxi, place in places:
            cost = self.plan.base_cost(place[0], place[1], zone)
            if math.isfinite(cost):
                ranked.append((cost, taxi.id, taxi, place))
        ranked.sort(key=lambda row: row[:2])
        rows = [(name, None, "turning") for name in blocked[:CANDIDATES]]
        found = 0
        for _, name, taxi, place in ranked[: 3 * CANDIDATES]:
            trip = self._eta(taxi, zone, memo)
            if trip is None:
                rows.append((name, None, "unreachable"))
            elif not self._turnable(taxi, place, trip["path"]):
                rows.append((name, None, "turning"))
            else:
                rows.append((name, trip, None))
                found += 1
                if found == CANDIDATES:
                    break
        return rows

    def _dispatch(self, t):
        pending = self.fleet.waiting()
        held = [x for x in self.fleet.taxis.values() if x.state == F.HELD]
        if not pending and not held:
            return
        memo = {}
        jobs = self._jobs(t, memo)
        berths, planned = {}, {}
        for zone in jobs:
            berths[zone], plan = self._project(t, zone, jobs[zone])
            planned.update(plan)
        places, blocked = [], []
        if pending:
            for taxi in self.fleet.available(t):
                place = self.locate(taxi)
                if place:
                    places.append((taxi, place))
                else:
                    blocked.append(taxi.id)
        for request in pending:
            zones = [request.zone] if request.zone else list(jobs)
            taxis = {z: self._candidates(z, places, blocked, memo) for z in zones}
            best, records = choose(t, request, taxis, berths, self.settings)
            if best is None:
                continue
            zone, name = best["zone"], best["taxi_id"]
            detail = {k: best[k] for k in ("board_s", "eta_s", "delay_s", "walk_s", "berth_free_s")}
            self.fleet.assign(t, request.id, name, zone, **detail, candidates=records)
            taxi = self.fleet.taxis[name]
            self.trips[name] = Trip((best["board_s"], request.request_s, request.id), t + best["eta_s"])
            places = [row for row in places if row[0] is not taxi]
            jobs[zone].append(
                dict(
                    key=name,
                    order=self.trips[name].order,
                    parked=False,
                    boarded_s=None,
                    arrive_s=self.trips[name].arrive_s,
                    ready_s=request.curb_s,
                )
            )
            berths[zone], plan = self._project(t, zone, jobs[zone])
            planned.update(plan)
            held.append(taxi)
        for taxi in held:
            trip = self.trips[taxi.id]
            berth_s, board_s = planned[taxi.id]
            # Wait for the passenger in a berth, but not for a berth in the traffic lane.
            if trip.arrive_s + HOLD_MARGIN_S >= board_s and trip.arrive_s + QUEUE_S >= berth_s:
                trip.go = True

    # Closing account ----------------------------------------------------------

    def metrics(self):
        result = self.fleet.summary()
        wait = result["pickup_wait_s"]
        for rows in self.minutes.values():
            for row in rows:
                row["berths_used_mean"] = round(row["berths_used_mean"], 3)
        return dict(
            result,
            pickup_median_s=wait["median"],
            pickup_p95_s=wait["p95"],
            pickup_samples=wait["completed"],
            pickup_denominator=wait["denominator"],
            **self.incidents,
            detours=dict(self.rerouted),
            interval_s=self.settings["interval_s"],
            zones={
                zone: dict(
                    name=self.plan.curbs[zone]["name"],
                    boarded=sum(row["boarded"] for row in rows),
                    departed=sum(row["departed"] for row in rows),
                    by_interval=rows,
                )
                for zone, rows in self.minutes.items()
            },
        )
