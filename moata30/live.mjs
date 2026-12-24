// Replay model: decoded chunks, connected-lane interpolation, dispatch state and
// drawing. All positions are the projected XY (m) of the network SUMO executed.
import {indexRoads, screen} from "./view.mjs";

export const FORMAT = 1;
export const TAXI_STATES = {
  approach: {label: "승차장으로 이동", color: "#ffb74a"},
  curb: {label: "승차장 정차", color: "#ff7f73"},
  riding: {label: "승객 운송", color: "#43e0a3"},
  returning: {label: "공차 복귀·대기", color: "#74b8ff"},
  unknown: {label: "상태 기록 없음", color: "#eaf2f8"}
};
export const ZONE_COLORS = {A: "#ffd16b", B: "#5ce0c8", C: "#c4afff"};
const CAR = "#a9bfd0", INK = "#0b1822";

export function wallClock(seconds, origin = "21:30") {
  const [h, m] = origin.split(":").map(Number);
  const s = ((Math.floor(seconds + 1e-6) + h * 3600 + m * 60) % 86400 + 86400) % 86400;
  return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
    .map(n => String(n).padStart(2, "0")).join(":");
}

export function checkManifest(m) {
  if (m?.format !== FORMAT) throw Error("지원하지 않는 주행 기록 형식입니다.");
  const {window: w, chunks, files, curbs} = m;
  if (m.policy !== "live" || !m.net_sha256 || !m.run_id || !files?.roads || !files.lanes || !files.events ||
      !curbs || !Number.isFinite(w?.start) || !(w.end > w.start) || !chunks?.length)
    throw Error("주행 기록 목록이 완전하지 않습니다.");
  chunks.forEach((c, i) => {
    if (!c.file || !(c.end > c.start) || c.start !== (i ? chunks[i - 1].end : w.start) ||
        (i === chunks.length - 1 && c.end !== w.end)) throw Error("주행 기록의 시간 구간이 이어지지 않습니다.");
  });
  return m;
}

export function assertPart(manifest, part) {
  if (part.net_sha256 !== manifest.net_sha256 ||
      (part.run_id !== undefined && part.run_id !== manifest.run_id))
    throw Error("지도와 주행 기록의 버전이 다릅니다. 새로고침해 주세요.");
  return part;
}

// ---- Safety results --------------------------------------------------------
// The dispatcher sees contacts through TraCI. They are not SUMO's collision count.
export const INCIDENTS = {
  teleport: "SUMO 강제 이동", collision: "차량 접촉 감지(제어기)", emergency_stop: "비상 정지 감지(제어기)"
};

const amount = (value, unit = "건") =>
  Number.isFinite(value) ? value.toLocaleString("ko-KR") + unit : "기록 없음";
const withTaxi = (total, taxi, unit = "건") =>
  amount(total, unit) + (Number.isFinite(total) ? ` · 택시 ${amount(taxi, unit)}` : "");
const share = ({affected, denominator, ratio}) =>
  `${amount(denominator)} 중 ${amount(affected)}` + (Number.isFinite(ratio) ? `(${(ratio * 100).toFixed(1)}%)` : "");

