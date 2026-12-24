"""TraCI adapter: one SUMO process, batched subscriptions and a bounded FCD file."""

from contextlib import contextmanager
import gzip
import math
from pathlib import Path
import subprocess
import sys
from xml.sax.saxutils import quoteattr

from .live_control import CommandError, Motion, Observation

LONG_STOP_S = 1000000.5  # the controller ends every stop itself


def sumo_command(net_path, seed, step_s, end_s, port, experiment=None):
    # Keep the historical replay settings unless a testbed run explicitly opts in.
    teleport_s = 300 if experiment is None else experiment["teleport_s"]
    if teleport_s not in (-1, 300):
        raise ValueError("강제이동 비교는 -1 또는 300초만 지원합니다.")
    monitor = [] if experiment is None else [
        "--fcd-output", "traffic-samples.xml.gz",
        "--device.fcd.period", "60",
        "--fcd-output.attributes", "id,lane,pos,speed",
    ]
    return [
        str(Path(sys.executable).parent / "sumo"),
        "--net-file", str(net_path),
        "--additional-files", "vehicles.add.xml,zones.add.xml,traffic.add.xml",
        "--route-files", "routes.rou.xml",
        "--begin", "0",
        "--end", str(end_s),
        "--step-length", str(step_s),
        "--seed", str(seed),
        "--time-to-teleport", str(teleport_s),
        *monitor,
        "--collision.action", "warn",
        "--collision.check-junctions", "true",
        "--collision-output", "collisions.xml",
        "--stop-output", "stops.xml",
        "--stop-output.write-unfinished", "true",
        "--tripinfo-output", "trips.xml",
        "--tripinfo-output.write-unfinished", "true",
        "--statistic-output", "statistics.xml",
        "--no-step-log", "true",
        "--xml-validation", "never",
        "--remote-port", str(port),
    ]  # fmt: skip


class FcdWriter:
    """SUMO's FCD layout for [begin, end] only, compressed as it is written.

    SUMO 1.27 has device.fcd.begin but no matching end option. Recording from the
    subscriptions ends exactly on time and uses the same clock as events.jsonl.
    Taxis carry two extra attributes: state (see fleet.py) and trip.
    """

    def __init__(self, path, begin, end):
        self.begin, self.end = begin, end
        self.steps = self.samples = self.off_network = 0
        self.first = self.last = None
        self._file = gzip.open(path, "wt", encoding="utf-8", compresslevel=4)
        self._file.write('<?xml version="1.0" encoding="UTF-8"?>\n<fcd-export>\n')

    def wants(self, t):
        return self.begin <= t <= self.end

    def write(self, t, rows):
        """rows: (id, type, lane, pos, speed, x, y, angle, parked, extra dict)."""
        if not self.wants(t):
            return
        lines = [f'<timestep time="{t:.2f}">']
        for name, kind, lane, pos, speed, x, y, angle, parked, extra in rows:
            values = (pos, speed, x, y, angle)
            # Teleporting cars have no lane; the replay must see a gap, not a guess.
            if not lane or any(not math.isfinite(v) or v < -1e8 for v in values):
                self.off_network += 1
                continue
            more = "".join(f" {k}={quoteattr(str(v))}" for k, v in extra.items())
            if parked:
                more += ' parked="1"'
            lines.append(
                f'<vehicle id={quoteattr(name)} x="{x:.2f}" y="{y:.2f}" angle="{angle:.2f}" '
                f'type="{kind}" speed="{speed:.2f}" pos="{pos:.2f}" lane={quoteattr(lane)}{more}/>'
            )
            self.samples += 1
        lines.append("</timestep>\n")
        self._file.write("\n".join(lines))
        self.steps += 1
        self.first = t if self.first is None else self.first
        self.last = t

    def close(self):
        if not self._file.closed:
            self._file.write("</fcd-export>\n")
            self._file.close()

    def summary(self):
        return dict(
            begin_s=self.first,
            end_s=self.last,
            requested=[self.begin, self.end],
            steps=self.steps,
            samples=self.samples,
            off_network_samples=self.off_network,
        )


