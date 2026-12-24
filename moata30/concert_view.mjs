// Calculations and drawing for the concert replay. No DOM access except a canvas context.
// Every number comes from the recorded events up to the time shown, or is null.
import {screen} from "./view.mjs";
import {ZONE_COLORS, checkManifest, pointOn, poseAt, taxiState, wallClock} from "./live.mjs";

export const ZONES = ["A", "B", "C"];
export const SCENES = [
  ["show_end", "공연 종료"], ["first_boarding", "첫 탑승"], ["calls", "호출 혼잡"],
  ["peak", "승차대 혼잡"], ["end", "기록 종료"]
];
// Kept apart from the gold, mint and lavender of the three stands.
export const TAXI_COLORS = {
  approach: "#ff9248", curb: "#ff6f91", riding: "#6db4ff", returning: "#93a7b6", unknown: "#eaf2f8"
};
export const LEGEND = [
  ["approach", "배정됨, 도착 전"],["curb", "승차대 정차·탑승"],
  ["riding", "승객 태우고 이동"], ["returning", "빈 차"]
];
const EVENT_LABELS = {
  assigned: "배정됨, 출발 대기", approaching: "승차대로 이동 중", at_curb: "승차대 도착, 승객 기다림",
  boarded: "승객 탑승 중", departed: "승객 태우고 이동 중", dropped: "하차 완료, 빈 차",
  returning: "빈 차로 이동 중", idle: "빈 차로 대기", assignment_cancelled: "배정 취소, 빈 차",
  lost: "주행 기록 이탈"
};
const INK = "#0a1520", FONT = '"Pretendard","Apple SD Gothic Neo","Noto Sans KR",system-ui,sans-serif';

// ---- Manifest ----------------------------------------------------------------
export function checkConcert(m) {
  checkManifest(m);
  const c = m.concert, inside = t => Number.isFinite(t) && t >= 0 && t <= m.window.end;
  if (c?.version !== 2 || c.radius_m !== 5000 || c.synthetic !== true || ![-1, 300].includes(c.teleport_s))
    throw Error("5km 공연 종료 재생 자료가 아닙니다. moata30.concert_replay로 다시 변환해 주세요.");
  if (!c.gates || !ZONES.every(z => m.curbs[z]) || !SCENES.every(([key]) => inside(c.scenes?.[key]?.t)) ||
      !ZONES.includes(c.scenes.peak.zone))
    throw Error("출구 또는 장면 기록이 빠졌습니다. 다시 변환해 주세요.");
  return m;
}

export function checkCalls(events, gates) {
  const asked = events.filter(e => e[1] === "requested").map(e => e[3]);
  if (asked.length !== Object.keys(gates).length || !asked.every(id => ZONES.includes(gates[id])))
    throw Error("호출 기록과 출구 기록이 서로 다릅니다. 다시 변환해 주세요.");
  return events;
}

// ---- Positions ---------------------------------------------------------------
// Runs are [first, last, x, y, angle, speed]: consecutive recorded seconds with the same
// values. Earlier recordings have no speed column, which then counts as 0.
export function createParked(raw) {
  const step = raw?.step, runs = new Map(Object.entries(raw?.runs ?? {}));
  const fine = step > 0 && raw.runs && [...runs.values()].every(rows => rows.every((row, i) =>
    (row.length === 5 || row.length === 6) && row.every(Number.isFinite) && row[1] >= row[0] && (!i || row[0] > rows[i - 1][1])));
  if (!fine) throw Error("주차 위치 기록이 빠졌거나 올바르지 않습니다. 다시 변환해 주세요.");
  return {step, runs};
}

// FCD holds the front bumper and degrees clockwise from north. Like poseAt, the detailed
// pose is the body centre, half a car length behind it.
export function parkedPose([, , x, y, degrees, speed = 0], length, detailed = true) {
  const a = degrees * Math.PI / 180, dx = Math.sin(a), dy = Math.cos(a), back = detailed ? length / 2 : 0;
  return {x: x - dx * back, y: y - dy * back, angle: Math.atan2(dy, dx), speed, parked: true};
}