// Display rows for manifest.safety. Recordings made before it existed only hold the
// dispatcher's counts, which are shown under that name and never as SUMO collisions.
export function safetyView({safety: s, metrics: m = {}}) {
  if (!s) return {
    rows: [
      ["SUMO 충돌", "기록 없음"], ["급제동", "기록 없음"], ["비상 정지(제어기 감지)", amount(m.emergency_stops)],
      ["강제 이동(제어기 감지)", withTaxi(m.teleports, m.taxi_teleports)],
      ["차량 접촉 감지(제어기)", withTaxi(m.collisions, m.taxi_collisions, "회")]
    ],
    shares: [], times: [],
    notes: ["SUMO 충돌과 급제동을 구분하기 전에 만든 재생 파일입니다. 웹 재생 파일을 다시 변환하면 원본 수치를 볼 수 있습니다."]
  };
  const w = s.window ?? {}, c = s.contacts ?? {}, trips = s.trips;
  const rows = [
    ["SUMO 충돌", withTaxi(s.collisions, s.taxi_collisions)],
    ["재생 구간의 SUMO 충돌", withTaxi(w.collisions, w.taxi_collisions)],
    ["급제동", amount(s.emergency_braking)],
    ["비상 정지", amount(s.emergency_stops)],
    ["강제 이동", withTaxi(s.teleports, s.taxi_teleports)],
    ["재생 구간의 강제 이동", withTaxi(w.teleports, w.taxi_teleports)],
    ["차량 접촉 감지(제어기)", withTaxi(c.total, c.taxi, "회")]
  ];
  const notes = [...(s.notes ?? [])], shares = [], times = [];
  if (Number.isFinite(c.total)) notes.unshift(
    "차량 접촉 감지는 떨어졌다 다시 닿은 차량 쌍을 다시 세므로 SUMO 충돌 건수와 다릅니다." +
    (Number.isFinite(c.repeated) ? ` 같은 쌍의 반복이 ${amount(c.repeated, "회")} 포함됩니다.` : ""));
  if (!trips) notes.push("강제 이동의 영향을 받은 운행을 구분할 기록이 없습니다.");
  else {
    const {before_boarding: before, on_trip: riding} = trips;
    shares.push(`탑승 전에 배정 택시가 강제 이동한 호출: ${share(before)}`,
      `승객이 탄 뒤 강제 이동한 운행: ${share(riding)}`);
    for (const [name, leg] of [["호출~탑승", before], ["탑승~하차", riding]])
      for (const [label, g] of [["있음", leg.with_teleport], ["없음", leg.without_teleport]])
        times.push({name: `${name} · ${label}`, completed: g.completed, unfinished: g.unfinished,
          median: g.median_s, p95: g.p95_s});
    notes.push("‘없음’은 해당 택시가 강제 이동하지 않았다는 뜻입니다. 다른 차량의 강제 이동이나 충돌이 준 영향까지 제외한 값은 아닙니다.");
    if (trips.complete === false) notes.push("강제 이동 기록이 SUMO 합계와 달라 ‘없음’에 영향받은 운행이 섞였을 수 있습니다.");
    if (trips.complete == null) notes.push("SUMO 강제 이동 합계가 없어 운행 구분이 빠짐없는지 확인하지 못했습니다.");
  }
  return {rows, shares, times, notes};
}

// ---- Lane geometry ---------------------------------------------------------
export function createLanes({lanes, links = [], names = [], junctions = []}) {
  const rows = lanes.map(([edge, internal, width, length, flat, order = 0]) => {
    const n = flat.length / 2, along = new Float64Array(n);
    for (let i = 1; i < n; i++)
      along[i] = along[i - 1] + Math.hypot(flat[2 * i] - flat[2 * i - 2], flat[2 * i + 1] - flat[2 * i - 1]);
    return {edge, internal: !!internal, width, length, flat, order, along};
  });
  const routes = new Map(links.map(steps => [steps[0] + ">" + steps.at(-1), steps]));
  return {rows, routes, names, junctions};
}

export function pointOn(lane, position) {
  const {flat, along, length} = lane, last = along.length - 1;
  const d = length > 0 ? Math.max(0, Math.min(1, position / length)) * along[last] : 0;
  let lo = 0, hi = last;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (along[mid] <= d) lo = mid; else hi = mid;
  }
  const span = along[hi] - along[lo], f = span ? (d - along[lo]) / span : 0;
  const x = flat[2 * lo], y = flat[2 * lo + 1], dx = flat[2 * hi] - x, dy = flat[2 * hi + 1] - y;
  return {x: x + dx * f, y: y + dy * f, angle: Math.atan2(dy, dx)};
}

// Turn two samples into travelled lane pieces. Returns null without a recorded link.
export function lanePath(net, a, from, b, to) {
  const steps = a === b ? [a] : net.routes.get(a + ">" + b);
  if (!steps) return null;
  const pieces = [], jumps = [];
  let entry = from, total = 0;
  for (let i = 0; i < steps.length; i++) {
    const lane = net.rows[steps[i]], next = net.rows[steps[i + 1]];
    if (next && next.edge === lane.edge) {
      const p = pointOn(lane, entry);
      entry = Math.min(entry, next.length);
      const q = pointOn(next, entry);
      jumps.push({at: total, dx: q.x - p.x, dy: q.y - p.y});
      continue;
    }
    const end = Math.max(entry, next ? lane.length : to);
    pieces.push({lane, from: entry, at: total, size: end - entry});
    total += end - entry;
    entry = 0;
  }
  return {pieces, jumps, total};
}

