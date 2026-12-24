import test from "node:test";
import assert from "node:assert/strict";
import {INCIDENTS, safetyView} from "../moata30/live.mjs";

const group = (completed, unfinished, median_s, p95_s) =>
  ({total: completed + unfinished, completed, unfinished, median_s, p95_s});
const safety = () => ({
  status: "ok", collisions: 595, taxi_collisions: 11, emergency_braking: 18, emergency_stops: 0,
  teleports: 5219, taxi_teleports: 90,
  contacts: {total: 1150, taxi: 99, pairs: 600, repeated: 550},
  window: {start: 2100, end: 2400, collisions: 21, taxi_collisions: 1, contacts: 26, teleports: 39, taxi_teleports: 2},
  trips: {
    requests: 300, affected_any: 60, complete: true,
    before_boarding: {denominator: 300, affected: 30, ratio: .1,
      with_teleport: group(17, 13, 3000, 6000), without_teleport: group(234, 36, 1700, 4900)},
    on_trip: {denominator: 251, affected: 39, ratio: .1554,
      with_teleport: group(20, 19, 2500, 4000), without_teleport: group(168, 44, 1500, 3000)}
  },
  notes: []
});
const metrics = {collisions: 595, emergency_stops: 0};
const table = view => Object.fromEntries(view.rows);

test("SUMO collisions, braking, stops and dispatcher contacts stay separate", () => {
  const rows = table(safetyView({safety: safety(), metrics}));
  assert.equal(rows["SUMO 충돌"], "595건 · 택시 11건");
  assert.equal(rows["재생 구간의 SUMO 충돌"], "21건 · 택시 1건");
  assert.equal(rows["급제동"], "18건");
  assert.equal(rows["비상 정지"], "0건");
  assert.equal(rows["강제 이동"], "5,219건 · 택시 90건");
  assert.equal(rows["차량 접촉 감지(제어기)"], "1,150회 · 택시 99회");
});

test("affected and clean trips show ratios, samples and unfinished trips", () => {
  const view = safetyView({safety: safety(), metrics});
  assert.match(view.shares[0], /300건 중 30건\(10\.0%\)/);
  assert.match(view.shares[1], /251건 중 39건\(15\.5%\)/);
  assert.equal(view.times.length, 4);
  assert.deepEqual(view.times[0], {name: "호출~탑승 · 있음", completed: 17, unfinished: 13, median: 3000, p95: 6000});
  assert.deepEqual(view.times[3], {name: "탑승~하차 · 없음", completed: 168, unfinished: 44, median: 1500, p95: 3000});
});

test("unknown values and engine notes are shown instead of zero", () => {
  const s = {...safety(), collisions: null, taxi_collisions: null, emergency_braking: null, trips: null, notes: ["원본 없음"]};
  const view = safetyView({safety: s, metrics});
  assert.equal(table(view)["SUMO 충돌"], "기록 없음");
  assert.equal(table(view)["급제동"], "기록 없음");
  assert.deepEqual([view.times, view.shares], [[], []]);
  assert.ok(view.notes.includes("원본 없음"));
  const incomplete = safety();
  incomplete.trips.complete = false;
  assert.ok(safetyView({safety: incomplete}).notes.some(n => n.includes("합계와 달라")));
});

test("an old manifest never presents dispatcher contacts as SUMO collisions", () => {
  const view = safetyView({metrics: {collisions: 1150, taxi_collisions: 99, teleports: 5219, emergency_stops: 0}});
  const rows = table(view);
  assert.equal(rows["SUMO 충돌"], "기록 없음");
  assert.equal(rows["급제동"], "기록 없음");
  assert.equal(rows["차량 접촉 감지(제어기)"], "1,150회 · 택시 99회");
  assert.equal(rows["비상 정지(제어기 감지)"], "0건");
  assert.equal(view.notes.length, 1);
});

test("event history names the source of contacts and emergency stops", () => {
  assert.match(INCIDENTS.collision, /접촉.*제어기/);
  assert.match(INCIDENTS.emergency_stop, /비상 정지/);
});