function lastRun(rows, t) {
  let lo = -1, hi = rows.length;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (rows[mid][0] <= t) lo = mid; else hi = mid;
  }
  return lo;
}

const turn = d => Math.atan2(Math.sin(d), Math.cos(d));

// poseAt, except that a parked taxi stands exactly where it was recorded. In the one
// sampling interval between parking and driving, the difference between the two fades, so
// both recorded samples are met. Where poseAt knows no movement, nothing is invented.
export function taxiPose(net, vehicle, t, length, detailed, parked) {
  const rows = parked.runs.get(vehicle.id);
  if (!rows) return poseAt(net, vehicle, t, length, detailed);
  const i = lastRun(rows, t), row = rows[i], next = rows[i + 1], {step} = parked;
  if (row && t <= row[1]) return parkedPose(row, length, detailed);
  // Two consecutive samples, both parked. The same place with another speed stays there.
  const still = row && next && next[0] - row[1] <= step;
  if (still && [2, 3, 4].every(k => row[k] === next[k])) {
    const pose = parkedPose(row, length, detailed), f = (t - row[1]) / (next[0] - row[1]);
    pose.speed += ((next[5] ?? 0) - pose.speed) * f;
    return pose;
  }
  const pose = poseAt(net, vehicle, t, length, detailed);
  if (pose && still) pose.parked = true;
  const leaving = row && t - row[1] < step, entering = next && next[0] - t < step;
  if (!pose || !(leaving || entering)) return pose;
  const u = (t - (leaving ? row[1] : next[0] - step)) / step, w = u * u * (3 - 2 * u);
  for (const [run, at, k] of [leaving && [row, row[1], 1 - w], entering && [next, next[0], w]].filter(Boolean)) {
    const lane = poseAt(net, vehicle, at, length, detailed), real = parkedPose(run, length, detailed);
    if (!lane) continue;
    pose.x += (real.x - lane.x) * k;
    pose.y += (real.y - lane.y) * k;
    pose.angle += turn(real.angle - lane.angle) * k;
  }
  return pose;
}

// Same result as live.mjs frameAt, with the parked positions above.
export function concertFrame(net, chunk, t, camera, state, sizes, selected, parked) {
  const cars = [], counts = {taxi: 0}, fine = camera.k >= .45, size = sizes.taxi;
  const mx = (camera.w / 2 + 40) / camera.k, my = (camera.h / 2 + 40) / camera.k;
  let focus = null;
  for (const v of chunk.vehicles) {
    if (!v.taxi) continue;
    const chosen = v.id === selected, car = taxiPose(net, v, t, size.length, fine || chosen, parked);
    if (!car) continue;
    counts.taxi++;
    Object.assign(car, {id: v.id, taxi: true, size, state: taxiState(state, v.id).state});
    if (chosen) focus = car;
    if (Math.abs(car.x - camera.x) < mx && Math.abs(car.y - camera.y) < my) cars.push(car);
  }
  return {cars, counts, focus};
}

export const ABSENCE = {
  before: "아직 도로에 나오지 않았습니다.",
  after: "이 택시의 주행 기록이 끝났습니다.",
  gap: "실제 기록 공백입니다. SUMO가 이 시각의 위치를 제공하지 않았습니다.",
  unlinked: "실제 기록 공백입니다. 앞뒤 위치를 잇는 차로를 확인하지 못했습니다."
};

// Why a taxi has no position at t. span: [first, last] recorded second of the taxi.
export function absence(vehicle, t, span, step = 1) {
  if (!span || t < span[0]) return "before";
  if (t > span[1]) return "after";
  let from = -Infinity, to = Infinity;
  for (const {time} of vehicle?.segments ?? []) {
    const first = time[0], last = time[time.length - 1];
    if (t >= first && t <= last) return "unlinked";
    if (last < t) from = Math.max(from, last);
    if (first > t) to = Math.min(to, first);
  }
  return to - from <= 1.5 * step ? "unlinked" : "gap";
}