function locate(path, distance) {
  let i = path.pieces.length - 1;
  while (i > 0 && path.pieces[i].at > distance) i--;
  const piece = path.pieces[i];
  return pointOn(piece.lane, piece.from + Math.min(piece.size, distance - piece.at));
}

// Speeds are honoured at both samples, but motion never reverses or overshoots.
export function progress(total, v0, v1, dt, u) {
  if (!(total > 0)) return 0;
  const m0 = Math.min(Math.max(0, v0) * dt, 3 * total), m1 = Math.min(Math.max(0, v1) * dt, 3 * total);
  const u2 = u * u, u3 = u2 * u;
  const s = (u3 - 2 * u2 + u) * m0 + (3 * u2 - 2 * u3) * total + (u3 - u2) * m1;
  return Math.max(0, Math.min(total, s));
}

const smooth = u => u * u * (3 - 2 * u);

// ---- Chunks ----------------------------------------------------------------
export function decodeChunk(raw) {
  const vehicles = raw.vehicles.map(([id, taxi, segments]) => ({
    id, taxi: !!taxi,
    segments: segments.map(([ticks, lane, pos, speed, side]) => {
      let tick = 0;
      return {
        time: Float64Array.from(ticks, d => raw.start + (tick += d) / 100),
        lane, side,
        pos: Float64Array.from(pos, v => v / 100),
        speed: Float32Array.from(speed, v => v / 10),
        cursor: 0, paths: new Map()
      };
    })
  }));
  return {start: raw.start, end: raw.end, vehicles};
}

export function segmentAt(vehicle, t) {
  for (const s of vehicle.segments)
    if (t >= s.time[0] && t <= s.time[s.time.length - 1]) return s;
  return null; // Teleports, missing samples and lots off the network are not invented.
}

function interval(segment, t) {
  const {time} = segment;
  let i = segment.cursor;
  if (t < time[i] || t > time[i + 3]) {
    let hi = time.length - 1;
    i = 0;
    while (hi - i > 1) {
      const mid = (i + hi) >> 1;
      if (time[mid] <= t) i = mid; else hi = mid;
    }
  }
  while (i < time.length - 2 && t >= time[i + 1]) i++;
  segment.cursor = i;
  return i;
}

function pathOf(net, s, i) {
  if (!s.paths.has(i)) {
    if (s.paths.size > 6) s.paths.clear();
    s.paths.set(i, lanePath(net, s.lane[i], s.pos[i], s.lane[i + 1], s.pos[i + 1]));
  }
  return s.paths.get(i);
}

// FCD marks the front bumper. Trace the rear along the lanes actually driven.
function rearBefore(net, s, i, path, rest) {
  let first = path;
  for (let j = i - 1; j >= 0; j--) {
    const p = pathOf(net, s, j);
    if (!p) break;
    if (p.total >= rest) return locate(p, p.total - rest);
    first = p;
    rest -= p.total;
  }
  const piece = first.pieces[0], back = Math.min(rest, piece.from);
  const rear = pointOn(piece.lane, piece.from - back);
  rear.x -= Math.cos(rear.angle) * (rest - back);
  rear.y -= Math.sin(rear.angle) * (rest - back);
  return rear;
}

export function poseAt(net, vehicle, t, length = 5, detailed = true) {
  const s = segmentAt(vehicle, t);
  if (!s) return null;
  if (s.time.length === 1) {
    const p = pointOn(net.rows[s.lane[0]], s.pos[0] - length / 2);
    return {...p, speed: s.speed[0], parked: !!s.side?.[0]};
  }
  const i = interval(s, t), dt = s.time[i + 1] - s.time[i], u = (t - s.time[i]) / dt;
  const path = pathOf(net, s, i);
  if (!path) return null;
  const w = smooth(u), distance = progress(path.total, s.speed[i], s.speed[i + 1], dt, u);
  const speed = s.speed[i] + (s.speed[i + 1] - s.speed[i]) * u;
  // Spread an instantaneous SUMO lane change over the interval in which it occurred.
  const shift = (p, d) => {
    for (const jump of path.jumps) {
      const k = d < jump.at ? w : w - 1;
      p.x += jump.dx * k; p.y += jump.dy * k;
    }
    return p;
  };
  const front = shift(locate(path, distance), distance);
  let {x, y, angle} = front;
  if (detailed) {
    const d = distance - length;
    const rear = shift(d >= 0 ? locate(path, d) : rearBefore(net, s, i, path, -d), d);
    if (Math.hypot(x - rear.x, y - rear.y) > .5) angle = Math.atan2(y - rear.y, x - rear.x);
    x = (x + rear.x) / 2; y = (y + rear.y) / 2;
  }
  const a = s.side?.[i] ?? 0, b = s.side?.[i + 1] ?? 0, side = a + (b - a) * w;
  if (side) { x += Math.sin(front.angle) * side; y -= Math.cos(front.angle) * side; }
  return {x, y, angle, speed, parked: !!(a && b)};
}

