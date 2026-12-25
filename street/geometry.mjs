// XY in metres, yaw measured counterclockwise from +X. SUMO's s is the
// longitudinal position of the front bumper, in *logical* lane metres.
const EPS = 1e-8;
const gap = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const lerp = (a, b, f) => a + (b - a) * f;

// Last observed sample at or before t, within a track's lifetime.
export function sampleIndex(track, t) {
  let lo = 0, hi = track.length;
  while (hi - lo > 1) {
    const i = (hi + lo) >> 1;
    if (track[i][0] <= t) lo = i;
    else hi = i;
  }
  return lo;
}

function prepare(lane, id) {
  const points = [], distance = [];
  let arc = 0;
  for (const p of lane?.points ?? []) {
    if (!Number.isFinite(p[0]) || !Number.isFinite(p[1])) return null;
    const step = points.length ? gap(points.at(-1), p) : 0;
    if (points.length && step <= EPS) continue;
    arc += step;
    points.push(p);
    distance.push(arc);
  }
  if (!(arc > 0)) return null;
  const length = lane.length ?? arc;
  if (!Number.isFinite(length) || length <= 0) return null;
  return { ...lane, id, points, distance, arc, scale: arc / length, length, paths: new Map() };
}

function along(lane, metres) {
  const { distance, points, arc, level, id, scale } = lane;
  const d = Math.max(0, Math.min(arc, metres));
  let lo = 0, hi = points.length - 1;
  while (hi - lo > 1) {
    const mid = (hi + lo) >> 1;
    if (distance[mid] <= d) lo = mid;
    else hi = mid;
  }
  const a = points[lo], b = points[hi], f = (d - distance[lo]) / (distance[hi] - distance[lo]);
  return {
    x: lerp(a[0], b[0], f), y: lerp(a[1], b[1], f),
    angle: Math.atan2(b[1] - a[1], b[0] - a[0]), lane: id, s: d / scale, level,
  };
}

function mixPose(a, b, f) {
  const delta = b.angle - a.angle;
  return {
    ...(f < 0.5 ? a : b), x: lerp(a.x, b.x, f), y: lerp(a.y, b.y, f),
    angle: a.angle + Math.atan2(Math.sin(delta), Math.cos(delta)) * f,
  };
}

// A path includes the complete first and last lane, so we can look back along
// the curve for the rear bumper even when consecutive observations are close.
function makePath(lanes) {
  const offsets = [];
  let length = 0;
  lanes.forEach((lane, i) => {
    if (i) length += gap(lanes[i - 1].points.at(-1), lane.points[0]);
    offsets.push(length);
    length += lane.arc;
  });
  return { lanes, offsets, length };
}

function onPath(path, d) {
  const { lanes, offsets } = path;
  for (let i = 0; i < lanes.length; i++) {
    const lane = lanes[i], local = d - offsets[i];
    if (local < 0 && i) {
      // Only tiny gaps at known graph connections (e.g. rounded endpoints).
      const prev = lanes[i - 1], size = offsets[i] - offsets[i - 1] - prev.arc;
      if (size <= EPS) return along(lane, 0);
      return mixPose(along(prev, prev.arc), along(lane, 0), 1 + local / size);
    }
    if (local <= lane.arc || i === lanes.length - 1) return along(lane, local);
  }
}

function sameGrade(a, b) {
  return a.level == null || b.level == null || a.level === b.level;
}

/**
 * lanes[i] = {points: [[x,y],...], length, next: [laneId,...], edge, level?}.
 * Include junction lanes in next. No interpolation between disconnected roads.
 */
