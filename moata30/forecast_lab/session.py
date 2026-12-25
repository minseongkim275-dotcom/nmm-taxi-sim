"""TraCI 세션. 기존 SumoSession에 칸별 정차, 여러 하차, 진입로 검지선을 더한다."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import time

from ..live_session import LONG_STOP_S, SumoSession, sumo_command
from . import registry
from .detectors import PassageBook

ADDITIONAL = ("vehicles.add.xml", "lab.add.xml", "traffic.add.xml")
SETTLE_S = 120
STAND_S = 600


class NoFcd:
    """The lab keeps no trajectories by default."""

    begin = end = -1

    def wants(self, t):
        return False


class LabSession(SumoSession):
    def __init__(self, sim, constants, error, taxis, edges, zones):
        super().__init__(sim, constants, error, taxis, edges, zones, NoFcd(), taxis_only=True)
        self.passages = PassageBook(registry.ENTRANCES)
        self.loops = registry.loops()
        self.watched = set()
        self.raw_offset = [None, None]  # 감지 시각 − 스텝 시각의 최소·최대
        self.touching, self.waiting, self.settled = set(), [], []
        for name in self.loops:
            sim.inductionloop.subscribe(name, (constants.LAST_STEP_VEHICLE_DATA,))

    def step(self):
        obs = self._contacts(super().step())
        self._passages(obs)
        return obs

    def _contacts(self, obs):
        t, found = obs.time, obs.collisions
        if self.touching and not found:
            found = [(c.collider, c.victim) for c in self.sim.simulation.getCollisions()]
        now = {tuple(sorted(p)) for p in found}
        self.waiting += [(t, pair) for pair in sorted(self.touching - now)]
        self.touching = now
        while self.waiting and self.waiting[0][0] + SETTLE_S <= t:
            ended, pair = self.waiting.pop(0)
            if not any(self._stood(v) >= SETTLE_S for v in pair):
                self.settled.append([*pair, ended])
        obs.collisions = found
        return obs

    def _stood(self, name):
        try:
            return self.sim.vehicle.getWaitingTime(name)
        except self.error:
            return 0

    def standing(self):
        return sum(self._stood(v) > STAND_S for v in self.sim.vehicle.getIDList() if v not in self.names)

    def _passages(self, obs):
        t, book = obs.time, self.passages
        hits = []
        for name, values in self.sim.inductionloop.getAllSubscriptionResults().items():
            loop = self.loops[name]
            for vehicle, _, entered, _, _ in values[self.tc.LAST_STEP_VEHICLE_DATA]:
                if entered > t - 1 - 1e-6:  # 여러 스텝 걸친 보고는 처음 한 번만
                    hits.append((entered, loop["side"] == "out", loop["entrance_id"], vehicle))
                    low, high = self.raw_offset
                    gap = entered - t
                    self.raw_offset = [gap if low is None else min(low, gap), gap if high is None else max(high, gap)]
        for entered, out, entrance, vehicle in sorted(hits):
            book.hit(entrance, "out" if out else "in", vehicle, entered)
        for vehicle in obs.teleported:
            book.gone(vehicle, t, "TELEPORT")
        for vehicle in obs.arrived:
            book.gone(vehicle, t, "DIVERTED")
        inside = book.vehicles()
        for vehicle in inside:
            row = self.vehicles.get(vehicle)
            if row is not None:
                book.seen(vehicle, row.get(self.tc.VAR_ROAD_ID, ""), t)
        for vehicle in inside - self.watched - self.names:
            try:
                self.sim.vehicle.subscribe(vehicle, (self.tc.VAR_ROAD_ID,))
            except self.error:
                continue
            self.watched.add(vehicle)
        for vehicle in self.watched - book.vehicles():
            self.watched.discard(vehicle)
            try:
                self.sim.vehicle.unsubscribe(vehicle)
            except self.error:
                pass

    # 명령 -------------------------------------------------------------------

    def _place(self, name, stops):
        car = self.sim.vehicle
        for kind, target in stops:
            if kind == "park":
                car.setParkingAreaStop(name, target, duration=LONG_STOP_S)
            else:
                car.setStop(
                    name, target["edge"], pos=target["pos"], laneIndex=target["lane"], duration=LONG_STOP_S,
                    flags=self.tc.STOP_PARKING,
                )  # fmt: skip

    def insert(self, name, route, stops):
        self.serial += 1
        with self._command():
            self.sim.route.add(f"live_{self.serial}", route)
            self.sim.vehicle.add(name, f"live_{self.serial}", typeID="taxi", depart="now", departLane="best")
        try:
            with self._command():
                self._place(name, stops)
        except Exception:
            self.withdraw(name)
            raise

    def go(self, name, route, stops, parked):
        with self._command():
            self._clear(name, int(parked))
            self.sim.vehicle.setRoute(name, route)
            self._place(name, stops)
            if parked:
                self.sim.vehicle.resume(name)

    def parked_at(self, name):
        try:
            stops = self.sim.vehicle.getStops(name, 1)
        except self.error:
            return None
        return (stops[0].stoppingPlaceID or None) if stops else None

    def lane_speed(self, lane, speed):
        if speed is None:
            speed = self.normal_speed.pop(lane)
        else:
            self.normal_speed = getattr(self, "normal_speed", {})
            self.normal_speed.setdefault(lane, self.sim.lane.getMaxSpeed(lane))
        self.sim.lane.setMaxSpeed(lane, speed)


def command(net, routes, seed, end_s, port, verify=False, blocker_s=-1, reroute_s=300):
    """The verified command line of the existing runs with the lab's own files."""
    line = sumo_command(net, seed, 1, end_s, port, dict(teleport_s=-1))
    for flag in ("--fcd-output", "--device.fcd.period", "--fcd-output.attributes"):
        k = line.index(flag)
        del line[k : k + 2]

    def put(flag, value):
        line[line.index(flag) + 1] = value

    put("--additional-files", ",".join(ADDITIONAL))
    put("--route-files", str(routes))
    put("--tripinfo-output", "trips.xml.gz")
    put("--stop-output", "stops.xml.gz")
    line += ["--ignore-junction-blocker", str(blocker_s), "--device.rerouting.period", str(reroute_s)]
    if verify:
        line += ["--vehroute-output", "vehroutes.xml.gz", "--vehroute-output.exit-times", "true",
                 "--vehroute-output.write-unfinished", "true"]  # fmt: skip
    return line


