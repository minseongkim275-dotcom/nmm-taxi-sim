"""Watch the taxis of one testbed run second by second. No SUMO dependency.

A stall is an uninterrupted standstill that nobody planned. Boarding, waiting in a berth,
dropping off and resting are planned stops. A second without an observation ends the stall,
because nothing is known about it. A taxi that was told to leave its berth and cannot is
kept apart as ``berth_exit``.

Levels are operational definitions, not proof of a circular wait:
  suspected  standing for at least ``stall_s``, longer than one signal cycle
  confirmed  standing for at least ``deadlock_s`` and still standing at the last observation
A long stall that dissolved, or that SUMO ended by a forced move, stays ``suspected``.
"""

from . import fleet as F

STALL_S = 180
DEADLOCK_S = 600
STILL_MPS = 0.1


def level(duration_s, still_open, deadlock_s=DEADLOCK_S):
    return "confirmed" if still_open and duration_s >= deadlock_s else "suspected"


def located(motion, teleported=False):
    """SUMO names no lane for a car parked off the road, but its edge is still observed."""
    if motion.lane:
        return True
    return bool(motion.edge and motion.stopped and motion.parked and not teleported)


class TaxiStalls:
    """``episodes`` holds every stall of at least limit_s, updated while it lasts."""

    def __init__(self, limit_s=STALL_S, step_s=1):
        self.limit_s = limit_s
        self.step_s = step_s
        self.episodes = []
        self._open = {}
        self._time = None

    @staticmethod
    def kind(motion, taxi, teleported=False):
        if taxi is None or not located(motion, teleported) or not 0 <= motion.speed < STILL_MPS:
            return None
        if motion.stopped or motion.parked:
            return "berth_exit" if taxi.state == F.LEAVING else None
        return "road"

    def observe(self, obs, taxis):
        t = obs.time
        if self._time is not None and t - self._time > 1.5 * self.step_s:
            for name in list(self._open):
                self._close(name, "missing")
        self._time = t
        for name in list(self._open):
            if name in obs.teleported:
                self._close(name, "teleport")
            elif name not in obs.taxis:
                self._close(name, "missing")
        for name, motion in obs.taxis.items():
            taxi = taxis.get(name)
            teleported = name in obs.teleported
            kind = self.kind(motion, taxi, teleported)
            row = self._open.get(name)
            if row is not None and row["kind"] != kind:
                planned = motion.stopped or motion.parked
                known = located(motion, teleported)
                self._close(
                    name,
                    "missing" if not known else "planned_stop" if planned else "moved",
                )
                row = None
            if kind is None:
                continue
            if row is None:
                # The state after a step describes the step that led to it.
                row = self._open[name] = dict(
                    taxi_id=name,
                    request_id=taxi.request,
                    trip_no=getattr(taxi, "trip_no", None),
                    zone=taxi.zone,
                    state=taxi.state,
                    kind=kind,
                    edge=motion.edge,
                    lane=motion.lane,
                    pos=round(motion.pos, 2),
                    start_s=t - self.step_s,
                    last_s=t,
                    duration_s=0,
                    ended_by=None,
                )
            before = row["duration_s"]
            row["last_s"] = t
            row["duration_s"] = t - row["start_s"]
            if before < self.limit_s <= row["duration_s"]:
                self.episodes.append(row)

    def _close(self, name, reason):
        self._open.pop(name)["ended_by"] = reason

    def current(self):
        return sum(row["duration_s"] >= self.limit_s for row in self._open.values())

    def result(self, deadlock_s=DEADLOCK_S):
        return [
            dict(row, level=level(row["duration_s"], row["ended_by"] is None, deadlock_s))
            for row in self.episodes
        ]


class Monitor:
    """Hook of live.drive, called once per second after the controller has acted.

    Intervals start at ``int(t // interval_s) * interval_s``, like the curb intervals in
    metrics.json. The first one therefore has one second less and the last one is short.
    """

    def __init__(self, experiment, settings):
        self.stall_s = experiment.get("stall_s", STALL_S)
        self.deadlock_s = experiment.get("deadlock_s", DEADLOCK_S)
        self.step_s = settings["step_s"]
        self.width = settings["interval_s"]
        self.stalls = TaxiStalls(self.stall_s, self.step_s)
        self.rows = []
        self.gaps = []
        self.first = self.last = None

    def _row(self, t):
        start = int(t // self.width) * self.width
        if not self.rows or self.rows[-1]["start_s"] != start:
            self.rows.append(
                dict(
                    start_s=start,
                    samples=0,
                    states={},
                    on_road=0,
                    halted=0,
                    speed=0.0,
                    missing=0,
                    waiting_max=0,
                    stalled_max=0,
                    released=0,
                    boarded=0,
                    dropped=0,
                )
            )
        return self.rows[-1]

    def observe(self, obs, controller):
        t, fleet = obs.time, controller.fleet
        if self.last is not None and t - self.last > 1.5 * self.step_s:
            self.gaps.append([self.last, t])
        self.first = t if self.first is None else self.first
        self.last = t
        self.stalls.observe(obs, fleet.taxis)
        row = self._row(t)
        row["samples"] += 1
        for name, taxi in fleet.taxis.items():
            row["states"][taxi.state] = row["states"].get(taxi.state, 0) + 1
            if not taxi.entered:
                continue
            motion = obs.taxis.get(name)
            if motion is None or not located(motion, name in obs.teleported):
                row["missing"] += 1
            elif not motion.parked:
                row["on_road"] += 1
                row["speed"] += max(0.0, motion.speed)
                row["halted"] += motion.speed < STILL_MPS
        released = fleet.queue[: fleet.released]
        waiting = sum(r.status in ("waiting", "assigned") for r in released)
        row["waiting_max"] = max(row["waiting_max"], waiting)
        row["stalled_max"] = max(row["stalled_max"], self.stalls.current())
        row.update(
            released=fleet.released,
            boarded=len(fleet.boardings),
            dropped=sum(r.status == "dropped" for r in released),
        )

    def result(self):
        intervals = []
        for row in self.rows:
            n, road = row["samples"], row["on_road"]
            intervals.append(
                dict(
                    start_s=row["start_s"],
                    samples=n,
                    taxi_states_mean={k: round(v / n, 3) for k, v in sorted(row["states"].items())},
                    taxis_on_road_mean=round(road / n, 3),
                    taxis_halted_mean=round(row["halted"] / n, 3),
                    taxi_speed_kmh=round(3.6 * row["speed"] / road, 2) if road else None,
                    taxi_missing_samples=row["missing"],
                    requests_waiting_max=row["waiting_max"],
                    taxis_stalled_max=row["stalled_max"],
                    released_total=row["released"],
                    boarded_total=row["boarded"],
                    dropped_total=row["dropped"],
                )
            )
        return dict(
            definition=dict(
                still_mps=STILL_MPS,
                suspected_s=self.stall_s,
                confirmed_s=self.deadlock_s,
                note=(
                    "승하차·대기 등 계획 정차와 관측 누락을 제외한 연속 정지. 의심은 기준 시간 이상 정지, "
                    "confirmed는 종료 시 장기 정지(교착 의심), 곧 장기 기준 이상 정지한 채 마지막 관측까지 "
                    "풀리지 않은 경우의 운영상 정의이며 순환 대기를 증명한 것은 아님.berth_exit는 출차 지시 뒤 승차대를 벗어나지 못한 정지."
                ),
            ),
            begin_s=self.first,
            end_s=self.last,
            interval_s=self.width,
            time_gaps=self.gaps,
            stalls=self.stalls.result(self.deadlock_s),
            intervals=intervals,
        )