// Holds a few chunks. Requests that a later seek made irrelevant can never land.
export class ChunkStore {
  constructor(list, load, {limit = 4, changed = () => {}} = {}) {
    Object.assign(this, {list, load, limit, changed});
    this.ready = new Map();
    this.pending = new Map();
    this.failed = new Map();
  }
  index(t) {
    const i = this.list.findIndex(c => t < c.end);
    return i < 0 ? this.list.length - 1 : i;
  }
  at(t) {
    const i = this.index(t);
    for (const [k, job] of this.pending) {
      if (k !== i && k !== i + 1) { job.abort(); this.pending.delete(k); }
    }
    this.request(i);
    this.request(i + 1);
    if (!this.ready.has(i)) return null;
    const data = this.ready.get(i);
    this.ready.delete(i);
    this.ready.set(i, data); // Most recently used last.
    return data;
  }
  error(t) { return this.failed.get(this.index(t)) ?? null; }
  retry() { this.failed.clear(); }
  request(k) {
    if (k >= this.list.length || this.ready.has(k) || this.pending.has(k) || this.failed.has(k)) return;
    const job = new AbortController();
    this.pending.set(k, job);
    const finish = (target, value) => {
      if (this.pending.get(k) !== job) return;
      this.pending.delete(k);
      target.set(k, value);
      while (this.ready.size > this.limit) this.ready.delete(this.ready.keys().next().value);
      this.changed();
    };
    Promise.resolve().then(() => this.load(this.list[k], job.signal))
      .then(data => finish(this.ready, data), error => finish(this.failed, error));
  }
}

// ---- Dispatch state --------------------------------------------------------
const NEXT = {
  assigned: "approach", approaching: "approach", at_curb: "curb", boarded: "curb", departed: "riding",
  dropped: "returning", returning: "returning", idle: "returning", lost: "unknown"
};
const UNDO = new Set(["unassigned", "cancelled", "canceled", "released", "requeued",
  "assignment_failed", "assignment_cancelled"]);

export function createService(events) {
  let used = 0, state;
  function reset() {
    used = 0;
    state = {taxis: new Map(), requests: new Map(), requested: 0, boarded: 0, dropped: 0};
  }
  function apply([t, event, taxi, request, trip, zone, candidates]) {
    const call = request == null ? null : state.requests.get(request);
    if (event === "requested" && request != null && !call) {
      state.requested++;
      state.requests.set(request, {status: "waiting", zone: null});
    }
    if (call) {
      if (event === "assigned") Object.assign(call, {status: "assigned", zone});
      else if (event === "passenger_arrived") call.present = true;
      // The passenger keeps walking to the first curb even when its taxi changes.
      else if (UNDO.has(event)) call.status = "waiting";
      else if (event === "lost") call.status = call.status === "boarded" ? "lost" : "waiting";
      else if ((event === "boarded" || event === "dropped") && call.status !== event) {
        call.status = event;
        state[event]++;
      }
    }
    if (taxi == null) return;
    const old = state.taxis.get(taxi);
    if (UNDO.has(event)) {
      if (old && (request == null || old.request === request))
        state.taxis.set(taxi, {state: "returning", event, since: t, request: null, trip: old.trip, zone: null});
      return;
    }
    const next = NEXT[event];
    // A closing event of the previous trip cannot undo a newer assignment.
    if (!next || (old && trip != null && old.trip != null && trip < old.trip)) return;
    const free = next === "returning" || next === "unknown", fresh = event === "assigned";
    state.taxis.set(taxi, {
      state: next, event, since: t, trip: trip ?? old?.trip ?? null,
      request: free ? null : request ?? old?.request ?? null,
      zone: free ? null : zone ?? old?.zone ?? null,
      candidates: fresh ? candidates : free ? undefined : old?.candidates
    });
  }
  reset();
  return t => {
    if (used && events[used - 1][0] > t) reset();
    while (used < events.length && events[used][0] <= t) apply(events[used++]);
    return state;
  };
}

