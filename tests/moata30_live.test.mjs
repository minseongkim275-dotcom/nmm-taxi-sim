import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {
  ChunkStore, assertPart, checkManifest, createLanes, createService, decodeChunk, lanePath,
  poseAt, progress, taxiState, wallClock, zoneCounts
} from "../moata30/live.mjs";

// 0,1: parallel lanes of one road. 2: junction curve. 3: road north. 4: unlinked road.
const net = createLanes({
  lanes: [
    [0, 0, 3.2, 100, [0, 0, 100, 0], 0], [0, 0, 3.2, 100, [0, 3.2, 100, 3.2], 1],
    [1, 1, 3.2, 15, [100, 0, 107, 3, 110, 10], 0], [2, 0, 3.2, 100, [110, 10, 110, 110], 0],
    [3, 0, 3.2, 100, [0, 50, 100, 50], 0]
  ],
  links: [[0, 2, 3], [0, 1]]
});
const near = (a, b, e = 1e-6) => assert.ok(Math.abs(a - b) <= e, `${a} != ${b}`);
const chunk = segments => decodeChunk({start: 100, end: 110, vehicles: [["v", 0, segments]]}).vehicles[0];

test("a crossing follows the recorded curve instead of the chord", () => {
  const path = lanePath(net, 0, 95, 3, 5);
  assert.equal(path.total, 25);
  const v = chunk([[[0, 100], [0, 3], [9500, 500], [250, 250]]]);
  const middle = poseAt(net, v, 100.5, 5, false);
  // Half of the 25 m trip is on the junction lane, below and right of the straight chord.
  assert.ok(middle.x > 104 && middle.y < 4, JSON.stringify(middle));
  assert.equal(lanePath(net, 0, 10, 4, 12), null);
});

test("unlinked samples and separate segments never produce an invented position", () => {
  const bridged = chunk([[[0, 100], [0, 4], [1000, 1200], [50, 50]]]);
  assert.equal(poseAt(net, bridged, 100.5), null);
  const split = chunk([[[0, 100], [0, 0], [1000, 1500], [50, 50]], [[300, 100], [4, 4], [1000, 1500], [50, 50]]]);
  assert.equal(poseAt(net, split, 102), null);
  assert.ok(poseAt(net, split, 100.5));
  near(poseAt(net, split, 103.5, 5, false).y, 50);
});

test("standing vehicles stay put and FCD bumpers become body centres", () => {
  const v = chunk([[[0, 900], [0, 0], [4000, 4000], [0, 0], [4, 4]]]);
  const a = poseAt(net, v, 101), b = poseAt(net, v, 108.7);
  assert.deepEqual([a.x, a.y, a.speed], [b.x, b.y, b.speed]);
  near(a.x, 37.5); near(a.y, -4);
  assert.equal(a.parked, true);
});

test("lane changes are continuous at both samples", () => {
  const v = chunk([[[0, 100, 100], [0, 1, 1], [1000, 2000, 3000], [100, 100, 100]]]);
  near(poseAt(net, v, 100, 5, false).y, 0);
  near(poseAt(net, v, 101 - 1e-7, 5, false).y, 3.2, 1e-4);
  near(poseAt(net, v, 101, 5, false).y, 3.2);
  const y = poseAt(net, v, 100.5, 5, false).y;
  assert.ok(y > .5 && y < 2.7);
  // Seeking backwards resets the forward cursor.
  poseAt(net, v, 101.9);
  near(poseAt(net, v, 100, 5, false).x, 10);
});

test("interpolation is monotone and exact at the samples", () => {
  let last = 0;
  for (let u = 0; u <= 1.0001; u += .05) {
    const s = progress(8, 14, 0, 1, Math.min(1, u));
    assert.ok(s >= last - 1e-9 && s <= 8);
    last = s;
  }
  near(progress(8, 14, 0, 1, 1), 8);
  assert.equal(progress(0, 5, 5, 1, .5), 0);
});

const later = () => {
  const jobs = [];
  const load = (c, signal) => new Promise((resolve, reject) => jobs.push({c, signal, resolve, reject}));
  return {jobs, load};
};
const settle = () => new Promise(resolve => setImmediate(resolve));
const list = [0, 1, 2, 3, 4, 5].map(i => ({file: String(i), start: i * 10, end: i * 10 + 10}));

test("a seek discards late answers and prefetches the neighbour", async () => {
  const {jobs, load} = later();
  const store = new ChunkStore(list, load, {limit: 2});
  assert.equal(store.at(5), null);
  await settle();
  assert.deepEqual(jobs.map(j => j.c.file), ["0", "1"]);
  store.at(45);
  await settle();
  assert.ok(jobs[0].signal.aborted && jobs[1].signal.aborted);
  jobs[0].resolve("old");
  jobs[2].resolve("four");
  await settle();
  assert.equal(store.at(45), "four");
  assert.equal(store.ready.has(0), false);
  jobs[3].resolve("five");
  await settle();
  assert.equal(store.at(50), "five");
  assert.equal(store.at(60), "five");
});

