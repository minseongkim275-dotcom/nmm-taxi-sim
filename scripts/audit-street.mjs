// Offline playback audit. Test the same vehicle poses used by the canvas,
// independently projecting their reconstructed front bumpers onto lane shapes.
import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { createGeometry, findOverlaps } from "../street/geometry.mjs";
import { signal } from "../street/scene.mjs";
import { pedestriansAt, personAt, PERSON_RADIUS as RADIUS } from "../street/pedestrians.mjs";

const LENGTH = 4.6, WIDTH = 1.8;
const REACH = Math.hypot(LENGTH / 2, WIDTH / 2) + RADIUS;
const PAIR_LIMIT_SQ = (2 * RADIUS) ** 2 - 1e-9;
const rounded = n => Number(n.toFixed(6));

function distanceToLine(x, y, points) {
  let min = Infinity;
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1], b = points[i], dx = b[0] - a[0], dy = b[1] - a[1];
    const ax = x - a[0], ay = y - a[1], sq = dx * dx + dy * dy;
    const f = sq ? Math.max(0, Math.min(1, (ax * dx + ay * dy) / sq)) : 0;
    min = Math.min(min, (ax - f * dx) ** 2 + (ay - f * dy) ** 2);
  }
  return Math.sqrt(min);
}

function snapshot(vehicle, pose) {
  return { id: vehicle.id, kind: vehicle.kind, lane: pose.lane, s: rounded(pose.s),
    x: rounded(pose.x), y: rounded(pose.y), angle: rounded(pose.angle) };
}

// Build the drivable corridor for a vehicle anchored to each lane. A rear
// corner can be several internal links behind the front bumper. At a network
// cut the road continues straight for one body length, with unchanged width.
function corridors(lanes) {
  const incoming = lanes.map(() => []), outgoing = lanes.map(lane => lane.next ?? []);
  outgoing.forEach((next, i) => {
    for (const j of next) {
      if (!lanes[j]) throw new Error(`Unknown lane link ${i} → ${j}`);
      incoming[j].push(i);
    }
  });
  const reach = Math.hypot(LENGTH, WIDTH / 2);
  const strips = lanes.map(({ points, width = 3.2 }, i) => {
    const line = [...points];
    const extension = (a, b) => {
      const dx = a[0] - b[0], dy = a[1] - b[1], f = reach / (Math.hypot(dx, dy) || 1);
      return [a[0] + dx * f, a[1] + dy * f];
    };
    const arc = points.slice(1).reduce((s, p, n) =>
      s + Math.hypot(p[0] - points[n][0], p[1] - points[n][1]), 0);
    if (!incoming[i].length) line.unshift(extension(points[0], points[1]));
    if (!outgoing[i].length) line.push(extension(points.at(-1), points.at(-2)));
    return { line, halfWidth: width / 2, arc };
  });
  return lanes.map((_, i) => {
    const indices = new Set([i]);
    for (const graph of [incoming, outgoing]) {
      const seen = new Map([[i, 0]]);
      function visit(from, distance) {
        for (const j of graph[from]) {
          if (distance >= (seen.get(j) ?? Infinity)) continue;
          seen.set(j, distance);
          indices.add(j);
          if (distance + strips[j].arc < reach) visit(j, distance + strips[j].arc);
        }
      }
      visit(i, 0);
    }
    return Array.from(indices, j => strips[j]);
  });
}

const corners = [[1, 1, "front_left"], [1, -1, "front_right"], [-1, 1, "rear_left"], [-1, -1, "rear_right"]];
function outsideCorner(body, c, s, corridor) {
  for (const [forward, left, corner] of corners) {
    const x = body.x + (forward * LENGTH * c - left * WIDTH * s) / 2;
    const y = body.y + (forward * LENGTH * s + left * WIDTH * c) / 2;
    let excess = Infinity;
    for (const strip of corridor) {
      excess = Math.min(excess, distanceToLine(x, y, strip.line) - strip.halfWidth);
      if (excess <= 1e-6) break;
    }
    if (excess > 1e-6) return { corner, corner_xy: [rounded(x), rounded(y)], excess_m: rounded(excess) };
  }
  return null;
}

function checkCrossings(stats, persons, phases, start, end) {
  for (const { id, track } of persons) {
    if (!track?.length || track.some(([t, x, y], i) =>
      ![t, x, y].every(Number.isFinite) || (i && t <= track[i - 1][0]))) {
      throw new Error(`Invalid samples for pedestrian ${id}`);
    }
    for (let i = 0; i < track.length; i++) {
      const [t, , , crossing] = track[i];
      if (t < start || t > end || !crossing || track[i - 1]?.[3]) continue;
      // A clip can start mid-crossing. There is no observed entry to judge.
      if (!i) { stats.unknown_entries++; continue; }
      if (!phases?.length || phases.some(([seconds, state]) => !(seconds > 0) || !state?.[10])) {
        throw new Error("Missing pedestrian signal at link 10");
      }
      const { color } = signal(phases, t, 10);
      stats.crossing_entries++;
      if (color === "G" || color === "g") continue;
      stats.non_green_entries++;
      if (stats.examples.non_green.length < 10) stats.examples.non_green.push({ id, t, color });
    }
  }
}