export function zoneCounts(state, zones = ["A", "B", "C"]) {
  const out = Object.fromEntries(zones.map(z => [z, {curb: 0, approach: 0, waiting: 0}]));
  let unassigned = 0;
  for (const {state: name, zone} of state.taxis.values()) {
    if (out[zone] && (name === "curb" || name === "approach")) out[zone][name]++;
  }
  for (const {status, zone, present} of state.requests.values()) {
    if (status === "waiting") unassigned++;
    if (present && (status === "waiting" || status === "assigned") && out[zone]) out[zone].waiting++;
  }
  return {zones: out, unassigned};
}

export function taxiState(state, id) {
  return state.taxis.get(id) ?? {state: "unknown", trip: null, request: null, zone: null};
}

// ---- Frames ----------------------------------------------------------------
export function frameAt(net, chunk, t, camera, state, sizes, selected) {
  const cars = [], counts = {taxi: 0, background: 0, stopped: 0};
  const fine = camera.k >= .45;
  const mx = (camera.w / 2 + 40) / camera.k, my = (camera.h / 2 + 40) / camera.k;
  let focus = null;
  for (const v of chunk.vehicles) {
    const kind = v.taxi ? "taxi" : "background", chosen = v.id === selected, size = sizes[kind];
    const car = poseAt(net, v, t, size.length, fine || chosen);
    if (!car) continue;
    counts[kind]++;
    if (car.speed < .1) counts.stopped++;
    const inside = Math.abs(car.x - camera.x) < mx && Math.abs(car.y - camera.y) < my;
    if (!inside && !chosen) continue;
    Object.assign(car, {id: v.id, taxi: v.taxi, size, state: v.taxi ? taxiState(state, v.id).state : null});
    if (chosen) focus = car;
    if (inside) cars.push(car);
  }
  return {cars, counts, focus};
}

export function pick(cars, camera, x, y, radius = 16) {
  let hit = null, best = radius;
  for (const car of cars) {
    const [a, b] = screen(camera, [car.x, car.y]);
    const d = Math.hypot(a - x, b - y) - (car.taxi ? 4 : 0);
    if (d < best) { best = d; hit = car; }
  }
  return hit;
}

// ---- Drawing ---------------------------------------------------------------
export function indexLanes(net) {
  const lines = net.rows.map(lane => [1, ...lane.flat]);
  const rows = new Map(lines.map((line, i) => [line, net.rows[i]]));
  const lanes = indexRoads(lines, 300), areas = indexRoads(net.junctions.map(j => [1, ...j]), 300);
  return camera => ({lanes: lanes(camera)[1].map(line => rows.get(line)), junctions: areas(camera)[1]});
}

function trace(g, flat, first = 0) {
  g.moveTo(flat[first], flat[first + 1]);
  for (let i = first + 2; i < flat.length; i += 2) g.lineTo(flat[i], flat[i + 1]);
}

function batch(g, lanes, width, color) {
  const groups = new Map();
  for (const lane of lanes) {
    const w = width(lane);
    if (!groups.has(w)) groups.set(w, []);
    groups.get(w).push(lane);
  }
  g.strokeStyle = color;
  for (const [w, list] of groups) {
    g.lineWidth = w;
    for (let i = 0; i < list.length; i += 800) {
      g.beginPath();
      for (const lane of list.slice(i, i + 800)) trace(g, lane.flat);
      g.stroke();
    }
  }
}