@contextmanager
def open_session(folder, net, routes, seed, end_s, taxis, edges, verify=False, blocker_s=-1, reroute_s=300):
    """One SUMO process in the run folder. Only this process is ever stopped."""
    import traci
    from sumolib.miscutils import getFreeSocketPort

    port = getFreeSocketPort()
    if not port:
        raise ConnectionError("사용 가능한 TraCI 포트가 없습니다.")
    log = Path(folder) / "sumo.log"
    error = traci.exceptions
    with log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen(
            command(net, routes, seed, end_s, port, verify, blocker_s, reroute_s), stdout=output, stderr=subprocess.STDOUT, cwd=folder
        )
        try:
            try:
                with open(os.devnull, "w") as quiet, _stdout(quiet):
                    sim = traci.connect(port, host="127.0.0.1", proc=process, numRetries=900, waitBetweenRetries=0.2)
            except (error.FatalTraCIError, error.TraCIException) as problem:
                raise ConnectionError(f"SUMO 시작 실패 {problem} {_tail(log)}") from problem
            yield LabSession(sim, traci.constants, error.TraCIException, taxis, edges, list(registry.ZONES))
            sim.close()
            if process.returncode:
                raise RuntimeError(f"SUMO 종료 코드 {process.returncode} {_tail(log)}")
        except (error.FatalTraCIError, error.TraCIException) as problem:
            time.sleep(0.2)
            raise RuntimeError(f"SUMO 연결 중단 {problem} {_tail(log)}") from problem
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()


@contextmanager
def _stdout(target):
    import contextlib

    with contextlib.redirect_stdout(target):
        yield


def _tail(path):
    return path.read_text(encoding="utf-8", errors="replace")[-800:]
