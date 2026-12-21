import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {execFileSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import '../params/registry.js';
import '../engine.js';

const data = await readFile(new URL('../data.js', import.meta.url), 'utf8');
const G = JSON.parse(data.trim().slice('window.SIM='.length, -1)).game;
const {defaults, entries} = globalThis.NmmParams;
const {run} = globalThis.NmmSim;
const trial = (policy, changes = {}, seed = 7) =>
  run(policy, {people: 500, ...changes}, G, seed, {paired: true});

test('registry rebuild is deterministic and reproduces shipped model inputs', () => {
  execFileSync(process.execPath, [fileURLToPath(new URL('../scripts/build-registry.mjs', import.meta.url)), '--check']);
  for (const [key, value] of Object.entries(G.params)) assert.deepEqual(defaults[key], value);
  assert.deepEqual(defaults.zone_slots, G.zones.map(zone => zone.slots));
  assert.equal(defaults.optin, 0.1764);
  assert.equal(entries.length, new Set(entries.map(entry => entry.key)).size);
  assert.throws(() => {defaults.gate_pref[0] = 0.1;}, TypeError);
});

// Captured before refactoring engine.js (be70862). These are browser results, not SUMO.
test('legacy seed 7 at 17.64% retains the original travel, waiting, trip and fare values', () => {
  for (const [policy, expected] of [
    ['A', [52.2, 33.5, 1497, 0, 140.7]],
    ['B', [51.2, 32.5, 1468, 328800, 138.3]],
    ['C', [45.3, 25.9, 1475, 264200, 109.9]],
  ]) {
    const m = run(policy, G.params, G, 7).metrics;
    assert.deepEqual([m.home_avg_min, m.wait_avg_min, m.taxi_trips, m.rider_saving_won, m.last_home_min], expected);
  }
});

test('paired mode uses identical supply, entry and return draws with pooling off', () => {
  const cfg = {optin: 0, people: 1400};
  const a = trial('A', cfg), b = trial('B', cfg);
  assert.deepEqual(a.taxis, b.taxis);
  assert.deepEqual(a.metrics, b.metrics);
  assert.deepEqual(a.timeline, b.timeline);
  assert(a.metrics.return_pickups > 0);
});

test('paired mode keeps demand and common exogenous taxi entries aligned across policies', () => {
  const cfg = {optin: 0.6, people: 1000};
  const a = trial('A', cfg), c = trial('C', cfg);
  const parties = r => r.parties.map(p => [p.t_req,p.size,p.gender,p.dest,p.extra]);
  assert.deepEqual(parties(a), parties(c));
  assert.notDeepEqual(parties(c), parties(trial('C', cfg, 8)));
  assert.deepEqual(c.metrics, trial('C', cfg).metrics);
  const entries = r => r.taxis.filter(t => t.src === 'new').map(t => [t.driver_id, t.t_spawn, t.entry]);
  const aSupply = new Map(entries(a).map(([id,t,e]) => [id, [t,e]]));
  const common = entries(c).filter(([id]) => aSupply.has(id));
  assert(common.length > 100);
  for (const [id,t,e] of common) assert.deepEqual(aSupply.get(id), [t,e]);
});

test('exit-home statistics use actual drop times, weighted by people and kept unrounded', () => {
  const result = trial('C',{people: 501, optin:1, taxi_per_min_max:6});
  const m = result.metrics;
  const times = result.groups.flatMap(g => g.members.flatMap(p =>
    Array(p.size).fill(g.taxi.t_depart + g.ride[p.id]))).sort((a,b) => a-b);
  assert.equal(times.length, 501);
  assert.equal(m.exit_home_avg_min, times.reduce((a,b)=>a+b,0)/times.length/60);
  assert.equal(m.exit_home_p50_min, times[250]/60);
  assert.equal(m.exit_home_p95_min, times[475]/60);
  assert.equal(m.exit_home_max_min, times.at(-1)/60);
  assert(m.exit_home_avg_min > m.home_avg_min);
  assert.equal(m.wait_avg_min, result.parties.reduce((s,p) => s+(p.t_board-p.t_req)*p.size, 0)/501/60);
  const pooled = result.groups.filter(g => g.members.length>1)
    .flatMap(g => g.members).reduce((sum,p) => sum+p.size,0);
  assert.equal(m.pooled_people_share, pooled / 501);
  assert(pooled > 0);
  for (const key of ['unboarded','party_missing_or_duplicated','taxi_double_assigned']) assert.equal(m[key],0);
});

test('registry overrides are isolated per run and change only their target inputs', () => {
  const baseline = trial('A');
  const higherBase = trial('A', {fare_base_won:defaults.fare_base_won+1000});
  assert(higherBase.metrics.driver_fare_per_trip > baseline.metrics.driver_fare_per_trip);
  assert.equal(higherBase.metrics.exit_home_avg_min, baseline.metrics.exit_home_avg_min);
  const constrained = trial('A', {zone_slots:[1,1,1,1]});
  assert(constrained.metrics.wait_avg_min > baseline.metrics.wait_avg_min);
  assert.deepEqual(trial('A').metrics,baseline.metrics);
});

test('invalid inputs and unreachable zones fail before any silent undercount', () => {
  for (const cfg of [{people:-1}, {optin:NaN}, {optin:1.1}, {gate_pref:[0,0,0,0]},
    {party_size_p:[0.2,0.1]}, {zone_slots:[4,0,3,5]}, {walk_limit_s:0}, {max_t_s:0},
    {extra_min_s:500, extra_max_s:100}, {taxi_ramp_s:0}, {pool_every_s:1.5}]) {
    assert.throws(() => trial('C', cfg), RangeError);
  }
  assert.throws(() => trial('D'), RangeError);
  assert.throws(() => trial('C',{},NaN), RangeError);
});

test('no assigned or unfinished taxi is scored as a successful arrival on timeout', () => {
  const stopped = trial('A',{people:30,taxi_per_min_start:0,taxi_per_min_max:0});
  assert.equal(stopped.metrics.unboarded,30);
  assert.equal(stopped.metrics.exit_home_avg_min,null);
  const early = trial('A',{max_t_s:180});
  assert(early.taxis.length > 0);
  assert.equal(early.metrics.unboarded,500);
  assert.equal(early.metrics.exit_home_max_min,null);
});