function dividers(g, c, roads) {
  g.strokeStyle = "#b3c5d182";
  g.lineWidth = Math.max(.12, .7 / c.k);
  g.lineCap = "butt";
  g.setLineDash([3, 5]);
  g.beginPath();
  for (const {flat: f, width, order} of roads) {
    if (!order) continue; // Lane 0 has the kerb on its right, not another lane.
    for (let i = 0; i < f.length; i += 2) {
      const a = Math.max(0, i - 2), b = Math.min(f.length - 2, i + 2);
      const dx = f[b] - f[a], dy = f[b + 1] - f[a + 1], n = 2 * (Math.hypot(dx, dy) || 1);
      const x = f[i] + dy / n * width, y = f[i + 1] - dx / n * width;
      if (i) g.lineTo(x, y); else g.moveTo(x, y);
    }
  }
  g.stroke();
  g.setLineDash([]);
}

function arrows(g, roads) {
  g.strokeStyle = "#8da3b2aa";
  g.lineWidth = .16;
  g.beginPath();
  for (const lane of roads) {
    for (let d = 18; d < lane.length - 8; d += 45) {
      const p = pointOn(lane, d), cos = Math.cos(p.angle), sin = Math.sin(p.angle);
      const at = (u, v) => [p.x + cos * u - sin * v, p.y + sin * u + cos * v];
      g.moveTo(...at(-1.6, 0)); g.lineTo(...at(1.4, 0));
      g.moveTo(...at(.5, .55)); g.lineTo(...at(1.4, 0)); g.lineTo(...at(.5, -.55));
    }
  }
  g.stroke();
}

function streetNames(g, c, net, roads) {
  const used = [], names = new Set();
  g.save();
  g.font = '600 11px system-ui, "Apple SD Gothic Neo", sans-serif';
  g.textAlign = "center"; g.textBaseline = "middle"; g.lineWidth = 3; g.lineJoin = "round";
  for (const lane of [...roads].sort((a, b) => b.length - a.length)) {
    if (lane.length * c.k < 110 || names.size > 14) break;
    const name = net.names[lane.edge];
    if (!name || names.has(name)) continue;
    const p = pointOn(lane, lane.length / 2), [x, y] = screen(c, [p.x, p.y]);
    if (x < 40 || y < 20 || x > c.w - 40 || y > c.h - 20) continue;
    if (used.some(([a, b]) => Math.hypot(a - x, b - y) < 90)) continue;
    names.add(name);
    used.push([x, y]);
    g.save();
    g.translate(x, y);
    g.rotate(Math.cos(p.angle) < 0 ? Math.PI - p.angle : -p.angle);
    g.strokeStyle = "#13212d"; g.strokeText(name, 0, 0);
    g.fillStyle = "#b4c8d6"; g.fillText(name, 0, 0);
    g.restore();
  }
  g.restore();
}

// Actual lanes and turns, drawn over the representative-lane overview when close.
export function drawLanes(g, c, net, visible) {
  if (c.k < .3) return;
  const {lanes, junctions} = visible(c);
  const roads = lanes.filter(l => !l.internal), turns = lanes.filter(l => l.internal);
  const asphalt = "#344555";
  g.save();
  g.translate(c.w / 2, c.h / 2); g.scale(c.k, -c.k); g.translate(-c.x, -c.y);
  g.lineJoin = "round"; g.lineCap = "round";
  batch(g, roads, l => Math.max(l.width + .8, 1.5 / c.k), "#5a7081");
  g.fillStyle = asphalt;
  for (const j of junctions) { g.beginPath(); trace(g, j, 1); g.closePath(); g.fill(); }
  batch(g, turns, l => Math.max(l.width * .9, 1 / c.k), asphalt);
  batch(g, roads, l => Math.max(l.width + .1, 1 / c.k), asphalt);
  if (c.k > .9) dividers(g, c, roads);
  if (c.k > 1.8) arrows(g, roads);
  g.restore();
  streetNames(g, c, net, roads);
}

const carColor = car => car.taxi ? TAXI_STATES[car.state].color : CAR;

function disk(g, x, y, r, color) {
  g.beginPath(); g.arc(x, y, r, 0, 2 * Math.PI);
  g.fillStyle = color; g.fill();
}

function body(g, c, car) {
  const {length, width} = car.size;
  g.save();
  g.translate(...screen(c, [car.x, car.y])); g.rotate(-car.angle); g.scale(c.k, c.k);
  g.fillStyle = INK;
  g.beginPath(); g.roundRect(-length / 2 - .2, -width / 2 - .2, length + .4, width + .4, .6); g.fill();
  g.fillStyle = carColor(car);
  g.beginPath(); g.roundRect(-length / 2, -width / 2, length, width, .5); g.fill();
  if (c.k > 2.2) {
    g.fillStyle = "#132433d0";
    g.fillRect(length * .12, -width * .4, length * .15, width * .8);
    g.fillRect(-length * .36, -width * .38, length * .1, width * .76);
    if (car.taxi) { g.fillStyle = "#fffbe8"; g.fillRect(-length * .1, -width * .22, length * .1, width * .44); }
  }
  g.restore();
}

