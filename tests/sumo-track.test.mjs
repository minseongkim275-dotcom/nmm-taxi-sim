import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";
import { readReplay } from "../traffic/replay.mjs";
import { at, createTracks, pieces } from "../recording/track.mjs";

const folder = new URL("../sumo/", import.meta.url), meta = await readReplay(folder, "meta");
const page = { window: {} };
vm.runInNewContext(await readFile(new URL("links.js", folder), "utf8"), page);
const links = page.window.SUMO_LINKS;
const metres = (a, b) => Math.hypot((a[0] - b[0]) * Math.cos(a[1] * Math.PI / 180), a[1] - b[1]) * 111320;

function offLine(p, a, b) {
  const k = Math.cos(a[1] * Math.PI / 180), x = (b[0] - a[0]) * k, y = b[1] - a[1], u = (p[0] - a[0]) * k, v = p[1] - a[1];
  const f = Math.max(0, Math.min(1, (u * x + v * y) / (x * x + y * y || 1)));
  return Math.hypot(u - f * x, v - f * y) * 111320;
}

const east = 1 / (111320 * Math.cos(37.5 * Math.PI / 180)), p = (x, y) => [127 + x * east, 37.5 + y / 111320];
const edges = [[100, [p(0, 0), p(100, 0)]], [100, [p(120, 20), p(120, 120)]]];

test("a turn follows the junction instead of cutting the corner", () => {
  const { expand } = createTracks(edges, { "0,1": [p(120, 0)] });
  const car = expand([[0, 0, 80], [6, 1, 20]]);
  assert.ok(metres(at(car, 3).pos, p(120, 0)) < .1);
  assert.ok(metres(at(car, 6).pos, p(120, 40)) < .1);
  assert.equal(pieces(car).length, 1);
});

test("a bend inside one road is followed", () => {
  const { expand } = createTracks([[200, [p(0, 0), p(100, 0), p(100, 100)]]], {});
  assert.ok(metres(at(expand([[0, 0, 50], [10, 0, 150]]), 5).pos, p(100, 0)) < .1);
});

test("a car with no known road between two records is hidden, not flown across", () => {
  const { expand } = createTracks(edges, {});
  const car = expand([[0, 0, 0], [5, 0, 80], [65, 1, 20], [70, 1, 60]]);
  assert.ok(at(car, 5));
  assert.equal(at(car, 30), null);
  assert.ok(metres(at(car, 65).pos, p(120, 40)) < .1);
  assert.deepEqual(pieces(car).map(x => [x.ts[0], x.ts.at(-1)]), [[0, 5], [65, 70]]);
  assert.deepEqual(pieces(car, 10, 68).map(x => [x.ts[0], x.ts.at(-1)]), [[65, 68]]);
});

test("the last record keeps its place when a car stands still", () => {
  const { expand } = createTracks(edges, {});
  const car = expand([[0, 0, 0], [5, 0, 50], [9, 0, 50]]);
  assert.ok(metres(at(car, 9).pos, p(50, 0)) < .1);
  assert.ok(Math.abs(at(car, 9).hd - 90) < .1);
});

for (const key of meta.keys) {
  test(`every step of ${key} stays on a road or a junction`, async () => {
    const run = await readReplay(folder, key), { expand } = createTracks(meta.edges, links);
    let missing = 0, moves = 0;
    const lines = new Map();
    const onRoad = (point, line) => line.some((q, j) => j && offLine(point, line[j - 1], q) < .5);
    for (const kf of [...run.taxis.map(x => x.kf), ...run.bg]) {
      const full = expand(kf);
      assert.ok(full.ts.length === full.path.length && full.ts.every((t, i) => !i || t >= full.ts[i - 1]));
      let step = 0;
      for (let i = 1; i < kf.length; i++) {
        const [t0, a] = kf[i - 1], [t1, b] = kf[i], id = `${a},${b}`;
        moves += a !== b;
        if (a !== b && !links[id]) { missing++; assert.equal(at(full, (t0 + t1) / 2), null); continue; }
        if (!lines.has(id)) lines.set(id, a === b ? meta.edges[a][1] : [...meta.edges[a][1], ...links[id], ...meta.edges[b][1]]);
        if (step++ % 7 === 0) assert.ok(onRoad(at(full, (t0 + t1) / 2).pos, lines.get(id)), `${id} ${t0}`);
      }
    }
    assert.ok(missing / moves < .01, `${missing} / ${moves}`);
  });
}
