import test from "node:test";
import assert from "node:assert/strict";
import { auditStreet } from "../scripts/audit-street.mjs";

function clip(persons) {
  return {
    lanes: [{ points: [[-10, 0], [10, 0]] }], start: 0, end: 0, step: 1,
    vehicles: [{ id: "taxi", kind: "taxi", track: [[0, 0, 12.3]] }],
    persons: persons.map(([x, y], i) => ({ id: "p" + i, track: [[0, x, y, 0]] })),
  };
}

// Inject a controlled display layout so a future placement fix cannot hide
// an overlap from the audit tests.
function display(offsets) {
  return ({ persons }) => persons.map(({ id, track }, i) => {
    const [, rawX, rawY] = track[0];
    const [dx, dy] = offsets[i];
    return { id, rawX, rawY, x: rawX + dx, y: rawY + dy };
  });
}

test("audit counts raw close pairs independently of display adjustments", () => {
  const data = clip([[0, 4], [.2, 4], [.4, 4]]);
  const stats = auditStreet(data, display([[-.3, 0], [0, 0], [.3, 0]]));
  assert.equal(stats.pedestrian_radius_m, .25);
  assert.equal(stats.raw_pedestrian_overlap_pairs, 3);
  assert.equal(stats.pedestrian_overlap_pairs, 0); // exactly tangent
  assert.equal(stats.pedestrian_overlap_frames, 0);
  assert.equal(stats.max_pedestrian_adjustment_m, .3);
  assert.equal(stats.ok, true);
});

test("several painted people overlapping in one frame fail the audit once per pair", () => {
  const data = clip([[0, 4], [1, 4], [2, 4]]);
  const stats = auditStreet(data, display([[1, 0], [0, 0], [-1, 0]]));
  assert.equal(stats.raw_pedestrian_overlap_pairs, 0);
  assert.equal(stats.pedestrian_overlap_pairs, 3);
  assert.equal(stats.pedestrian_overlap_frames, 1);
  assert.equal(stats.ok, false);
});

test("both original and display-only vehicle contacts fail independently", () => {
  const movedIn = auditStreet(clip([[0, 1.15]]), display([[0, -.05]]));
  assert.equal(movedIn.vehicle_pedestrian_overlaps, 0);
  assert.equal(movedIn.display_vehicle_pedestrian_overlaps, 1);
  assert.equal(movedIn.ok, false);
  const movedOut = auditStreet(clip([[0, 1.1]]), display([[0, .05]]));
  assert.equal(movedOut.vehicle_pedestrian_overlaps, 1);
  assert.equal(movedOut.display_vehicle_pedestrian_overlaps, 0);
  assert.equal(movedOut.ok, false);
});

test("a missing person or changed raw coordinates cannot silently hide a contact", () => {
  const data = clip([[0, 1]]);
  assert.throws(() => auditStreet(data, () => []), /pedestrian.*p0/i);
  const wrong = () => [{ id: "p0", rawX: 0, rawY: 4, x: 0, y: 4 }];
  assert.throws(() => auditStreet(data, wrong), /pedestrian.*p0/i);
});

test("actual playback reports a raw overlap between samples and separates the displayed pair", () => {
  const data = clip([[-1, 4], [1, 4]]);
  data.end = 1;
  data.vehicles[0].track.push([1, 0, 12.3]);
  data.persons[0].track.push([1, 1, 4, 0]);
  data.persons[1].track.push([1, -1, 4, 0]);
  const stats = auditStreet(data);
  assert.equal(stats.frames, 3);
  assert.equal(stats.pedestrian_poses, 6);
  assert.equal(stats.raw_pedestrian_overlap_pairs, 1);
  assert.equal(stats.pedestrian_overlap_pairs, 0);
  assert.ok(stats.max_pedestrian_adjustment_m >= .25);
  assert.equal(stats.ok, true);
});