export function drawVehicles(g, c, frame, showCars = true) {
  const bodies = c.k >= 1.1;
  const cars = showCars ? frame.cars.filter(v => !v.taxi) : [];
  if (bodies) for (const v of cars) body(g, c, v);
  else {
    const r = c.k < .05 ? 1.1 : c.k < .3 ? 1.6 : 2.1;
    g.fillStyle = CAR;
    g.globalAlpha = c.k < .05 ? .72 : .95;
    g.beginPath();
    for (const v of cars) {
      const [x, y] = screen(c, [v.x, v.y]);
      g.moveTo(x + r, y); g.arc(x, y, r, 0, 2 * Math.PI);
    }
    g.fill();
    g.globalAlpha = 1;
  }
  const size = c.k < .05 ? 2.6 : c.k < .3 ? 3.6 : 4.6;
  for (const v of frame.cars) {
    if (!v.taxi) continue;
    if (bodies) { body(g, c, v); continue; }
    const [x, y] = screen(c, [v.x, v.y]);
    disk(g, x, y, size + 1.4, INK);
    disk(g, x, y, size, carColor(v));
  }
  if (frame.focus) {
    const {focus} = frame, [x, y] = screen(c, [focus.x, focus.y]);
    g.beginPath(); g.arc(x, y, Math.max(12, focus.size.length * c.k * .72), 0, 2 * Math.PI);
    g.lineWidth = 4; g.strokeStyle = "#0b1822c0"; g.stroke();
    g.lineWidth = 2; g.strokeStyle = "#ffffff"; g.stroke();
  }
}

export function drawCurbs(g, c, net, curbs, zones) {
  g.save();
  g.font = '700 12px system-ui, "Apple SD Gothic Neo", sans-serif';
  g.textAlign = "center"; g.textBaseline = "middle"; g.lineCap = "butt";
  const list = Object.entries(curbs);
  if (c.k < .06) {
    const mean = key => list.reduce((sum, [, p]) => sum + p[key], 0) / list.length;
    const [x, y] = screen(c, [mean("x"), mean("y")]);
    g.beginPath(); g.arc(x, y, 13, 0, 2 * Math.PI);
    g.lineWidth = 1.5; g.strokeStyle = ZONE_COLORS.A; g.stroke();
    g.fillStyle = ZONE_COLORS.A; g.fillText("잠실 승차장", x, y - 24);
    g.restore();
    return;
  }
  for (const [zone, curb] of list) {
    const [x, y] = screen(c, [curb.x, curb.y]);
    if (x < -60 || y < -60 || x > c.w + 60 || y > c.h + 60) continue;
    const color = ZONE_COLORS[zone] ?? "#ffffff";
    if (c.k > .5) {
      const lane = net.rows[curb.lane], a = pointOn(lane, curb.start), b = pointOn(lane, curb.end);
      g.beginPath(); g.moveTo(...screen(c, [a.x, a.y])); g.lineTo(...screen(c, [b.x, b.y]));
      g.lineWidth = Math.max(5, lane.width * c.k); g.strokeStyle = color + "55"; g.stroke();
    }
    const text = c.k < .22 ? zone : `${zone} 승차장 ${zones[zone]?.curb ?? 0}/${curb.slots ?? "–"}`;
    const w = g.measureText(text).width + 16, top = y - Math.max(26, 8 * c.k);
    g.beginPath(); g.moveTo(x, y); g.lineTo(x, top);
    g.lineWidth = 1.5; g.strokeStyle = color; g.stroke();
    disk(g, x, y, 3.5, color);
    g.beginPath(); g.roundRect(x - w / 2, top - 11, w, 22, 7);
    g.fillStyle = "#091721f0"; g.fill();
    g.lineWidth = 1; g.stroke();
    g.fillStyle = color; g.fillText(text, x, top + .5);
  }
  g.restore();
}