class SumoSession:
    def __init__(self, sim, constants, error, taxis, edges, zones, fcd, *, taxis_only=False):
        self.sim = sim
        self.tc = tc = constants
        self.error = error
        self.names = set(taxis)
        self.fcd = fcd
        self.taxis_only = taxis_only
        self.serial = 0
        self.followed = set()
        self.running = None
        self._parked_lanes = {}  # taxi -> (pose key, confirmed lane or "")
        self._released = set()  # stop list changed since the last observation
        self.pose = (
            tc.VAR_LANE_ID,
            tc.VAR_LANEPOSITION,
            tc.VAR_SPEED,
            tc.VAR_POSITION,
            tc.VAR_ANGLE,
            tc.VAR_STOPSTATE,
        )
        for edge in edges:
            sim.edge.subscribe(edge, (tc.LAST_STEP_MEAN_SPEED, tc.LAST_STEP_VEHICLE_NUMBER))
        for zone in zones:
            sim.lanearea.subscribe(
                zone,
                (
                    tc.LAST_STEP_VEHICLE_ID_LIST,
                    tc.LAST_STEP_VEHICLE_HALTING_NUMBER,
                    tc.JAM_LENGTH_METERS,
                ),
            )
        sim.simulation.subscribe(
            (
                tc.VAR_TIME,
                tc.VAR_DEPARTED_VEHICLES_IDS,
                tc.VAR_ARRIVED_VEHICLES_IDS,
                tc.VAR_TELEPORT_STARTING_VEHICLES_IDS,
                tc.VAR_TELEPORT_ENDING_VEHICLES_IDS,
                tc.VAR_COLLIDING_VEHICLES_NUMBER,
                tc.VAR_EMERGENCYSTOPPING_VEHICLES_IDS,
            )
        )

    def _follow(self, name):
        """Taxis are observed for the whole run, other cars only inside the FCD window."""
        tc = self.tc
        if name in self.followed:
            return
        try:
            if name in self.names:
                self.sim.vehicle.subscribe(name, (*self.pose, tc.VAR_ROAD_ID, tc.VAR_DISTANCE))
            else:
                self.sim.vehicle.subscribe(name, self.pose, end=float(self.fcd.end + 1))
        except self.error:
            return  # it departed and arrived within this step
        self.followed.add(name)

    def step(self):
        tc = self.tc
        self.sim.simulationStep()
        self._released.clear()
        state = self.sim.simulation.getSubscriptionResults()
        t = state[tc.VAR_TIME]
        t = int(t) if t == int(t) else t
        departed = state[tc.VAR_DEPARTED_VEHICLES_IDS]
        arrived = state[tc.VAR_ARRIVED_VEHICLES_IDS]
        self.followed.difference_update(arrived)
        recording = not self.taxis_only and self.fcd.wants(t)
        for name in departed:
            if recording or name in self.names:
                self._follow(name)
        if recording:
            fresh = self.fcd.steps == 0
            for name in (
                self.sim.vehicle.getIDList() if fresh else state[tc.VAR_TELEPORT_ENDING_VEHICLES_IDS]
            ):
                self._follow(name)
        collisions = ()
        if state[tc.VAR_COLLIDING_VEHICLES_NUMBER]:
            collisions = [(c.collider, c.victim) for c in self.sim.simulation.getCollisions()]
        self.vehicles = self.sim.vehicle.getAllSubscriptionResults()
        taxis = {}
        for name in self.names & self.vehicles.keys():
            v = self.vehicles[name]
            stop = v[tc.VAR_STOPSTATE]
            taxis[name] = Motion(
                v[tc.VAR_ROAD_ID],
                v[tc.VAR_LANE_ID],
                v[tc.VAR_LANEPOSITION],
                v[tc.VAR_SPEED],
                v[tc.VAR_DISTANCE],
                bool(stop & 1),
                bool(stop & 2),
            )
        edges = {
            k: (v[tc.LAST_STEP_MEAN_SPEED], v[tc.LAST_STEP_VEHICLE_NUMBER])
            for k, v in self.sim.edge.getAllSubscriptionResults().items()
        }
        zones = {
            k: (
                v[tc.LAST_STEP_VEHICLE_ID_LIST],
                v[tc.LAST_STEP_VEHICLE_HALTING_NUMBER],
                v[tc.JAM_LENGTH_METERS],
            )
            for k, v in self.sim.lanearea.getAllSubscriptionResults().items()
        }
        return Observation(
            t,
            taxis,
            departed=departed,
            arrived=arrived,
            teleported=state[tc.VAR_TELEPORT_STARTING_VEHICLES_IDS],
            collisions=collisions,
            emergency=state[tc.VAR_EMERGENCYSTOPPING_VEHICLES_IDS],
            edges=edges,
            zones=zones,
        )

    def _parked_lane(self, name, road):
        """Lane of the stop the taxi stands at, or "" when SUMO does not confirm it."""
        try:
            stops = self.sim.vehicle.getStops(name)
        except self.error:
            return ""
        # A stopped vehicle's current stop is always the first one.
        if not stops or not stops[0].stopFlags & self.tc.STOP_PARKING:
            return ""
        lane = stops[0].lane
        edge, _, index = lane.rpartition("_")
        return lane if edge and edge == road and index.isdigit() else ""

    def _lane(self, name, v, seen):
        """SUMO reports no lane while a car is parked off the road (testbed runs only)."""
        tc = self.tc
        lane, stop = v[tc.VAR_LANE_ID], v[tc.VAR_STOPSTATE]
        if lane or not self.taxis_only or name not in self.names or stop & 3 != 3:
            return lane
        road = v[tc.VAR_ROAD_ID]
        key = (road, v[tc.VAR_LANEPOSITION], tuple(v[tc.VAR_POSITION]), stop)
        known = self._parked_lanes.get(name)
        if known is None or known[0] != key:
            if name in self._released:
                return lane  # the first stop is already the next one, not this one
            known = (key, self._parked_lane(name, road))
        seen[name] = known
        return known[1]

    def record(self, t, fleet):
        """Call after the controller step, so FCD states agree with same-time events."""
        if not self.fcd.wants(t):
            return
        tc = self.tc
        seen = {}  # only taxis still parked in this step stay cached

        def rows():
            for name, v in self.vehicles.items():
                taxi = fleet.taxis.get(name)
                extra = dict(state=taxi.state, trip=taxi.trip_no) if taxi else {}
                yield (
                    name,
                    "taxi" if taxi else "background",
                    self._lane(name, v, seen),
                    v[tc.VAR_LANEPOSITION],
                    v[tc.VAR_SPEED],
                    *v[tc.VAR_POSITION],
                    v[tc.VAR_ANGLE],
                    v[tc.VAR_STOPSTATE] & 2,
                    extra,
                )

        self.fcd.write(t, rows())
        self._parked_lanes = seen

    # Vehicle commands. A TraCI error leaves the connection usable.

    @contextmanager
    def _command(self):
        try:
            yield
        except self.error as error:
            raise CommandError(str(error)) from error

    def _stops(self, name, zone, target):
        car = self.sim.vehicle
        car.setParkingAreaStop(name, zone, duration=LONG_STOP_S)
        car.setStop(
            name,
            target["edge"],
            pos=target["pos"],
            laneIndex=target["lane"],
            duration=LONG_STOP_S,
            flags=self.tc.STOP_PARKING,
        )

    def _clear(self, name, first):
        for i in range(len(self.sim.vehicle.getStops(name)) - 1, first - 1, -1):
            self.sim.vehicle.replaceStop(name, i, "")

    def insert(self, name, route, zone, target):
        self.serial += 1
        with self._command():
            self.sim.route.add(f"live_{self.serial}", route)
            self.sim.vehicle.add(
                name, f"live_{self.serial}", typeID="taxi", depart="now", departLane="best"
            )
        try:
            with self._command():
                self._stops(name, zone, target)
        except CommandError:
            self.withdraw(name)
            raise

    def withdraw(self, name):
        with self._command():
            self.sim.vehicle.remove(name)
        self.followed.discard(name)

    def redirect(self, name, route, zone, target, parked):
        self._released.add(name)
        with self._command():
            self._clear(name, int(parked))
            self.sim.vehicle.setRoute(name, route)
            self._stops(name, zone, target)
            if parked:
                self.sim.vehicle.resume(name)

    def detour(self, name, route, target):
        """Change the route of a moving taxi between here and the same destination."""

        def stop():
            self.sim.vehicle.setStop(
                name,
                target["edge"],
                pos=target["pos"],
                laneIndex=target["lane"],
                duration=LONG_STOP_S,
                flags=self.tc.STOP_PARKING,
            )

        with self._command():
            self._clear(name, 0)
            try:
                self.sim.vehicle.setRoute(name, route)
            except self.error:
                # SUMO kept the old route. Without its stop the passenger would be lost.
                stop()
                raise
            stop()

    def send_back(self, name, route, pos, lane, parked):
        self._released.add(name)
        with self._command():
            self._clear(name, int(parked))
            self.sim.vehicle.setRoute(name, route)
            self.sim.vehicle.setStop(
                name,
                route[-1],
                pos=pos,
                laneIndex=lane,
                duration=LONG_STOP_S,
                flags=self.tc.STOP_PARKING,
            )
            if parked:
                self.sim.vehicle.resume(name)

    def resume(self, name):
        self._released.add(name)
        with self._command():
            self.sim.vehicle.resume(name)