test("a failed chunk is reported once and can be retried", async () => {
  const {jobs, load} = later();
  const store = new ChunkStore(list.slice(0, 1), load);
  store.at(0); await settle();
  jobs[0].reject(Error("404")); await settle();
  assert.equal(store.at(0), null);
  assert.match(store.error(0).message, /404/);
  await settle();
  assert.equal(jobs.length, 1);
  store.retry(); store.at(0); await settle();
  jobs[1].resolve("ok"); await settle();
  assert.equal(store.at(0), "ok");
});

test("one taxi serves a second trip; seeking back restores the first", () => {
  const at = createService([
    [10, "requested", null, "r1", null, null], [12, "assigned", "t", "r1", 1, "A"],
    [20, "passenger_arrived", null, "r1", null, "A"], [30, "at_curb", "t", "r1", 1, "A"],
    [31, "boarded", "t", "r1", 1, "A"], [61, "departed", "t", "r1", 1, "A"],
    [90, "dropped", "t", "r1", 1, "A"], [91, "returning", "t", null, 1, null],
    [92, "requested", null, "r2", null, null], [95, "assigned", "t", "r2", 2, "B"],
    [95, "idle", "t", null, 1, null], [99, "assignment_cancelled", "t", "r2", 2, "B"]
  ]);
  assert.equal(taxiState(at(5), "t").state, "unknown");
  assert.equal(zoneCounts(at(25)).zones.A.waiting, 1);
  const curb = zoneCounts(at(40)).zones.A;
  assert.deepEqual([curb.curb, curb.waiting], [1, 0]);
  assert.equal(taxiState(at(70), "t").state, "riding");
  assert.equal(at(94).dropped, 1);
  const second = taxiState(at(96), "t");
  assert.deepEqual([second.state, second.trip, second.request, second.zone], ["approach", 2, "r2", "B"]);
  assert.equal(zoneCounts(at(100)).unassigned, 1);
  assert.equal(taxiState(at(100), "t").request, null);
  assert.equal(taxiState(at(70), "t").trip, 1);
});

test("the wall clock crosses midnight", () => {
  assert.equal(wallClock(2100), "22:05:00");
  assert.equal(wallClock(9000), "00:00:00");
});

test("mixed versions and discontinuous chunk lists are refused", () => {
  const m = {format: 1, policy: "live", run_id: "r", net_sha256: "n", curbs: {}, window: {start: 0, end: 60},
    files: {roads: "a", lanes: "b", events: "c"}, chunks: list};
  assert.equal(checkManifest(m), m);
  assert.throws(() => checkManifest({...m, chunks: [list[0], list[2]]}), /이어지지/);
  assert.throws(() => checkManifest({...m, format: 2}), /형식/);
  assert.throws(() => assertPart(m, {net_sha256: "x"}), /버전/);
  assert.throws(() => assertPart(m, {net_sha256: "n", run_id: "q"}), /버전/);
});

