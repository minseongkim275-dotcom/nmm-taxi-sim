import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";

test("every trip of the quick 3D view has a road to follow in each direction", async () => {
  const page = { window: {} };
  for (const name of ["data.js", "routes.js"]) vm.runInNewContext(await readFile(new URL(`../${name}`, import.meta.url), "utf8"), page);
  const { zones, dests } = page.window.SIM.game, routes = page.window.SIM_ROUTES, places = [...zones, ...dests];
  const metres = (a, p) => Math.hypot((a[0] - p.lon) * Math.cos(p.lat * Math.PI / 180), a[1] - p.lat) * 111320;
  for (let a = 0; a < places.length; a++) for (let b = 0; b < places.length; b++) {
    if (a === b || Math.max(a, b) < zones.length) continue;
    const line = routes[`${a}-${b}`];
    assert.ok(line?.length > 1, `${a}-${b}`);
    assert.ok(metres(line[0], places[a]) < 600 && metres(line.at(-1), places[b]) < 600, `${a}-${b} ${metres(line[0], places[a])} ${metres(line.at(-1), places[b])}`);
  }
});