function touchesBody(px, py, b) {
  const x = px - b.x, y = py - b.y;
  if (x * x + y * y > REACH * REACH) return false;
  // In body coordinates the nearest point lies on a side or corner.
  const c = Math.cos(b.angle), s = Math.sin(b.angle);
  const dx = Math.max(0, Math.abs(x * c + y * s) - LENGTH / 2);
  const dy = Math.max(0, Math.abs(y * c - x * s) - WIDTH / 2);
  return dx * dx + dy * dy < RADIUS * RADIUS - 1e-9;
}

function checkPedestrians(stats, persons, people, bodies, owners, t) {
  let visible = 0;
  for (const { id, track } of persons) {
    const raw = personAt(track, t);
    if (!raw) continue;
    const p = people[visible++];
    if (p?.id !== id || p.rawX !== raw.x || p.rawY !== raw.y)
      throw new Error(`Missing or altered pedestrian ${id} at ${t}`);
    for (let i = 0; i < bodies.length; i++) {
      if (!touchesBody(raw.x, raw.y, bodies[i])) continue;
      stats.vehicle_pedestrian_overlaps++;
      if (stats.examples.vehicle_pedestrian.length < 10) stats.examples.vehicle_pedestrian.push({
        t, person: { id, x: rounded(raw.x), y: rounded(raw.y) }, vehicle: snapshot(owners[i], bodies[i]),
      });
    }
  }
  if (visible !== people.length) throw new Error(`Unexpected pedestrian at ${t}`);
  stats.pedestrian_poses += visible;
  addPedestrianLayoutStats(stats, people, bodies, owners, t);
}

// This part can also populate just the new display fields of an existing report.
export function addPedestrianLayoutStats(stats, people, bodies, owners, t) {
  const examples = stats.examples;
  const before = stats.pedestrian_overlap_pairs;
  for (let k = 0; k < people.length; k++) {
    const { id, rawX, rawY, x, y } = people[k];
    if (![rawX, rawY, x, y].every(Number.isFinite)) throw new Error(`Invalid pedestrian position for ${id} at ${t}`);
    const adjustment = Math.hypot(x - rawX, y - rawY);
    stats.max_pedestrian_adjustment_m = Math.max(stats.max_pedestrian_adjustment_m, adjustment);
    // Count unordered pairs once per sampled frame, independently of the layout solver.
    for (let j = 0; j < k; j++) {
      const p = people[j];
      if ((rawX - p.rawX) ** 2 + (rawY - p.rawY) ** 2 < PAIR_LIMIT_SQ) stats.raw_pedestrian_overlap_pairs++;
      if ((x - p.x) ** 2 + (y - p.y) ** 2 >= PAIR_LIMIT_SQ) continue;
      stats.pedestrian_overlap_pairs++;
      if (examples.pedestrian.length < 10) examples.pedestrian.push({
        t, a: p.id, b: id, distance_m: rounded(Math.hypot(x - p.x, y - p.y)),
      });
    }
    for (let i = 0; i < bodies.length; i++) {
      const b = bodies[i];
      if (!touchesBody(x, y, b)) continue;
      stats.display_vehicle_pedestrian_overlaps++;
      if (examples.display_vehicle_pedestrian.length < 10) examples.display_vehicle_pedestrian.push({
        t, person: { id, x: rounded(x), y: rounded(y) }, vehicle: snapshot(owners[i], b),
      });
    }
  }
  if (stats.pedestrian_overlap_pairs > before) stats.pedestrian_overlap_frames++;
}