test("every element used by the two scripts exists exactly once", () => {
  const read = name => readFileSync(new URL("../moata30/" + name, import.meta.url), "utf8");
  const ids = [...read("index.html").matchAll(/\sid="([^"]+)"/g)].map(m => m[1]);
  assert.equal(new Set(ids).size, ids.length);
  for (const file of ["app.mjs", "plan.mjs"]) {
    for (const [, id] of read(file).matchAll(/(?:\$|\btext)\("([\w-]+)"/g)) {
      assert.ok(ids.includes(id) || id === "tab-", `${file}: ${id}`);
    }
  }
});

// Runs the page script against a small stand-in for the DOM, without a browser.
test("the page plays, seeks, selects and follows a taxi from published files", async t => {
  const nodes = new Map(), frames = [], calls = new Map();
  const positions = ["translate", "arc", "moveTo", "lineTo"];
  const context = canvas => new Proxy({canvas}, {
    get: (own, key) => key in own ? own[key] : key === "measureText" ? () => ({width: 40}) : (...args) => {
      calls.set(key, (calls.get(key) ?? 0) + 1);
      if (positions.includes(key)) assert.ok(args.every(Number.isFinite), key);
    },
    set: (own, key, value) => { own[key] = value; return true; }
  });
  class Node {
    constructor(id = "") {
      Object.assign(this, {textContent: "", dataset: {}, children: [], attributes: {}, className: "", value: "",
        style: {setProperty() {}}, checked: true, hidden: false, clientWidth: 800, clientHeight: 600, offsetTop: 0});
      this.classList = {add() {}, toggle() {}};
      this.id = id;
    }
    set id(value) { this.name = value; if (value) nodes.set(value, this); }
    get id() { return this.name; }
    append(...list) { this.children.push(...list); }
    replaceChildren(...list) { this.children = list; }
    insertRow() { const row = new Node(); this.children.push(row); return row; }
    insertCell() { return this.insertRow(); }
    setAttribute(key, value) { this.attributes[key] = value; }
    addEventListener() {}
    querySelectorAll() { return []; }
    matches() { return false; }
    getContext() { this.context ??= context(this); return this.context; }
  }
  const same = {run_id: "r", net_sha256: "n".repeat(64)}, size = {length: 5, width: 1.8};
  const files = {
    "manifest.json": {
      ...same, format: 1, policy: "live", seed: 11, origin_clock: "21:30",
      simulation: {start: 0, end: 10800, planned_end: 10800}, window: {start: 100, end: 110, step: 1, gaps: []},
      files: {roads: "roads", lanes: "lanes", events: "events"}, chunks: [{file: "chunk", start: 100, end: 110}],
      taxis: [["cab", 100, 110]], curbs: {A: {lane: 0, start: 30, end: 50, x: 40, y: 0, slots: 2, name: "시험"}},
      counts: {taxi: 1, background: 1, breaks: {gap: 1}}, summary: {requests: 1}, metrics: {},
      vehicles: {taxi: size, background: size}
    },
    roads: {...same, center: [0, 0], boundary: [[-900, -900], [900, -900], [900, 900]], roads: [[1, 0, 0, 100, 0]]},
    lanes: {
      ...same, lanes: [[0, 0, 3.2, 200, [0, 0, 200, 0], 0], [0, 0, 3.2, 200, [0, 3.2, 200, 3.2], 1]],
      names: ["올림픽로"], links: [], junctions: [[0, 0, 5, 0, 5, 5]]
    },
    events: {
      ...same, events: [[90, "requested", null, "r1", null, null], [95, "assigned", "cab", "r1", 1, "A",
        [{zone: "A", walk_s: 60, eta_s: 5, board_s: 150, rejected: {turning: 2}}]]]
    },
    chunk: {
      ...same, start: 100, end: 110, vehicles: [
        ["cab", 1, [[[0, 1000], [0, 0], [1000, 11000], [100, 100]]]],
        ["car", 0, [[[0, 1000], [1, 1], [5000, 5000], [0, 0]]]]
      ]
    }
  };
  const fakes = {
    document: {
      getElementById: id => nodes.get(id) ?? new Node(id), createElement: () => new Node(),
      querySelectorAll: () => [], addEventListener() {}
    },
    window: {addEventListener() {}, devicePixelRatio: 1}, location: {hash: "", reload() {}},
    history: {replaceState() {}}, matchMedia: () => ({matches: false}),
    ResizeObserver: class { observe() {} }, Option: class {},
    requestAnimationFrame: f => frames.push(f), cancelAnimationFrame: () => { frames.length = 0; },
    fetch: async url => new Response(JSON.stringify(files[url.replace("data/live/", "")]))
  };
  const saved = Object.keys(fakes).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]);
  for (const [key, value] of Object.entries(fakes))
    Object.defineProperty(globalThis, key, {value, configurable: true, writable: true});
  t.after(() => {
    for (const [key, old] of saved) {
      if (old) Object.defineProperty(globalThis, key, old); else delete globalThis[key];
    }
  });
  const $ = id => fakes.document.getElementById(id);
  let now = performance.now();
  const play = async count => {
    for (let i = 0; i < count; i++) {
      await settle();
      now += 100;
      for (const f of frames.splice(0)) f(now);
    }
  };
  await import("../moata30/app.mjs");
  const loading = $("live-loading");
  for (let i = 0; i < 50 && !loading.hidden; i++) await settle();
  assert.equal(loading.hidden, true, loading.children.map(n => n.textContent).join(" "));
  await play(12);
  assert.ok($("live-clock").textContent > "21:31:40");
  assert.deepEqual([$("count-taxi").textContent, $("count-car").textContent], ["1", "1"]);
  assert.equal($("zone-A-approach").textContent, "1");
  $("live-track").onclick();
  await play(3);
  assert.equal($("live-state").textContent, "승차장으로 이동");
  assert.equal($("live-follow").attributes["aria-pressed"], "true");
  assert.equal($("live-options").children.length, 1);
  assert.ok(calls.get("roundRect") > 0 && calls.get("setLineDash") > 0);
  $("live-play").onclick();
  $("live-seek").value = "105";
  $("live-seek").oninput();
  await play(2);
  assert.equal($("live-clock").textContent, "21:31:45");
  assert.equal($("live-speed").textContent, "36 km/h");
  assert.equal(frames.length, 0); // A paused map does no work.
  $("live-play").onclick();
  await play(60);
  assert.equal($("live-play-text").textContent, "다시 재생");
});