// ---- Numbers at one moment -----------------------------------------------------
// ``state`` is the result of live.mjs createService(events)(t).
// total = boarded + assigned + unassigned, and each flow row sums to its exit's calls.
export function snapshot(state, gates, zones = ZONES) {
  const calls = {total: 0, boarded: 0, assigned: 0, unassigned: 0};
  const exits = Object.fromEntries(zones.map(z => [z, 0]));
  const flow = Object.fromEntries(zones.map(z => [z, {...exits, undecided: 0}]));
  const stands = Object.fromEntries(zones.map(z =>
    [z, {occupied: 0, boarding: 0, approaching: 0, walking: 0, waiting: 0, boarded: 0}]));
  for (const [id, call] of state.requests) {
    const gate = gates[id], stand = stands[call.zone];
    calls.total++;
    exits[gate]++;
    flow[gate][stand ? call.zone : "undecided"]++;
    if (["boarded", "dropped", "lost"].includes(call.status)) {
      calls.boarded++;
      if (stand) stand.boarded++;
      continue;
    }
    calls[call.status === "assigned" ? "assigned" : "unassigned"]++;
    // A passenger whose taxi was cancelled keeps the same stand, so still walks or waits.
    if (stand) stand[call.present ? "waiting" : "walking"]++;
  }
  for (const taxi of state.taxis.values()) {
    const stand = stands[taxi.zone];
    if (!stand) continue;
    if (taxi.state === "approach") stand.approaching++;
    if (taxi.state === "curb") {
      stand.occupied++;
      if (taxi.event === "boarded") stand.boarding++;
    }
  }
  return {calls, exits, flow, stands};
}

export const percent = (n, total) => total ? Math.round(n / total * 100) : null;

export function taxiLabel(info) {
  return EVENT_LABELS[info.event] ?? "배차 기록 없음";
}

export function duration(value) {
  if (!Number.isFinite(value)) return "–";
  const s = Math.round(value), m = Math.floor(s / 60);
  return m ? `${m}분${s % 60 ? ` ${s % 60}초` : ""}` : `${s}초`;
}

export function sinceShow(t, showEnd) {
  const d = Math.floor(t + 1e-6) - showEnd;
  return d ? `공연 종료 ${duration(Math.abs(d))} ${d < 0 ? "전" : "후"}` : "공연 종료 시각";
}

const amount = (n, unit = "건") => Number.isFinite(n) ? n.toLocaleString("ko-KR") + unit : "기록 없음";

// Whole-run outcomes. A count that SUMO did not record is never shown as zero.
export function resultRows({summary: s, safety = {}}) {
  const open = s.not_boarded + s.not_dropped;
  return [
    ["호출→탑승 중앙값", duration(s.wait_median_s), `95%는 ${duration(s.wait_p95_s)} 이내, 탑승 ${amount(s.wait_samples)} 기준`],
    ["하차 완료", amount(s.dropped), `전체 호출 ${amount(s.requests)}`],
    ["미완료", amount(open), `미탑승 ${amount(s.not_boarded)}, 운송 중 ${amount(s.not_dropped)}`],
    ["SUMO 충돌", amount(safety?.collisions), `택시 관련 ${amount(safety?.taxi_collisions)}`],
    ["강제 이동", amount(safety?.teleports), `택시 ${amount(safety?.taxi_teleports)}`]
  ];
}

