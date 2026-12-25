import test from "node:test";
import assert from "node:assert/strict";
import { createGeometry, overlaps, findOverlaps } from "../street/geometry.mjs";
import { auditStreet } from "../scripts/audit-street.mjs";

function near(a, b, tol = 1e-8) {
  assert.ok(Math.abs(a - b) < tol, `${a} should equal ${b}`);
}

test("lane metres scale to true polyline arc length, skipping duplicate vertices", () => {
  const g = createGeometry([
    { length: 20, points: [[0, 0], [0, 0], [3, 4], [3, 9], [3, 9]] },
    { length: 0, points: [[1, 2], [1, 2]] },
  ]);
  const p = g.pose(0, 5);
  near(p.x, 1.5); near(p.y, 2); near(p.angle, Math.atan2(4, 3));
  near(g.pose(0, 24).s, 20);
  near(g.pose(0, -2).s, 0);
  const track = [[1, 0, 0], [2, 0, 20]];
  const q = g.at(track, 1.75);
  near(q.x, 3); near(q.y, 6.5); near(q.angle, Math.PI / 2);
  assert.equal(g.pose(1, 0), null);
  assert.equal(g.pose(42, 1), null);
  assert.equal(g.at(track, 0.99), null);
  assert.equal(g.at(track, 2.01), null);
  assert.equal(g.at([], 0), null);
  assert.equal(g.at([[0, 0, 22]], 0), null); // never hide corrupt data by clamping
  near(g.at([[0, 0, 20.002]], 0).s, 20);
});

const turn = [
  { points: [[0, 0], [10, 0]], next: [1, 4] },
  { points: [[10, 0], [11, 0]], next: [2] },
  { points: [[11, 0], [11, 3]], next: [3] },
  { points: [[11, 3], [11, 30]] },
  { points: [[10, 0], [11, 0], [15, 3], [11, 3]], next: [3] },
];

test("follows directed junction internals with no chord through a city block", () => {
  const g = createGeometry(turn);
  const track = [[0, 0, 8], [1, 3, 4]]; // ten metres, including two internal lanes
  const p = g.at(track, 0.4);
  assert.equal(p.lane, 2); near(p.x, 11); near(p.y, 1);
  near(g.at(track, 0.1).x, 9);
  near(g.at(track, 0.9).y, 6);
  assert.equal(g.at(track, 1).lane, 3);
  assert.equal(g.at([[0, 3, 4], [1, 0, 8]], 0.5), null);
  // A cached path must still obey the speed limit on a later sample.
  assert.equal(g.at([[0, 0, 8], [.1, 3, 4]], .05), null);
});

test("vehicle centre retains front anchor and yaw through internal lanes and stops", () => {
  const g = createGeometry(turn);
  const track = [[0, 0, 9], [.2, 1, .5], [.4, 2, 1], [.6, 2, 1], [.8, 2, 1]];
  const p = g.vehicleAt(track, .8, 4, 1.75);
  near(p.angle, Math.atan2(1, 3));
  near(p.x + 2 * Math.cos(p.angle), 11);
  near(p.y + 2 * Math.sin(p.angle), 1);
  assert.equal(p.lane, 2); near(p.s, 1); near(p.length, 4); near(p.width, 1.75);
  const first = g.vehicleAt([[0, 0, 1]], 0);
  near(first.x, -1.3); near(first.y, 0);
  assert.equal(g.vehicleAt(track, 1), null);
});

test("disconnected jumps disappear, small end-point gaps stay continuous", () => {
  const g = createGeometry([
    { points: [[0, 0], [10, 0]], next: [1, 2] },
    { points: [[10.2, 0], [15, 0]] },
    { points: [[16, 0], [20, 0]] },
    { points: [[10, 0], [10, -10]] },
  ]);
  near(g.at([[0, 0, 9], [1, 1, 1]], .5).x, 10.1);
  for (const target of [2, 3, 100]) {
    const track = [[0, 0, 9], [1, target, 2]];
    near(g.at(track, 0).x, 9);
    assert.equal(g.at(track, .5), null);
    assert.equal(g.vehicleAt(track, .5), null);
  }
  assert.equal(g.at([[0, 0, 9], [.5, 0, 1]], .25), null);
});

test("only adjacent lanes on the same road with matching direction can blend", () => {
  const g = createGeometry([
    { edge: "east", points: [[0, 0], [40, 0]] },
    { edge: "east", points: [[0, 3.2], [40, 3.2]] },
    { edge: "east", points: [[0, 6.4], [40, 6.4]] },
    { edge: "east", points: [[40, 3.2], [0, 3.2]] },
    { edge: "west", points: [[0, 3.2], [40, 3.2]] },
  ]);
  const p = g.vehicleAt([[0, 0, 16], [.5, 1, 24]], .25);
  near(p.x, 17.7); near(p.y, 1.6); near(p.angle, 0);
  for (const lane of [2, 3, 4]) assert.equal(g.at([[0, 0, 16], [.5, lane, 24]], .25), null);
});