export function auditStreet(data, layout = pedestriansAt) {
  const { lanes, vehicles, persons = [], phases, start, end, step } = data;
  if (!lanes?.length || !vehicles?.length || ![start, end, step].every(Number.isFinite) ||
      start > end || step <= 0) throw new Error("Invalid lanes, vehicles or time range");
  const g = createGeometry(lanes), roads = corridors(lanes);
  const interval = step / 2, frames = Math.ceil((end - start) / interval - 1e-9) + 1;
  const examples = { unusable: [], off_lane: [], off_road: [], overlaps: [], vehicle_pedestrian: [],
    display_vehicle_pedestrian: [], pedestrian: [], non_green: [] };
  const stats = {
    vehicles: vehicles.length, frames, interval_s: interval, active_poses: 0, unusable_poses: 0,
    off_lane_poses: 0, off_road_bodies: 0, max_centerline_distance_m: 0,
    overlap_pairs: 0, overlap_frames: 0,
    pedestrians: persons.length, pedestrian_radius_m: RADIUS, pedestrian_poses: 0,
    raw_pedestrian_overlap_pairs: 0, pedestrian_overlap_pairs: 0, pedestrian_overlap_frames: 0,
    max_pedestrian_adjustment_m: 0, vehicle_pedestrian_overlaps: 0, display_vehicle_pedestrian_overlaps: 0,
    crossing_entries: 0, non_green_entries: 0, unknown_entries: 0, examples,
  };
  checkCrossings(stats, persons, phases, start, end);
  for (const vehicle of vehicles) {
    if (!vehicle.track?.length || vehicle.track.some(([t, lane, s], i, track) =>
      !Number.isFinite(t) || !Number.isInteger(lane) || !Number.isFinite(s) || (i && t <= track[i - 1][0]))) {
      throw new Error(`Invalid samples for vehicle ${vehicle.id}`);
    }
  }
  const pending = [...vehicles].sort((a, b) => a.track[0][0] - b.track[0][0]);
  const active = new Set();
  let next = 0;
  for (let k = 0; k < frames; k++) {
    const t = Math.min(end, Number((start + k * interval).toFixed(9)));
    while (next < pending.length && pending[next].track[0][0] <= t) active.add(pending[next++]);
    const bodies = [], owners = [];
    for (const vehicle of active) {
      const { track, id } = vehicle;
      if (track.at(-1)[0] < t) {
        active.delete(vehicle);
        continue;
      }
      stats.active_poses++;
      const p = g.vehicleAt(track, t, LENGTH, WIDTH);
      if (!p || ![p.x, p.y, p.angle].every(Number.isFinite)) {
        stats.unusable_poses++;
        if (examples.unusable.length < 10) {
          const i = track.findIndex(sample => sample[0] >= t);
          examples.unusable.push({ t, id, samples: track.slice(Math.max(0, i - 1), i + 1) });
        }
        continue;
      }
      bodies.push(p); owners.push(vehicle);
      const c = Math.cos(p.angle), s = Math.sin(p.angle), corridor = roads[p.lane];
      const x = p.x + LENGTH / 2 * c, y = p.y + LENGTH / 2 * s;
      let distance = Infinity, inside = false;
      // At joins either connected lane's envelope counts. Never substitute
      // an unrelated nearby road (e.g. a flyover).
      for (const strip of corridor) {
        const d = distanceToLine(x, y, strip.line);
        if (d <= strip.halfWidth + 1e-6) inside = true;
        distance = Math.min(distance, d);
        if (distance <= 1e-6) break;
      }
      stats.max_centerline_distance_m = Math.max(stats.max_centerline_distance_m, distance);
      if (!inside) {
        stats.off_lane_poses++;
        if (examples.off_lane.length < 10) examples.off_lane.push({
          t, ...snapshot(vehicle, p), distance_m: rounded(distance),
        });
      }
      const missed = outsideCorner(p, c, s, corridor);
      if (missed) {
        stats.off_road_bodies++;
        if (examples.off_road.length < 10) examples.off_road.push({
          t, ...snapshot(vehicle, p), ...missed,
        });
      }
    }
    if (persons.length) checkPedestrians(stats, persons, layout(data, g, t), bodies, owners, t);
    const pairs = findOverlaps(bodies);
    if (pairs.length) stats.overlap_frames++;
    stats.overlap_pairs += pairs.length;
    for (const [i, j] of pairs) {
      if (examples.overlaps.length === 10) break;
      examples.overlaps.push({
        t, a: snapshot(owners[i], bodies[i]), b: snapshot(owners[j], bodies[j]),
      });
    }
  }
  stats.max_centerline_distance_m = rounded(stats.max_centerline_distance_m);
  stats.max_pedestrian_adjustment_m = rounded(stats.max_pedestrian_adjustment_m);
  // Raw pedestrian proximity is diagnostic. A layout must neither introduce
  // a vehicle contact nor conceal one that was present in the original track.
  stats.ok = stats.active_poses > 0 &&
    !(stats.unusable_poses || stats.off_lane_poses || stats.off_road_bodies || stats.overlap_pairs ||
      stats.vehicle_pedestrian_overlaps || stats.display_vehicle_pedestrian_overlaps ||
      stats.pedestrian_overlap_pairs || stats.non_green_entries);
  return stats;
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  try {
    const file = process.argv[2] ?? new URL("../street/replay.json", import.meta.url);
    const result = auditStreet(JSON.parse(await readFile(file, "utf8")));
    console.log(JSON.stringify(result, null, 2));
    if (!result.ok) process.exitCode = 1;
  } catch (error) {
    console.log(JSON.stringify({ ok: false, error: error.message }));
    process.exitCode = 2;
  }
}
