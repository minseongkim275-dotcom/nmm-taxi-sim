import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createLanes, createService, decodeChunk, poseAt} from "../moata30/live.mjs";
import {
  absence, bayShapes, checkCalls, checkConcert, createParked, flowLayout, parkedPose, placeLabels,
  qualityView, recordNotes, resultRows, sceneList, sinceShow, snapshot, symbolScale, taxiLabel, taxiPose
} from "../moata30/concert_view.mjs";

const gates = {r1: "A", r2: "A", r3: "B"};
const events = [
  [10, "requested", null, "r1", null, null], [10, "assigned", "t1", "r1", 1, "A"],
  [11, "approaching", "t1", "r1", 1, "A"], [12, "requested", null, "r2", null, null],
  [14, "requested", null, "r3", null, null], [15, "assigned", "t2", "r2", 1, "C"],
  [20, "passenger_arrived", null, "r1", null, "A"], [25, "at_curb", "t1", "r1", 1, "A"],
  [25, "boarded", "t1", "r1", 1, "A"], [30, "assignment_cancelled", "t2", "r2", 1, "C"],
  [35, "passenger_arrived", null, "r2", null, "C"], [55, "departed", "t1", "r1", 1, "A"],
  [90, "dropped", "t1", "r1", 1, "A"]
];

test("calls, exits and stands always account for the same passengers", () => {
  const at = createService(events);
  for (let t = 0; t <= 100; t++) {
    const {calls, exits, flow, stands} = snapshot(at(t), gates);
    const sum = row => Object.values(row).reduce((a, b) => a + b, 0);
    assert.equal(calls.boarded + calls.assigned + calls.unassigned, calls.total);
    assert.equal(sum(exits), calls.total);
    for (const gate of ["A", "B", "C"]) assert.equal(sum(flow[gate]), exits[gate]);
    const undecided = Object.values(flow).reduce((n, row) => n + row.undecided, 0);
    const placed = Object.values(stands).reduce((n, s) => n + s.walking + s.waiting + s.boarded, 0);
    assert.equal(undecided + placed, calls.total);
  }
});

test("walking, waiting, boarding and an unassigned call stay distinct", () => {
  const at = createService(events);
  let now = snapshot(at(16), gates);
  assert.deepEqual(now.calls, {total: 3, boarded: 0, assigned: 2, unassigned: 1});
  assert.deepEqual(now.flow.A, {A: 1, B: 0, C: 1, undecided: 0});
  assert.deepEqual([now.stands.A.walking, now.stands.A.waiting, now.stands.A.approaching], [1, 0, 1]);
  now = snapshot(at(22), gates);
  assert.deepEqual([now.stands.A.walking, now.stands.A.waiting], [0, 1]);
  now = snapshot(at(40), gates);
  assert.deepEqual([now.stands.A.occupied, now.stands.A.boarding, now.stands.A.boarded], [1, 1, 1]);
  // The cancelled passenger still waits at C, without a taxi.
  assert.deepEqual([now.calls.unassigned, now.stands.C.waiting, now.stands.C.approaching], [2, 1, 0]);
  now = snapshot(at(60), gates);
  assert.deepEqual([now.stands.A.occupied, now.stands.A.boarded], [0, 1]);
  // Going back never keeps later results.
  assert.equal(snapshot(at(5), gates).calls.total, 0);
  assert.equal(snapshot(at(12), gates).calls.total, 2);
});

test("flow bands keep their proportions, order and label room", () => {
  const bands = flowLayout([{n: 60}, {n: 30}, {n: 10}, {n: 0}], 120, 25);
  assert.ok(Math.abs(bands[0].size - 2 * bands[1].size) < 1e-9);
  assert.equal(bands[3].size, 0);
  for (let i = 1; i < bands.length; i++) assert.ok(bands[i].to - bands[i - 1].to >= 25 - 1e-9);
  for (const b of bands) assert.ok(b.to - b.size / 2 >= 0 && b.to + b.size / 2 <= 120);
  assert.ok(flowLayout([{n: 0}, {n: 0}], 100).every(b => b.size === 0 && Number.isFinite(b.to)));
});

test("stand labels avoid each other and the page controls", () => {
  const items = [0, 1, 2].map(i => ({x: 200 + 8 * i, y: 150, w: 120, h: 40, nx: 0, ny: -1}));
  const blocked = [{x: 200, y: 95, w: 200, h: 40}];
  const boxes = placeLabels(items, 500, 320, blocked);
  const all = [...blocked, ...boxes.filter(Boolean)];
  assert.ok(boxes.filter(Boolean).length >= 2);
  all.forEach((a, i) => all.slice(i + 1).forEach(b =>
    assert.ok(Math.abs(a.x - b.x) >= (a.w + b.w) / 2 || Math.abs(a.y - b.y) >= (a.h + b.h) / 2)));
  assert.deepEqual(placeLabels([{x: 20, y: 20, w: 300, h: 40}], 100, 100), [null]);
});

