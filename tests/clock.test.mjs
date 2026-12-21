import test from 'node:test';
import assert from 'node:assert/strict';
import * as clocks from '../sil/clock.mjs';

test('M3 acknowledges after all due jobs, including same-time insertions, in registration order', async () => {
  const clock = clocks.lockstepClock();
  const log = [];
  clock.schedule(45, async () => {
    await Promise.resolve();
    log.push(['passenger', clock.now()]);
    clock.schedule(45, () => log.push(['late', clock.now()]));
  });
  clock.schedule(15, () => log.push(['driver', clock.now()]));
  clock.schedule(45, () => log.push(['second', clock.now()]));
  clock.schedule(46, () => log.push(['future', clock.now()]));
  assert.deepEqual(await clock.tick(44), { ack: 44 });
  assert.equal(clock.now(), 44);
  assert.deepEqual(log, [['driver', 15]]);
  assert.deepEqual(await clock.tick(45), { ack: 45 });
  assert.deepEqual(log, [['driver', 15], ['passenger', 45], ['second', 45], ['late', 45]]);
  await clock.tick(45);
  assert.equal(log.length, 4);
});

test('M3 wakes at a deadline, skips a cancelled offer and never rewinds for overdue jobs', async () => {
  const clock = clocks.lockstepClock({ epoch: 100 });
  const calls = [];
  const cancel = clock.schedule(114, () => calls.push('expired'));
  cancel();
  clock.schedule(98, () => calls.push(clock.now()));
  const woke = clock.sleep_until(115).then(() => calls.push(clock.now()));
  await clock.sleep_until(99);
  await clock.tick(114);
  assert.deepEqual(calls, [100]);
  await clock.tick(120);
  await woke;
  assert.deepEqual(calls, [100, 115]);
});

test('M3 rejects malformed, concurrent and backwards ticks without corrupting the active tick', async () => {
  const clock = clocks.lockstepClock();
  assert.throws(() => clock.schedule(NaN, () => {}), RangeError);
  assert.throws(() => clock.schedule(5, null), TypeError);
  await assert.rejects(clock.tick(Infinity), RangeError);
  let release;
  clock.schedule(1, () => new Promise(resolve => { release = resolve; }));
  const active = clock.tick(2);
  await assert.rejects(clock.tick(3));
  release();
  assert.deepEqual(await active, { ack: 2 });
  await assert.rejects(clock.tick(1), RangeError);
  assert.equal(clock.now(), 2);
});

test('a failed M3 callback blocks acknowledgement and prevents later ticks from skipping the failure', async () => {
  const clock = clocks.lockstepClock();
  clock.schedule(3, () => { throw new Error('dispatch failed'); });
  await assert.rejects(clock.tick(4), /dispatch failed/);
  await assert.rejects(clock.tick(5));
  assert.equal(clock.now(), 3);
});

test('M2 scales elapsed host milliseconds and future deadlines without firing early', async () => {
  let wall = 7000;
  const timers = new Map();
  const host = {
    now: () => wall,
    setTimeout(fn, ms) { timers.set(fn, wall + ms); return fn; },
    clearTimeout(fn) { timers.delete(fn); },
  };
  async function advance(ms) {
    wall += ms;
    for (const [fn, due] of [...timers]) if (due <= wall) {
      timers.delete(fn);
      fn();
    }
  }
  const clock = clocks.acceleratedClock({ epoch: 100, speed: 10, host });
  const calls = [];
  await advance(1000);
  assert.equal(clock.now(), 110);
  const cancel = clock.schedule(120, () => calls.push('cancelled'));
  cancel();
  const done = clock.sleep_until(155).then(() => calls.push(clock.now()));
  await advance(4499);
  assert.deepEqual(calls, []);
  await advance(1);
  await done;
  assert.deepEqual(calls, [155]);
  clock.schedule(154, () => calls.push(clock.now()));
  await advance(0);
  assert.deepEqual(calls, [155, 155]);
});

test('M2 rejects invalid acceleration and malformed dates', () => {
  for (const speed of [0, 1, 21, Infinity, NaN]) {
    assert.throws(() => clocks.acceleratedClock({ speed }), RangeError);
  }
  assert.throws(() => clocks.acceleratedClock({ speed: 10, epoch: NaN }), RangeError);
});

test('M2 rechecks simulated time before dispatch when a host timer wakes early', () => {
  let wall = 0, wake;
  const host = { now: () => wall, setTimeout(fn) { wake = fn; } };
  const clock = clocks.acceleratedClock({ speed: 20, host });
  const calls = [];
  clock.schedule(15, () => calls.push(clock.now()));
  wall = 749.8;
  wake();
  assert.deepEqual(calls, []);
  wall = 750;
  wake();
  assert.deepEqual(calls, [15]);
});
