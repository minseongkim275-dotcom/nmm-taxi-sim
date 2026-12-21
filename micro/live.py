"""C+ curb assignment at request time using a private SUMO/TraCI session."""

import json
import time
import subprocess
from collections import defaultdict, deque
from dataclasses import asdict, dataclass
from statistics import fmean
from threading import Timer

from .demand import BERTHS, PARAMS, WALK_S

# Nominally four tandem spaces. Reserve one space worth of time for blocking
# and manoeuvres, without shrinking the physical stops. Units are seconds.
HEADWAY = PARAMS["board_s"] / (BERTHS - 1)
PEOPLE_PER_CAB = 2.0
FREE_SPEED = 13.89
APPROACH = {"N": ("fromE", 545), "S": ("fromW", 505)}


@dataclass(frozen=True)
class Snapshot:
    waiters: int = 0
    occupied: int = 0
    queued: int = 0
    approach_s: float = 0.0


def observe(sim, side, mode="live"):
    """Observe waiting people, occupied berths and stopped taxis outside berths."""
    from .run import STOPS

    if mode == "history":
        return Snapshot()
    lane, start, _ = STOPS[side]
    occupied = sim.busstop.getVehicleCount(side)
    # In particular, the S taxi lane continues past the curb to a traffic
    # light. Exclude all taxis after the start line, including boarded taxis.
    queued = 0
    if sim.lane.getLastStepHaltingNumber(lane) > 0:
        queued = sum(
            sim.vehicle.getLanePosition(veh) < start and sim.vehicle.getSpeed(veh) < 0.1
            for veh in sim.lane.getLastStepVehicleIDs(lane)
        )
    delay = 0.0
    if mode == "live":
        approach, metres = APPROACH[side]
        # Through lanes supply a slowdown signal distinct from the taxi queue.
        speed = fmean(sim.lane.getLastStepMeanSpeed(approach + suffix) for suffix in ("_2", "_3"))
        delay = min(60, max(0, metres / max(0.1, speed) - metres / FREE_SPEED))
    return Snapshot(sim.busstop.getPersonCount(side), occupied, queued, delay)


def cost(side, workload_s, delay):
    # Serve the traveller after both the walk and the existing workload.
    # Penalize an additional workload for crowding. This is a ranking score,
    # not a forecast of the actual time until departure.
    return max(WALK_S[side], workload_s) + workload_s + delay


class Controller:
    def __init__(self):
        self.pending = {side: deque() for side in WALK_S}

    def score(self, t, side, state):
        pending = self.pending[side]
        while pending and pending[0] <= t:
            pending.popleft()
        # Waiting passengers and taxis can represent the same pickup. Use
        # the larger workload. Count occupied spaces at half service time.
        waiting = max(state.waiters / PEOPLE_PER_CAB, state.queued)
        work = HEADWAY * (len(pending) + waiting + state.occupied / 2)
        return {
            **asdict(state),
            "pending": len(pending),
            "work_s": work,
            "score_s": cost(side, work, state.approach_s),
        }

    def choose(self, t, preferred, states):
        costs = {s: self.score(t, s, states[s]) for s in WALK_S}

        def pick(metric):
            return min(costs, key=lambda s: (metric(s, costs[s]), s != preferred, s))

        side = pick(lambda s, r: r["score_s"])
        # One-step diagnostics. The assignment history stays fixed in these
        # comparisons; they are not independent policy simulations.
        no_road = pick(lambda s, r: cost(s, r["work_s"], 0))
        no_queue = pick(lambda s, r: cost(s, r["pending"] * HEADWAY, r["approach_s"]))
        self.pending[side].append(t + WALK_S[side])
        return {
            "side": side,
            "time": t,
            "without_road": no_road,
            "without_queue": no_queue,
            **costs,
        }


def interact(sim, groups, end, adaptive, trigger_flag):
    """Fixed pool membership and demand times. A side is locked at first request.

    The allocator sees only the preference of the first party, current readings
    and strictly prior assignments. Later members follow the same walk. The
    original taxi release rule is applied when the last pooled party arrives.
    """
    from .run import STOPS, taxi_departure, taxi_dwell

    requests = defaultdict(list)
    for group in groups:
        for index, t in enumerate(group["departures"]):
            requests[t].append((group, index))
    control = Controller()
    decisions = []
    for t, entries in sorted(requests.items()):
        if t >= end:
            break
        if t > 0:
            sim.simulationStep(float(t))
        states = None
        for group, index in entries:
            if index == 0 and adaptive:
                if states is None:
                    states = {side: observe(sim, side, adaptive) for side in WALK_S}
                choice = control.choose(t, group["side"], states)
                decisions.append(dict(group=group["id"], preferred=group["side"], **choice))
                group["side"] = choice["side"]
                group["decision"] = choice
            side = group["side"]
            n = side == "N"
            line = "t" + str(group["id"])
            pid = f"p{group['id']}_{index}"
            _, a, b = STOPS[side]
            sim.person.add(pid, "toW", 290 + index, typeID="walker")
            sim.person.appendWalkingStage(
                pid, ["toW"] if n else ["toW", "fromW"], (a + b) / 2, speed=1.2, stopID=side
            )
            sim.person.appendDrivingStage(pid, "toW" if n else "toE", line)
            if index + 1 == len(group["departures"]):
                sim.vehicle.add(
                    line,
                    "E" if n else "W",
                    typeID="taxi",
                    depart=str(taxi_departure(group)),
                    departLane="1",
                    departSpeed="max",
                    line=line,
                    personCapacity=4,
                )
                sim.vehicle.setBusStop(line, side, taxi_dwell(group), flags=trigger_flag)
                sim.vehicle.setStopParameter(line, 0, "parking", "false")
                ids = " ".join(f"p{group['id']}_{j}" for j in range(index + 1))
                sim.vehicle.setStopParameter(line, 0, "expected", ids)
    sim.simulationStep(float(end))
    return decisions


def drive(args, folder, groups, end, adaptive):
    # Import only for dynamic runs; stored studies and tests are dependency-free.
    import traci
    from sumolib.miscutils import getFreeSocketPort

    port = getFreeSocketPort()
    if not port:
        raise RuntimeError("No free TraCI port")
    log = folder / "messages.log"
    with log.open("w") as output:
        process = subprocess.Popen(
            [*args, "--remote-port", str(port)], cwd=folder, stdout=output, stderr=output
        )
        timeout = Timer(180, process.kill)
        timeout.start()
        try:
            for attempt in range(80):
                if process.poll() is not None:
                    raise RuntimeError(log.read_text()[:1200])
                try:
                    sim = traci.connect(port, host="127.0.0.1", proc=process, numRetries=0)
                    break
                except traci.exceptions.FatalTraCIError:
                    if attempt == 79:
                        raise
                    time.sleep(0.1)
            try:
                decisions = interact(sim, groups, end, adaptive, traci.constants.STOP_TRIGGERED)
            finally:
                sim.close(wait=False)
            process.wait(timeout=15)
        finally:
            timeout.cancel()
            if process.poll() is None:
                process.kill()
                process.wait()
    if process.returncode or "Error:" in log.read_text():
        raise RuntimeError(log.read_text()[:1200])
    if adaptive and len(decisions) != sum(g["release"] < end for g in groups):
        raise RuntimeError("Incomplete decision history")
    (folder / "decisions.json").write_text(json.dumps(decisions, allow_nan=False) + "\n")