test("two bays lie on the right of the recorded lane section", () => {
  const net = createLanes({lanes: [[0, 0, 3.2, 100, [0, 0, 100, 0], 0]]});
  const bays = bayShapes(net.rows[0], {start: 30, end: 50, slots: 2});
  assert.equal(bays.length, 2);
  for (const [x, y] of bays.flat()) assert.ok(x > 30 && x < 50 && y < -1.6);
  assert.ok(bays[0][1][0] < bays[1][0][0]);
});

test("taxi symbols are to scale close up and legible further out", () => {
  assert.equal(symbolScale(5, 4.6), 5);
  assert.ok(symbolScale(.5, 4.6) * 4.6 >= 12 - 1e-9);
  assert.equal(symbolScale(.05, 4.6), 0);
});

// The taxi drives to 40 m, is parked 7 m further along and beside the lane, then drives on.
const road = createLanes({lanes: [[0, 0, 3.2, 200, [0, 0, 200, 0], 0]]});
const cab = segments => decodeChunk({start: 100, end: 110, vehicles: [["cab", 1, segments]]}).vehicles[0];
const trip = () => cab([[[0, 100, 100, 200, 100, 100], [0, 0, 0, 0, 0, 0], [2600, 3400, 4000, 4000, 4400, 5200],
  [80, 80, 0, 0, 60, 80]]]);
const parked = createParked({step: 1, runs: {cab: [[102, 104, 47, -3.2, 90]]}});
const near = (a, b, e = 1e-6) => assert.ok(Math.abs(a - b) <= e, `${a} != ${b}`);

test("a parked taxi stands exactly at its recorded place, with the bumper corrected", () => {
  const v = trip();
  for (const t of [102, 102.7, 103, 104]) {
    const front = taxiPose(road, v, t, 4.6, false, parked), centre = taxiPose(road, v, t, 4.6, true, parked);
    near(front.x, 47); near(front.y, -3.2); near(front.angle, 0);
    near(centre.x, 44.7); near(centre.y, -3.2);
    assert.deepEqual([front.speed, front.parked], [0, true]);
  }
  const north = parkedPose([0, 1, 10, 20, 0], 4, true);
  near(north.x, 10); near(north.y, 18); near(north.angle, Math.PI / 2);
});

test("parking meets both recorded samples without a jump and changes nothing else", () => {
  const v = trip(), at = (t, detailed = false) => taxiPose(road, v, t, 4.6, detailed, parked);
  for (const t of [100, 100.5, 101, 105, 105.5, 106])
    assert.deepEqual(at(t), poseAt(road, v, t, 4.6, false));
  near(at(101).x, 34); near(at(105).x, 44); near(at(105).y, 0);
  for (const detailed of [false, true]) {
    let last = at(101, detailed);
    for (let t = 101; t <= 105; t += .01) {
      const p = at(t, detailed);
      assert.ok(Math.hypot(p.x - last.x, p.y - last.y) < .5, `${t}`);
      last = p;
    }
  }
});

test("a gap beside a parked period stays empty", () => {
  const v = cab([[[200, 200], [0, 0], [4000, 4000], [0, 0]], [[700, 100], [0, 0], [6000, 6800], [80, 80]]]);
  assert.ok(taxiPose(road, v, 104, 4.6, true, parked));
  assert.equal(taxiPose(road, v, 104.2, 4.6, true, parked), null);
  assert.equal(taxiPose(road, v, 106, 4.6, true, parked), null);
  assert.equal(taxiPose(road, v, 101.5, 4.6, true, parked), null);
  assert.equal(absence(v, 106, [102, 108]), "gap");
  assert.equal(absence(undefined, 106, [102, 108]), "gap");
  assert.equal(absence(v, 101, [102, 108]), "before");
  assert.equal(absence(v, 109, [102, 108]), "after");
  const cut = cab([[[0, 100], [0, 0], [0, 100], [10, 10]], [[200, 100], [0, 0], [9000, 9100], [10, 10]]]);
  assert.equal(absence(cut, 101.5, [100, 103]), "unlinked");
});