// What the position record lacks, in words.
export function recordNotes({concert, counts = {}, safety}) {
  const missing = concert.records?.off_network_samples, forced = safety?.teleports, b = counts.breaks;
  const notes = [];
  if (!Number.isFinite(missing)) notes.push("위치가 누락된 표본 수는 이 실행에 기록되지 않았습니다.");
  else if (!missing) notes.push("위치가 누락된 택시 표본이 없습니다.");
  else notes.push(`택시 위치 표본 ${amount(missing, "개")}가 누락되었습니다. 택시 한 대의 1초가 표본 1개입니다. ` +
    "주차 후 출차할 때처럼 SUMO가 위치를 제공하지 않은 시간이며, 추정한 위치로 채우지 않았습니다. " +
    (forced === 0 ? "이 실행에는 강제 이동이 없었으므로 강제 이동으로 생긴 공백이 아닙니다."
      : "강제 이동 중에도 위치가 기록되지 않습니다."));
  if (b) {
    // A gap has no position. The others have both positions but no believable path between.
    const seconds = concert.records?.gap_taxi_seconds, cut = b.disconnected + b.jump + b.backward;
    notes.push(b.gap ? `주행 도중 위치 공백은 ${amount(b.gap, "구간")}입니다.` +
      (Number.isFinite(seconds) ? ` 택시별 공백 시간을 더하면 ${amount(seconds, "초")}입니다.` : "")
      : "주행 도중 위치 공백이 없습니다.");
    notes.push(cut ? `위치는 1초마다 기록되었지만 그 사이를 이어 그리지 않은 이동은 ${amount(cut)}입니다. ` +
      `차로 연결 미확인 ${amount(b.disconnected)}, 이동 거리 이상 ${amount(b.jump)}, 뒤로 이동 ${amount(b.backward)}입니다.`
      : "위치가 기록된 이동은 모두 이어 그렸습니다.");
  }
  return notes;
}

// The backend's verdict on this run. It is null when the run has no summary.json.
export function qualityView(quality) {
  if (!quality) return {abnormal: false, verdict: "실행 요약(summary.json)이 없어 이상 여부를 표시할 수 없습니다.", rows: [], lines: []};
  const q = quality, abnormal = q.status !== "normal", stands = q.incomplete_stands;
  return {
    abnormal,
    verdict: abnormal ? "이상이 확인된 실행입니다. 아래 항목을 고려해 결과를 보아야 합니다." : "정해진 검사 항목에서 이상이 발견되지 않았습니다.",
    rows: [
      ["강제 이동", amount(q.teleports)],
      ["승차대를 지나쳐 취소된 배정", amount(q.missed_curbs)],
      ["기록이 완전하지 않은 승차대", !stands ? "기록 없음" : stands.length ? stands.join(", ") : "없음"],
      ["종료 때까지 장기 정지한 택시(교착 의심)", amount(q.taxi_deadlocks)],
      ["그 밖의 택시 장기 정지", amount(q.taxi_stalls)],
      ["종료 때까지 장기 정지한 일반차(교착 의심)", amount(q.background_deadlocks)],
      ["그 밖의 일반차 장기 정지", amount(q.background_stalls)]
    ],
    lines: [...(q.issues ?? []).map(i => "이상: " + i.text), ...(q.warnings ?? []).map(i => "주의: " + i.text)]
  };
}

export function sceneList(manifest) {
  const {scenes} = manifest.concert, {start, end} = manifest.window;
  return SCENES.map(([key, label]) => {
    const t = Math.max(start, Math.min(end, scenes[key].t));
    return {key, label, t, clock: wallClock(t, manifest.origin_clock).slice(0, 5), at: (t - start) / (end - start)};
  }).sort((a, b) => a.t - b.t);
}

// Bands from one exit to several stands. Every row keeps room for its label.
export function flowLayout(parts, height, minimum = 25) {
  const total = parts.reduce((sum, p) => sum + p.n, 0), room = Math.max(0, height - minimum * parts.length);
  let left = (height - (total ? room : 0)) / 2, top = 0;
  return parts.map(part => {
    const share = total ? part.n / total : 0, size = share * room;
    const row = total ? minimum + size : height / parts.length;
    const band = {...part, share, size, from: left + size / 2, to: top + row / 2};
    left += size;
    top += row;
    return band;
  });
}

// ---- Labels ----------------------------------------------------------------------
const overlaps = (a, b, gap) => Math.abs(a.x - b.x) < (a.w + b.w) / 2 + gap && Math.abs(a.y - b.y) < (a.h + b.h) / 2 + gap;