test("oriented boxes distinguish crossings, overpasses, bumper contact and clearance", () => {
  const a = { x: 0, y: 0, angle: 0, length: 4, width: 2, level: 0 };
  const b = { ...a, x: 2.5, angle: Math.PI / 2 };
  assert.ok(overlaps(a, b));
  assert.equal(overlaps(a, { ...b, level: 1 }), false);
  assert.equal(overlaps(a, { ...a, x: 4 }), false);
  assert.ok(overlaps(a, { ...a, x: 4.1 }, .2));
  const diagonal = { ...a, angle: Math.PI / 4 };
  assert.equal(overlaps(diagonal, { ...diagonal, x: -1.5, y: 1.5 }), false);
  assert.deepEqual(findOverlaps([b, null, a, { ...a, x: 22 }]), [[0, 2]]);
});

test("sweep pruning never drops a rotated pair or renumbers vehicles", () => {
  const cars = Array.from({ length: 100 }, (_, i) => ({
    x: (i * 37) % 40, y: (i * 17) % 23, angle: i * .71,
    length: 3 + i % 4, width: 1.7 + (i % 3) / 10, level: i % 2,
  }));
  const expected = [];
  for (let i = 0; i < cars.length; i++) {
    for (let j = i + 1; j < cars.length; j++) {
      if (overlaps(cars[i], cars[j], .25)) expected.push([i, j]);
    }
  }
  assert.deepEqual(findOverlaps(cars, .25).sort(), expected.sort());
});

test("the offline audit checks between samples and uses recorded front offsets", () => {
  const roads = [
    { points: [[-10, 0], [10, 0]], width: 3.2, level: 0 },
    { points: [[0, -10], [0, 10]], width: 3.2, level: 0 },
  ];
  const replay = { lanes: roads, start: 0, end: 1, step: 1, vehicles: [
    { id: "east", kind: "taxi", track: [[0, 0, 6.3], [1, 0, 18.3]] },
    { id: "north", kind: "car", track: [[0, 1, 6.3], [1, 1, 18.3]] },
  ] };
  const result = auditStreet(replay);
  assert.equal(result.ok, false);
  assert.equal(result.frames, 3);
  assert.equal(result.active_poses, 6);
  assert.equal(result.overlap_pairs, 1);
  assert.equal(result.overlap_frames, 1);
  assert.equal(result.off_lane_poses, 0);
  assert.equal(result.unusable_poses, 0);
  assert.equal(result.examples.overlaps[0].t, .5);
  roads[1].level = 1;
  assert.equal(auditStreet(replay).ok, true);
});

test("audit rejects missing paths and drivable-envelope gaps, ignores time outside lifetime", () => {
  const lanes = [
    { points: [[0, 0], [10, 0]], width: 1, next: [1] },
    { points: [[11.4, 0], [20, 0]], width: 1 },
    { points: [[0, 0], [20, 0]], width: 3.2 }, // Not connected to either lane.
  ];
  const replay = { lanes, start: 0, end: 3, step: 1, vehicles: [
    { id: "taxi", kind: "taxi", track: [[1, 0, 9], [2, 1, 1]] },
  ] };
  const outside = auditStreet(replay);
  assert.equal(outside.active_poses, 3);
  assert.equal(outside.off_lane_poses, 1);
  assert.equal(outside.max_centerline_distance_m, .7);
  lanes[0].next = [];
  const broken = auditStreet(replay);
  assert.equal(broken.ok, false);
  assert.equal(broken.unusable_poses, 1);
  assert.equal(broken.examples.unusable[0].t, 1.5);
});

test("body audit permits longitudinal entry overhang and follows short connecting lanes", () => {
  const lanes = [
    { points: [[0, 0], [10, 0]], width: 3.4, next: [1] },
    { points: [[10, 0], [10.5, 0]], width: 3.4, next: [2] },
    { points: [[10.5, 0], [20, 0]], width: 3.4 },
  ];
  const replay = { lanes, start: 0, end: 2, step: 1, vehicles: [
    { id: "taxi", kind: "taxi", track: [[0, 0, .5], [1, 2, .3], [2, 2, 9.5]] },
  ] };
  const inside = auditStreet(replay);
  assert.equal(inside.off_road_bodies, 0);
  assert.equal(inside.ok, true);
  // Narrowing the first lane puts both front and rear corners outside while
  // leaving the bumper midpoint on the lane centre. The adjoining lane is
  // not a new network entrance, so rear corners must still fit the first lane.
  lanes[0].width = 1.2;
  const clipped = auditStreet(replay);
  assert.equal(clipped.off_lane_poses, 0);
  assert.equal(clipped.off_road_bodies, 3);
  assert.equal(clipped.ok, false);
  assert.equal(clipped.examples.off_road.find(x => x.t === 1).corner, "rear_left");
});