test("a parked taxi keeps its recorded speed and still counts as standing", () => {
  const v = trip();
  const slow = createParked({step: 1, runs: {cab: [[102, 102, 47, -3.2, 90, 0], [103, 103, 47, -3.2, 90, .08], [104, 104, 47.05, -3.2, 90, .01]]}});
  const at = t => taxiPose(road, v, t, 4.6, false, slow);
  assert.deepEqual([102, 103, 104].map(t => at(t).speed), [0, .08, .01]);
  near(at(102.5).x, 47); near(at(102.5).speed, .04); // Same place in both samples.
  assert.ok(at(103.5).x >= 47 && at(103.5).x <= 47.05);
  for (const t of [102, 102.5, 103, 103.5, 104]) assert.equal(at(t).parked, true);
  assert.equal(parkedPose([1, 2, 0, 0, 0], 4.6).speed, 0); // Recordings with five columns.
  // The same place on both sides of a missing second is not joined.
  const apart = createParked({step: 1, runs: {cab: [[102, 104, 47, -3.2, 90, 0], [106, 107, 47, -3.2, 90, 0]]}});
  const broken = cab([[[200, 200], [0, 0], [4000, 4000], [0, 0]], [[600, 100], [0, 0], [4000, 4000], [0, 0]]]);
  for (const t of [104.5, 105, 105.5]) assert.equal(taxiPose(road, broken, t, 4.6, false, apart), null);
});

test("damaged parked records are refused", () => {
  const load = runs => () => createParked({step: 1, runs});
  assert.throws(() => createParked(undefined), /주차/);
  assert.throws(load({a: [[5, 4, 0, 0, 0]]}), /주차/);
  assert.throws(load({a: [[1, 4, 0, 0, 0], [4, 5, 0, 0, 0]]}), /주차/);
  assert.throws(load({a: [[1, 4, 0, null, 0]]}), /주차/);
  assert.throws(load({a: [[1, 4, 0, 0, 0, null]]}), /주차/);
  assert.throws(load({a: [[1, 4, 0, 0, 0, 0, 0]]}), /주차/);
});

test("missing samples and the run's verdict are described from the record", () => {
  const m = {
    concert: {records: {off_network_samples: 128, gap_taxi_seconds: 151}}, safety: {teleports: 0},
    counts: {breaks: {gap: 19, disconnected: 66, jump: 1, backward: 0}}
  };
  const notes = recordNotes(m).join(" ");
  assert.match(notes, /128개/);
  assert.match(notes, /강제 이동으로 생긴 공백이 아닙니다/);
  assert.match(notes, /위치 공백은 19구간.*151초/);
  assert.match(notes, /이동은 67건.*연결 미확인 66건/); // Gaps are not added to these.
  assert.ok(!recordNotes({...m, safety: undefined}).join(" ").includes("공백이 아닙니다"));
  assert.match(recordNotes({concert: {}})[0], /기록되지 않았습니다/);
  const view = qualityView({status: "abnormal", issues: [{code: "x", count: 1, text: "미하차 1건"}], warnings: [],
    teleports: 0, missed_curbs: 2, incomplete_stands: ["C"], taxi_deadlocks: null});
  assert.equal(view.abnormal, true);
  const rows = Object.fromEntries(view.rows);
  assert.deepEqual([rows["강제 이동"], rows["기록이 완전하지 않은 승차대"]], ["0건", "C"]);
  assert.equal(rows["종료 때까지 장기 정지한 택시(교착 의심)"], "기록 없음");
  assert.deepEqual(view.lines, ["이상: 미하차 1건"]);
  assert.equal(qualityView({status: "normal"}).abnormal, false);
  assert.match(qualityView(null).verdict, /summary\.json/);
});

const size = {length: 4.6, width: 1.8};
const same = {run_id: "r", net_sha256: "n".repeat(64)};
const curb = {start: 30, end: 50, x: 40, y: 0, slots: 2, name: "시험"};
const manifest = () => ({
  ...same, format: 1, policy: "live", seed: 11, origin_clock: "21:30",
  simulation: {start: 0, end: 11, planned_end: 11}, window: {start: 1, end: 11, step: 1, gaps: []},
  files: {roads: "roads", lanes: "lanes", events: "events"}, chunks: [{file: "chunk", start: 1, end: 11}],
  curbs: {A: {...curb, lane: 0}, B: {...curb, lane: 1, y: 60}, C: {...curb, lane: 1, x: 90, y: 60}},
  taxis: [["cab", 1, 11]], counts: {taxi: 1, background: 0}, metrics: {}, vehicles: {taxi: size, background: size},
  summary: {requests: 2, boarded: 1, dropped: 0, not_boarded: 1, not_dropped: 1, wait_samples: 1, wait_median_s: 3, wait_p95_s: 3},
  concert: {
    version: 2, synthetic: true, radius_m: 5000, teleport_s: -1, show_end_s: 2, fleet_taxis: 3,
    records: {off_network_samples: 2}, quality: {status: "abnormal", issues: [], warnings: []},
    gates: {r1: "A", r2: "A"},
    scenes: {show_end: {t: 2}, first_boarding: {t: 5}, calls: {t: 6}, peak: {t: 6, zone: "A"}, end: {t: 11}}
  }
});