export function createGeometry(lanes, { maxSpeed = 60, maxGap = 1.5, glide = 0 } = {}) {
  const network = lanes.map(prepare);
  const sides = new Map();
  for (const lane of network) if (lane?.edge != null && lane.index != null) {
    if (!sides.has(lane.edge)) sides.set(lane.edge, []);
    sides.get(lane.edge).push(lane);
  }
  for (const lane of network) if (lane) {
    lane.single = makePath([lane]);
    lane.links = [];
    for (const id of lane.next ?? []) {
      const to = network[id];
      if (!to) continue;
      const d = gap(lane.points.at(-1), to.points[0]);
      if (d <= maxGap) lane.links.push({ to, d });
    }
  }

  // Bounded shortest directed path, weighted by centreline length. The search
  // radius is limited by elapsed simulation time, never by screen proximity.
  function pathBetween(a, b, budget) {
    if (a === b) return a.single;
    if (budget < 0) return null;
    if (a.paths.has(b)) return a.paths.get(b);
    const queue = [{ lane: a, cost: 0, route: [a] }], best = new Map([[a, 0]]);
    while (queue.length) {
      const { lane, cost, route } = queue.pop();
      if (best.get(lane) < cost) continue;
      if (lane === b) {
        const path = makePath(route);
        a.paths.set(b, path);
        return path;
      }
      for (const { to, d } of lane.links) {
        const next = cost + d + (to === b ? 0 : to.arc);
        if (next > budget || next >= (best.get(to) ?? Infinity)) continue;
        best.set(to, next);
        queue.push({ lane: to, cost: next, route: [...route, to] });
      }
      queue.sort((x, y) => y.cost - x.cost);
    }
    return null;
  }

  function pose(id, s) {
    const lane = network[id];
    return lane && Number.isFinite(s) ? along(lane, s * lane.scale) : null;
  }

  const neighbours = lane => (sides.get(lane.edge) ?? []).filter(o => Math.abs(o.index - lane.index) === 1);
  const ease = f => f * f * (3 - 2 * f);

  function sideStep(a, b, start, end, budget, f) {
    const options = [...neighbours(a).map(from => [from, b]), ...neighbours(b).map(to => [a, to])];
    for (const [from, to] of options) {
      const u = start * from.arc / a.arc, v = end * to.arc / b.arc;
      const path = pathBetween(from, to, budget - (from.arc - u) - v);
      if (!path) continue;
      const finish = path.length - to.arc + v;
      if (finish - u > budget || finish - u < -0.5) continue;
      const p = onPath(path, lerp(u, finish, f));
      const [real, beside, share] = from !== a
        ? [along(a, start), along(from, u), 1 - ease(f)] : [along(b, end), along(to, v), ease(f)];
      if (Math.hypot(real.x - beside.x, real.y - beside.y) > Math.max(a.width ?? 3.2, b.width ?? 3.2) * 1.5) continue;
      return { change: { ...p, x: p.x + (real.x - beside.x) * share, y: p.y + (real.y - beside.y) * share } };
    }
    return null;
  }

  function drift(track, index, t) {
    const place = j => track[j][2] / network[track[j][1]].length;
    const next = track[index + 1];
    const f = next ? (t - track[index][0]) / (next[0] - track[index][0]) : 0;
    const total = { x: 0, y: 0, turn: 0 };
    for (let k = index; k >= 0 && t - track[k][0] <= 2 * glide; k--) shift(k);
    for (let k = index + 1; k < track.length - 1 && track[k][0] - t <= 2 * glide; k++) shift(k);
    return total;

    function shift(k) {
      if (k + 1 >= track.length) return;
      const a = network[track[k][1]], b = network[track[k + 1][1]];
      if (!a || !b || a === b || a.edge == null || a.edge !== b.edge) return;
      const middle = (track[k][0] + track[k + 1][0]) / 2;
      let lo = k, hi = k + 1;
      const wanted = (j, edge) => {
        const wait = Math.abs(track[j][0] - middle);
        return wait <= glide / 2 || (wait <= glide * 1.5 && Math.abs(track[edge][2] - track[j][2]) < 8);
      };
      while (lo && track[lo - 1][1] === track[k][1] && wanted(lo - 1, k)) lo--;
      while (hi + 1 < track.length && track[hi + 1][1] === track[k + 1][1] && wanted(hi + 1, k + 1)) hi++;
      if (t < track[lo][0] || t > track[hi][0]) return;
      const from = place(lo), span = place(hi) - from, metres = span * (a.arc + b.arc) / 2;
      if (metres < 2) return;
      const here = next ? lerp(place(index), place(index + 1), f) : place(index);
      const share = Math.max(0, Math.min(1, (here - from) / span));
      const raw = index < k ? 0 : index > k ? 1 : ease(f);
      const p = along(a, here * a.arc), q = along(b, here * b.arc);
      const dx = q.x - p.x, dy = q.y - p.y;
      if (Math.hypot(dx, dy) > Math.max(a.width ?? 3.2, b.width ?? 3.2) * 1.5) return;
      total.x += dx * (ease(share) - raw);
      total.y += dy * (ease(share) - raw);
      const side = Math.cos(p.angle) * dy - Math.sin(p.angle) * dx;
      total.turn += Math.max(-0.3, Math.min(0.3, Math.atan(6 * share * (1 - share) * side / metres)));
    }
  }

  function interval(left, right, f) {
    const a = network[left[1]], b = network[right[1]];
    if (!a || !b || !Number.isFinite(left[2]) || !Number.isFinite(right[2])) return null;
    // Allow only export rounding. Clamping an invalid FCD observation to a
    // lane endpoint would otherwise make a bad track appear to pass the audit.
    if (left[2] < -0.05 || left[2] > a.length + 0.05 ||
        right[2] < -0.05 || right[2] > b.length + 0.05) return null;
    const start = Math.min(a.arc, Math.max(0, left[2] * a.scale));
    const end = Math.min(b.arc, Math.max(0, right[2] * b.scale));
    const budget = (right[0] - left[0]) * maxSpeed + 0.5; // allow sample rounding
    if (a !== b && a.edge != null && a.edge === b.edge) {
      // Blend positions at the same longitudinal fraction, not a chord across
      // the bend. The car still points down the road during a lane change.
      const u = start / a.arc, v = end / b.arc, progress = lerp(u, v, f);
      const travel = (v - u) * (a.arc + b.arc) / 2;
      if (!sameGrade(a, b) || travel < -0.5 || travel > budget) return null;
      if (a.index != null && b.index != null && Math.abs(a.index - b.index) !== 1) return null;
      const p = along(a, progress * a.arc), q = along(b, progress * b.arc);
      const maxWidth = Math.max(a.width ?? 3.2, b.width ?? 3.2);
      if (Math.hypot(p.x - q.x, p.y - q.y) > maxWidth * 1.5 || Math.cos(p.angle - q.angle) < 0.5) return null;
      return { change: mixPose(p, q, f * f * (3 - 2 * f)) };
    }
    const path = pathBetween(a, b, budget - (a.arc - start) - end);
    if (!path) return glide ? sideStep(a, b, start, end, budget, f) : null;
    const finish = path.length - b.arc + end;
    if (finish - start > budget || finish - start < -0.5) return null;
    return { path, d: lerp(start, finish, f) };
  }

  function locate(track, t) {
    if (!track?.length || !Number.isFinite(t) || t < track[0][0] || t > track.at(-1)[0]) return null;
    let lo = 0, hi = track.length;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (track[mid][0] <= t) lo = mid;
      else hi = mid;
    }
    const a = track[lo], b = t === a[0] ? a : track[hi];
    if (!b) return null;
    const state = interval(a, b, a === b ? 0 : (t - a[0]) / (b[0] - a[0]));
    if (state) state.index = lo;
    return state;
  }

  // Walk back over earlier *observed* connections for short junction lanes.
  // At a spawn/teleport we have no history, so use the initial lane tangent.
  function behind(track, index, path, d) {
    while (d < 0 && index > 0) {
      const first = path.lanes[0];
      while (index > 0 && track[index - 1][1] === first.id) index--;
      if (!index) break;
      const prev = interval(track[index - 1], track[index], 1);
      if (!prev?.path) break;
      path = prev.path;
      d += path.length - first.arc;
      index--;
    }
    if (d >= 0) return onPath(path, d);
    const p = along(path.lanes[0], 0);
    return { x: p.x + d * Math.cos(p.angle), y: p.y + d * Math.sin(p.angle) };
  }

  function at(track, t) {
    const state = locate(track, t);
    return state ? state.change ?? onPath(state.path, state.d) : null;
  }

  function vehicleAt(track, t, length = 4.6, width = 1.8) {
    const state = locate(track, t);
    if (!state) return null;
    const p = state.change ?? onPath(state.path, state.d);
    if (!state.change) {
      const rear = behind(track, state.index, state.path, state.d - length);
      if (Math.hypot(p.y - rear.y, p.x - rear.x) > EPS) p.angle = Math.atan2(p.y - rear.y, p.x - rear.x);
    }
    if (glide) {
      const { x, y, turn } = drift(track, state.index, t);
      p.x += x; p.y += y; p.angle += turn;
    }
    // The rigid body is anchored to the observed front bumper. lane and s
    // continue to refer to that bumper; x and y now refer to the centre.
    p.x -= length * 0.5 * Math.cos(p.angle);
    p.y -= length * 0.5 * Math.sin(p.angle);
    p.length = length; p.width = width;
    return p;
  }

  return { pose, at, vehicleAt };
}