// items: {x, y, w, h, nx, ny}. Returns box centres, or null where nothing fits.
export function placeLabels(items, width, height, blocked = [], gap = 34) {
  const used = [...blocked];
  return items.map(({x, y, w, h, nx = 0, ny = -1}) => {
    const first = Math.atan2(ny, nx);
    for (const distance of [gap, gap * 1.8, gap * 2.8]) {
      for (const turn of [0, 1, -1, 2, -2, 3, -3, 4]) {
        const a = first + turn * Math.PI / 4, dx = Math.cos(a), dy = Math.sin(a);
        const box = {x: x + dx * (distance + w / 2), y: y + dy * (distance + h / 2), w, h};
        if (box.x - w / 2 < 6 || box.x + w / 2 > width - 6 || box.y - h / 2 < 6 || box.y + h / 2 > height - 6) continue;
        if (used.some(other => overlaps(box, other, 5))) continue;
        used.push(box);
        return box;
      }
    }
    return null;
  });
}

// ---- Drawing ----------------------------------------------------------------------
// The recorded parking area: beside the lane, on its right, from start to end.
export function bayShapes(lane, curb) {
  const near = lane.width / 2 + .15, far = lane.width / 2 + 3.05, size = (curb.end - curb.start) / curb.slots;
  const corner = (along, side) => {
    const p = pointOn(lane, along);
    return [p.x + Math.sin(p.angle) * side, p.y - Math.cos(p.angle) * side];
  };
  return Array.from({length: curb.slots}, (_, i) => {
    const a = curb.start + i * size + .3, b = curb.start + (i + 1) * size - .3;
    return [corner(a, near), corner(b, near), corner(b, far), corner(a, far)];
  });
}

function chip(g, box, color, lines) {
  const {x, y, w, h} = box;
  g.beginPath(); g.roundRect(x - w / 2, y - h / 2, w, h, 8);
  g.fillStyle = "#08131df2"; g.fill();
  g.lineWidth = 1.25; g.strokeStyle = color; g.stroke();
  g.textAlign = "left"; g.textBaseline = "middle";
  lines.forEach(([text, font, ink], i) => {
    g.font = font; g.fillStyle = ink;
    g.fillText(text, x - w / 2 + 10, y + (i - (lines.length - 1) / 2) * 17 + .5);
  });
}