test("only a complete 5 km concert manifest is accepted", () => {
  const m = manifest();
  assert.equal(checkConcert(m), m);
  assert.throws(() => checkConcert({...m, concert: undefined}), /5km/);
  assert.throws(() => checkConcert({...m, concert: {...m.concert, radius_m: 30000}}), /5km/);
  assert.throws(() => checkConcert({...m, concert: {...m.concert, scenes: {}}}), /장면/);
  assert.throws(() => checkConcert({...m, concert: {...m.concert, scenes: {...m.concert.scenes, calls: {t: 99}}}}), /장면/);
  assert.throws(() => checkConcert({...m, curbs: {A: curb}}), /출구|장면/);
  assert.throws(() => checkCalls(events, {r1: "A"}), /다릅니다/);
  assert.throws(() => checkCalls(events, {r1: "A", r2: "A", r3: "D"}), /다릅니다/);
  assert.equal(checkCalls(events, gates), events);
});

test("scenes are in time order and missing safety counts are not zero", () => {
  const list = sceneList(manifest());
  assert.deepEqual(list.map(s => s.t), [2, 5, 6, 6, 11]);
  assert.ok(list.every(s => s.at >= 0 && s.at <= 1));
  const rows = Object.fromEntries(resultRows(manifest()).map(r => [r[0], r[1]]));
  assert.equal(rows["SUMO 충돌"], "기록 없음");
  assert.equal(rows["미완료"], "2건");
  assert.equal(sinceShow(1800, 1800), "공연 종료 시각");
  assert.equal(sinceShow(1865, 1800), "공연 종료 1분 5초 후");
  assert.equal(sinceShow(1740, 1800), "공연 종료 1분 전");
  assert.equal(taxiLabel({event: undefined}), "배차 기록 없음");
});

