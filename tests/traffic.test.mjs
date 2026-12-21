import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { createMonitor } from '../traffic/monitor.mjs';
import { auditArchive, inspectReplay, readReplay } from '../traffic/replay.mjs';

const taxi = (id, fields = {}) => ({ id, taxi: true, planned_stop: false, speed_mps: 0, curb_m: 300, ...fields });
const frame = (t, vehicles) => ({ t, vehicles, occupancy: { a: 0.4 }, teleport_ids: [] });

test('minute samples and inclusive 30% threshold track the same stationary vehicles for a full 300 s', () => {
  const monitor = createMonitor({ maxTeleportRate: 0 });
  const samples = [];
  const vehicles = [
    taxi('a'), taxi('b', { curb_m: 301 }), taxi('c', { taxi: false }),
    taxi('d', { planned_stop: true }),
    ...Array.from({ length: 6 }, (_, i) => taxi(String(i), { speed_mps: 0.1 })),
  ];
  for (let t = 0; t <= 300; t++) {
    const row = monitor.tick(frame(t, vehicles));
    if (row) samples.push(row);
    if (t === 299) assert.equal(monitor.summary().gridlock, false);
  }
  assert.deepEqual(samples.map(s => s.t), [0, 60, 120, 180, 240, 300]);
  assert.deepEqual(samples.at(-1), {
    t: 300, total: 10, stopped: 4, stalled: 3, curb_taxis_stalled: 1,
    occupancy: { a: 0.4 }, teleports: 0,
  });
  monitor.tick(frame(301, []));
  assert.equal(monitor.summary().status, 'invalid');
  assert.deepEqual(monitor.summary().first_gridlock, { t: 300, stalled: 3, total: 10 });
});

test('interrupted stops reset, even on ticks between minute samples', () => {
  const monitor = createMonitor({ maxTeleportRate: 1 });
  for (let t = 0; t <= 302; t++) {
    const vehicles = [
      taxi('a', { speed_mps: t === 1 ? 1 : 0 }), taxi('b'),
      taxi('c', { planned_stop: t === 1 }),
    ];
    if (t !== 1) vehicles.push(taxi('d'));
    monitor.tick({ ...frame(t, vehicles), teleport_ids: t === 1 ? ['b'] : [] });
    if (t === 300 || t === 301) assert.equal(monitor.summary().status, 'valid');
  }
  assert.deepEqual(monitor.summary().first_gridlock, { t: 302, stalled: 4, total: 4 });
});

test('teleport starts count separately from vehicles, missing observation stays unknown', () => {
  const threshold = createMonitor({ maxTeleportRate: 0.5 });
  threshold.tick({ ...frame(0, [taxi('x')]), teleport_ids: ['y'] });
  assert.equal(threshold.summary().status, 'valid');
  threshold.tick({ ...frame(1, [taxi('x')]), teleport_ids: ['y'] });
  assert.equal(threshold.summary().teleports, 2);
  assert.equal(threshold.summary().status, 'invalid');
  const unknown = createMonitor();
  assert.equal(unknown.tick({ t: 0, vehicles: [taxi('x')] }).occupancy, null);
  unknown.tick(frame(1, []));
  assert.equal(unknown.summary().status, 'partial');
  assert.equal(unknown.summary().teleports, null);
  assert.equal(unknown.summary().teleport_rate, null);
});

test('reject time gaps, duplicate vehicles, bad speeds and percentages', () => {
  assert.throws(() => createMonitor({ maxTeleportRate: -1 }), /한도/);
  for (const row of [
    frame(1, []), frame(0, [taxi('x'), taxi('x')]), frame(0, [taxi('x', { speed_mps: null })]),
    { ...frame(0, []), occupancy: { linkA: 96 } }, { ...frame(0, []), teleport_ids: ['x', 'x'] },
  ]) assert.throws(() => createMonitor().tick(row));
  assert.throws(() => createMonitor().summary(), /비어/);
});

test('raw CLI reads streamed JSON lines and emits the invalid cause with exit code 2', () => {
  const cli = fileURLToPath(new URL('../scripts/check-traffic.mjs', import.meta.url));
  const input = [frame(0, [taxi('t')]), { ...frame(1, []), teleport_ids: ['t'] }].map(r => JSON.stringify(r)).join('\n');
  const child = spawnSync(process.execPath, [cli, '--observations', '-', '--max-teleport-rate', '0'], { input, encoding: 'utf8' });
  assert.equal(child.status, 2, child.stderr);
  const [sample, summary] = child.stdout.trim().split('\n').map(r => JSON.parse(r));
  assert.equal(sample.type, 'sample');
  assert.equal(summary.status, 'invalid');
  assert.match(summary.reasons[0], /텔레포트/);
});

test('archived arrivals are passenger-weighted from concert end, distinct from the request-based legacy metric', async () => {
  const audit = await auditArchive();
  assert.deepEqual(audit, JSON.parse(await readFile(new URL('../traffic/summary.json', import.meta.url))));
  assert.deepEqual(audit.runs.map(r => r.home_avg_min), [62.3, 64.3, 54.1, 61.1, null]);
  assert.deepEqual(audit.runs.map(r => r.exit_home_avg_min?.toFixed(2)), ['83.42', '85.42', '75.20', '82.21', undefined]);
  for (const run of audit.runs.slice(0, 4)) {
    assert.equal(run.status, 'partial');
    assert.equal(run.gridlock, null);
    assert.equal(run.teleports, null);
    assert.ok(run.max_keyframe_gap_s > 300);
  }
  const excluded = audit.runs.at(-1);
  assert.equal(excluded.key, 'C_60');
  assert.equal(excluded.source, 'spec');
  assert.equal(excluded.status, 'invalid');
  assert.match(excluded.reason, /110대/);
});

test('detect corrupted passenger records despite unchanged published metrics', async () => {
  const directory = new URL('../sumo/', import.meta.url);
  await assert.rejects(readReplay(directory, '../A'), /이름/);
  const meta = await readReplay(directory, 'meta'), run = await readReplay(directory, 'A');
  run.taxis[0].m[0][0]++;
  assert.throws(() => inspectReplay(meta, 'A', run), /일행 불일치/);
});