export function drawStands(g, c, net, curbs, stands, blocked = []) {
  const shown = [], bold = `700 13px ${FONT}`, plain = `500 12px ${FONT}`;
  g.save();
  g.lineJoin = "round";
  const grouped = c.k < .12;
  const anchors = Object.entries(curbs).map(([zone, curb]) => {
    const lane = net.rows[curb.lane], p = pointOn(lane, (curb.start + curb.end) / 2);
    const [x, y] = screen(c, [p.x, p.y]);
    return {zone, curb, lane, x, y, nx: Math.sin(p.angle), ny: Math.cos(p.angle)};
  });
  for (const a of anchors) {
    const color = ZONE_COLORS[a.zone];
    if (c.k > .9) {
      for (const bay of bayShapes(a.lane, a.curb)) {
        g.beginPath();
        bay.forEach((p, i) => { const q = screen(c, p); if (i) g.lineTo(...q); else g.moveTo(...q); });
        g.closePath();
        g.fillStyle = color + "38"; g.fill();
        g.lineWidth = 2; g.strokeStyle = color; g.stroke();
      }
    } else if (!grouped) {
      g.beginPath(); g.arc(a.x, a.y, 6, 0, 2 * Math.PI);
      g.fillStyle = color; g.fill();
      g.lineWidth = 2.5; g.strokeStyle = INK; g.stroke();
    }
    if (grouped || a.x < 0 || a.y < 0 || a.x > c.w || a.y > c.h) continue;
    const s = stands[a.zone], used = `${s.occupied}/${a.curb.slots}칸`;
    const lines = c.k > .6
      ? [[`${a.zone} 승차대   ${used} 사용`, bold, color], [`${a.curb.name ?? ""}   대기 ${s.waiting}명`, plain, "#d5e2ec"]]
      : [[`${a.zone}  ${used}`, bold, color]];
    let w = 0;
    for (const [text, font] of lines) { g.font = font; w = Math.max(w, g.measureText(text).width); }
    shown.push({...a, color, lines, w: Math.ceil(w) + 20, h: lines.length > 1 ? 42 : 25});
  }
  if (grouped) {
    const x = anchors.reduce((n, a) => n + a.x, 0) / anchors.length, y = anchors.reduce((n, a) => n + a.y, 0) / anchors.length;
    g.beginPath(); g.arc(x, y, 17, 0, 2 * Math.PI);
    g.lineWidth = 2; g.strokeStyle = ZONE_COLORS.A; g.stroke();
    g.font = bold;
    const text = "잠실 승차대 A·B·C";
    shown.push({x, y, color: ZONE_COLORS.A, lines: [[text, bold, ZONE_COLORS.A]], w: g.measureText(text).width + 20, h: 25});
  }
  placeLabels(shown, c.w, c.h, blocked, Math.max(30, Math.min(64, c.k * 9))).forEach((box, i) => {
    if (!box) return;
    const {x, y, color, lines} = shown[i];
    const ex = Math.max(box.x - box.w / 2, Math.min(box.x + box.w / 2, x));
    const ey = Math.max(box.y - box.h / 2, Math.min(box.y + box.h / 2, y));
    g.beginPath(); g.moveTo(x, y); g.lineTo(ex, ey);
    g.lineWidth = 1.25; g.strokeStyle = color + "b0"; g.stroke();
    chip(g, box, color, lines);
  });
  g.restore();
}

// Pixels per metre for a car symbol. True scale when close, a legible minimum when not,
// and 0 (a dot) in the wide view.
export function symbolScale(k, length) {
  return k < .2 ? 0 : Math.max(k, 12 / length);
}

function taxiBody(g, x, y, car, scale) {
  const {length, width} = car.size;
  g.save();
  g.translate(x, y); g.rotate(-car.angle); g.scale(scale, scale);
  g.fillStyle = INK;
  g.beginPath(); g.roundRect(-length / 2 - .3, -width / 2 - .3, length + .6, width + .6, .7); g.fill();
  g.fillStyle = TAXI_COLORS[car.state];
  g.beginPath(); g.roundRect(-length / 2, -width / 2, length, width, .5); g.fill();
  g.fillStyle = "#10202dd8";
  g.fillRect(length * .12, -width * .4, length * .15, width * .8);
  g.fillRect(-length * .36, -width * .37, length * .1, width * .74);
  g.fillStyle = "#fffdf0";
  g.fillRect(-length * .1, -width * .24, length * .11, width * .48);
  g.restore();
}

export function drawTaxis(g, c, frame) {
  const taxis = frame.cars.filter(car => car.taxi), id = frame.focus?.id;
  const rank = {returning: 0, unknown: 0, riding: 1, approach: 2, curb: 3};
  taxis.sort((a, b) => (a.id === id) - (b.id === id) || rank[a.state] - rank[b.state]);
  for (const car of taxis) {
    const [x, y] = screen(c, [car.x, car.y]), scale = symbolScale(c.k, car.size.length);
    if (scale) taxiBody(g, x, y, car, scale);
    else {
      g.beginPath(); g.arc(x, y, 4.2, 0, 2 * Math.PI);
      g.fillStyle = TAXI_COLORS[car.state]; g.fill();
      g.lineWidth = 1.3; g.strokeStyle = INK; g.stroke();
    }
    if (car.id === id) {
      g.beginPath(); g.arc(x, y, Math.max(13, car.size.length * scale * .78), 0, 2 * Math.PI);
      g.lineWidth = 5; g.strokeStyle = "#08131dc0"; g.stroke();
      g.lineWidth = 2.2; g.strokeStyle = "#ffffff"; g.stroke();
    }
  }
}