test("every fixed element used by the page script exists exactly once", () => {
  const read = name => readFileSync(new URL("../moata30/" + name, import.meta.url), "utf8");
  const html = read("concert.html"), script = read("concert.mjs");
  const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map(m => m[1]);
  assert.equal(new Set(ids).size, ids.length);
  for (const [, id] of script.matchAll(/(?:\$|\btext)\("([\w-]+)"/g)) {
    const found = id.endsWith("-") ? ids.some(x => x.startsWith(id)) : ids.includes(id);
    assert.ok(found, id);
  }
  // Nothing is fetched from another host, and the 30 km recording is not read.
  assert.ok(!/(?:src|href)="https?:(?!\/\/www\.openstreetmap\.org\/copyright)/.test(html));
  assert.ok(!script.includes("data/live"));
});

// Runs the page script against a small stand-in for the DOM, without a browser.
test("the page opens paused at the peak, then plays, seeks and selects", async t => {
  const nodes = new Map(), frames = [];
  const positions = ["translate", "arc", "moveTo", "lineTo", "fillText", "roundRect"];
  const context = canvas => new Proxy({canvas}, {
    get: (own, key) => key in own ? own[key] : key === "measureText" ? () => ({width: 60}) : (...args) => {
      if (positions.includes(key)) assert.ok(args.filter(a => typeof a !== "string").every(Number.isFinite), key);
    },
    set: (own, key, value) => { own[key] = value; return true; }
  });
  class Node {
    constructor(id = "") {
      Object.assign(this, {id, textContent: "", dataset: {}, children: [], attributes: {}, className: "", value: "",
        style: {setProperty() {}}, hidden: false, clientWidth: 800, clientHeight: 600});
      this.classList = {add() {}, toggle() {}};
      if (id) nodes.set(id, this);
    }
    append(...list) { this.children.push(...list); }
    replaceChildren(...list) { this.children = list; }
    setAttribute(key, value) { this.attributes[key] = value; }
    addEventListener() {}
    setPointerCapture() {}
    matches() { return false; }
    getBoundingClientRect() { return {left: 0, top: 0, width: 0, height: 0}; }
    getContext() { this.context ??= context(this); return this.context; }
  }
  const button = data => Object.assign(new Node(), {dataset: data});
  const views = ["A", "B", "C", "stands", "all"].map(view => button({view}));
  const speeds = ["1", "4"].map(speed => button({speed}));
  const files = {
    "manifest.json": manifest(),
    roads: {...same, center: [0, 0], boundary: [[-900, -900], [900, -900], [900, 900]], roads: [[1, 0, 0, 100, 0]]},
    lanes: {
      ...same, lanes: [[0, 0, 3.2, 200, [0, 0, 200, 0], 0], [1, 0, 3.2, 200, [0, 60, 200, 60], 0]],
      names: ["올림픽로", ""], links: [], junctions: [[0, 0, 5, 0, 5, 5]]
    },
    events: {
      ...same, events: [
        [2, "requested", null, "r1", null, null], [2, "assigned", "cab", "r1", 1, "A"],
        [2, "approaching", "cab", "r1", 1, "A"], [4, "passenger_arrived", null, "r1", null, "A"],
        [5, "at_curb", "cab", "r1", 1, "A"], [5, "boarded", "cab", "r1", 1, "A"],
        [6, "requested", null, "r2", null, null], [9, "departed", "cab", "r1", 1, "A"]
      ],
      parked: {step: 1, runs: {cab: [[5, 8, 41, -2, 90]]}}
    },
    // Recorded at 1 s, missing from 2 to 4 s, then continuous.
    chunk: {...same, start: 1, end: 11, vehicles: [["cab", 1,
      [[[0], [0], [4000], [0]], [[400, 600], [0, 0], [4000, 4000], [0, 0]]]]]}
  };
  const fakes = {
    document: {
      getElementById: id => nodes.get(id) ?? new Node(id), createElement: () => new Node(), addEventListener() {},
      querySelectorAll: query => query === "[data-view]" ? views : speeds
    },
    window: {devicePixelRatio: 1}, location: {reload() {}},
    ResizeObserver: class { observe() {} },
    requestAnimationFrame: f => frames.push(f),
    fetch: async url => {
      assert.ok(url.startsWith("data/concert5/"), url);
      return new Response(JSON.stringify(files[url.replace("data/concert5/", "")]));
    }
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
  const settle = () => new Promise(resolve => setImmediate(resolve));
  let now = performance.now();
  const run = async count => {
    for (let i = 0; i < count; i++) {
      await settle();
      now += 100;
      for (const f of frames.splice(0)) f(now);
    }
  };
  $("taxi").hidden = true;
  await import("../moata30/concert.mjs");
  const loading = $("loading");
  for (let i = 0; i < 80 && !loading.hidden; i++) await settle();
  assert.equal(loading.hidden, true, loading.children.map(n => n.textContent).join(" "));
  for (let i = 0; i < 20 && !$("wait").hidden; i++) await run(1);
  await run(5);
  assert.equal($("wait").hidden, true);
  assert.equal($("clock").textContent, "21:30:06");
  assert.equal($("play").attributes["aria-label"], "재생");
  assert.equal(views[0].attributes["aria-pressed"], "true");
  assert.deepEqual(["total", "boarded", "assigned", "unassigned"].map(k => $("calls-" + k).textContent), ["2", "1", "0", "1"]);
  assert.equal(frames.length, 0); // A paused map does no work.

  $("cars").onpointerdown({button: 0, pointerId: 1, offsetX: 400, offsetY: 300});
  $("cars").onpointerup({pointerId: 1, offsetX: 400, offsetY: 300});
  await run(2);
  assert.equal($("taxi").hidden, false);
  assert.deepEqual([$("taxi-id").textContent, $("taxi-state").textContent], ["cab", "승객 탑승 중"]);
  assert.equal($("taxi-route").textContent, "A 출구→A 승차대");
  assert.deepEqual([$("taxi-gap").hidden, $("taxi-speed").textContent], [true, "정차"]);
  assert.match($("about-open").textContent, /이상 있음/);

  $("seek").value = "3";
  $("seek").oninput();
  await run(2);
  assert.equal($("clock").textContent, "21:30:03");
  assert.deepEqual([$("calls-total").textContent, $("calls-boarded").textContent], ["1", "0"]);
  assert.equal($("taxi-gap").hidden, false);
  assert.match($("taxi-gap").textContent, /기록 공백/);
  assert.match($("gap-now").textContent, /1대/);

  now = Math.max(now, performance.now());
  $("play").onclick();
  await run(4);
  assert.ok($("clock").textContent > "21:30:03");
  await run(40);
  assert.equal($("clock").textContent, "21:30:11");
  assert.equal($("play").attributes["aria-label"], "공연 종료부터 다시 재생");
  assert.equal(frames.length, 0);
});