function box(p, index, clearance) {
  const c = Math.cos(p.angle), s = Math.sin(p.angle);
  const h = ((p.length ?? 4.6) + clearance) / 2, w = ((p.width ?? 1.8) + clearance) / 2;
  const dx = Math.abs(c) * h + Math.abs(s) * w, dy = Math.abs(s) * h + Math.abs(c) * w;
  return { index, level: p.level, x: p.x, y: p.y, c, s, h, w,
    left: p.x - dx, right: p.x + dx, bottom: p.y - dy, top: p.y + dy };
}

// Separating-axis test on the two body axes of each car. Mere contact is OK.
function intersects(a, b) {
  if (!sameGrade(a, b) || a.top <= b.bottom || a.bottom >= b.top) return false;
  const dx = a.x - b.x, dy = a.y - b.y;
  const dot = Math.abs(a.c * b.c + a.s * b.s), cross = Math.abs(a.c * b.s - a.s * b.c);
  return Math.abs(dx * a.c + dy * a.s) < a.h + b.h * dot + b.w * cross - EPS &&
    Math.abs(dy * a.c - dx * a.s) < a.w + b.w * dot + b.h * cross - EPS &&
    Math.abs(dx * b.c + dy * b.s) < b.h + a.h * dot + a.w * cross - EPS &&
    Math.abs(dy * b.c - dx * b.s) < b.w + a.w * dot + a.h * cross - EPS;
}

export function overlaps(a, b, clearance = 0) {
  return !!a && !!b && intersects(box(a, 0, clearance), box(b, 1, clearance));
}

// Sweep on X before testing full oriented boxes. Indices refer to the input.
export function findOverlaps(vehicles, clearance = 0) {
  const boxes = [], pairs = [];
  vehicles.forEach((p, i) => { if (p) boxes.push(box(p, i, clearance)); });
  boxes.sort((a, b) => a.left - b.left);
  for (let i = 0; i < boxes.length; i++) {
    const a = boxes[i];
    for (let j = i + 1; j < boxes.length && boxes[j].left < a.right; j++) {
      const b = boxes[j];
      if (intersects(a, b)) pairs.push([Math.min(a.index, b.index), Math.max(a.index, b.index)]);
    }
  }
  return pairs;
}