test("a car cutting a sharp bend fails containment despite a valid front point", () => {
  const result = auditStreet({
    lanes: [
      { points: [[0, 0], [10, 0], [10, 10]], width: 2.2, level: 0 },
      { points: [[0, 0], [10, 0], [10, 10]], width: 8, level: 1 },
    ],
    start: 0, end: 0, step: .5,
    vehicles: [{ id: "sharp", kind: "car", track: [[0, 0, 12.3]] }],
  });
  assert.equal(result.off_lane_poses, 0);
  assert.equal(result.off_road_bodies, 1);
  assert.equal(result.examples.off_road[0].id, "sharp");
  assert.equal(result.ok, false);
});

test("audit measures pedestrian discs against oriented bodies at intermediate frames", () => {
  const replay = { lanes: [{ points: [[0, -10], [0, 10]] }], start: 0, end: 1, step: 1,
    vehicles: [{ id: "taxi", kind: "taxi", track: [[0, 0, 6.3], [1, 0, 18.3]] }],
    persons: [{ id: "walker", track: [[0, 1.1, 0, 0], [1, 1.1, 0, 0]] }] };
  const hit = auditStreet(replay);
  assert.equal(hit.pedestrian_poses, 3);
  assert.equal(hit.vehicle_pedestrian_overlaps, 1);
  assert.equal(hit.examples.vehicle_pedestrian[0].t, .5);
  assert.equal(hit.ok, false);
  replay.persons[0].track = [[0, 1.15, 0, 0], [1, 1.15, 0, 0]];
  assert.equal(auditStreet(replay).ok, true); // just touching
  replay.persons[0].track = [[0, -4, 0, 0], [1, 4, 0, 0]];
  assert.equal(auditStreet(replay).ok, true); // discrete SUMO waiting slot, not a high-speed walk
});

test("crossing audit counts entries, excludes unknown starts and allows clearing on red", () => {
  const replay = { lanes: [{ points: [[0, 0], [10, 0]] }], start: 0, end: 2, step: .5,
    vehicles: [{ id: "taxi", track: [[0, 0, 5], [2, 0, 5]] }],
    phases: [[1, "rrrrrrrrrrG"], [3, "rrrrrrrrrrr"]],
    persons: [
      { id: "already", track: [[1, 1, 6, 1], [1.5, 1, 7, 1]] },
      { id: "green", track: [[0, 2, 6, 0], [.5, 2, 7, 1], [1, 2, 8, 1]] },
    ] };
  const valid = auditStreet(replay);
  assert.equal(valid.crossing_entries, 1);
  assert.equal(valid.unknown_entries, 1);
  assert.equal(valid.non_green_entries, 0);
  assert.equal(valid.ok, true);
  replay.persons.push({ id: "late", track: [[.5, 3, 6, 0], [1, 3, 7, 1], [1.5, 3, 8, 1]] });
  const violation = auditStreet(replay);
  assert.equal(violation.crossing_entries, 2);
  assert.equal(violation.non_green_entries, 1);
  assert.equal(violation.examples.non_green[0].id, "late");
  assert.equal(violation.ok, false);
});

test("a lane change on the same step as a turn stays visible and reaches both observations", () => {
  const lanes = [
    { edge: "in", index: 0, points: [[0, 0], [20, 0]] },
    { edge: "in", index: 1, points: [[0, 3.2], [20, 3.2]], next: [2] },
    { edge: "out", index: 1, points: [[20, 3.2], [40, 3.2]] },
  ];
  const track = [[0, 0, 16], [.5, 2, 4]];
  assert.equal(createGeometry(lanes).at(track, .25), null);
  const g = createGeometry(lanes, { glide: 3 });
  near(g.at(track, 0).y, 0);
  near(g.at(track, .5).y, 3.2);
  const middle = g.at(track, .25);
  near(middle.x, 20); near(middle.y, 1.6);
});

test("glide spreads a lane change over the distance driven and never moves a standing car sideways", () => {
  const lanes = [0, 1].map(index => ({ edge: "e", index, points: [[0, index * 3.2], [200, index * 3.2]] }));
  const g = createGeometry(lanes, { glide: 3 });
  const drive = Array.from({ length: 13 }, (_, i) => [i / 2, i < 6 ? 0 : 1, 10 + i * 5]);
  const ys = Array.from({ length: 61 }, (_, i) => g.vehicleAt(drive, i / 10).y);
  assert.ok(ys.every((y, i) => !i || Math.abs(y - ys[i - 1]) < .35));
  near(ys[0], 0); near(ys[60], 3.2);
  const stopped = [[0, 0, 50], [5, 0, 50], [5.5, 1, 50.5], [9, 1, 50.5]];
  near(g.vehicleAt(stopped, 3).y, 0);
});