@contextmanager
def open_session(folder, net_path, seed, step_s, end_s, taxis, edges, zones, fcd, experiment=None):
    """Start SUMO in the run folder and always leave no process behind."""
    import traci
    from sumolib.miscutils import getFreeSocketPort

    port = getFreeSocketPort()
    if not port:
        raise RuntimeError("사용 가능한 TraCI 포트가 없습니다.")
    log = folder / "sumo.log"
    with log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen(
            sumo_command(net_path, seed, step_s, end_s, port, experiment),
            stdout=output,
            stderr=subprocess.STDOUT,
            cwd=folder,
        )
        try:
            # Loading the 30 km network can take minutes; a dead process ends this early.
            sim = traci.connect(port, host="127.0.0.1", proc=process, numRetries=900)
            yield SumoSession(
                sim, traci.constants, traci.exceptions.TraCIException, taxis, edges, zones, fcd,
                taxis_only=experiment is not None,
            )
            sim.close()
            if process.returncode:
                raise RuntimeError(f"SUMO 종료 코드 {process.returncode}")
        except (traci.exceptions.FatalTraCIError, traci.exceptions.TraCIException) as error:
            output.flush()
            tail = log.read_text(encoding="utf-8", errors="replace")[-1500:]
            raise RuntimeError(f"SUMO 연결 중단 {error}\n{tail}") from error
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
