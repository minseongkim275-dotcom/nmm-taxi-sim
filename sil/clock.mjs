// Simulated time uses seconds, matching the engine and replay data.
function seconds(t) {
  if (!Number.isFinite(t)) throw new RangeError('유한한 시각을 지정하세요.');
  return t;
}

function timing(now, defer) {
  function schedule(at, job) {
    if (typeof job !== 'function') throw new TypeError('예약한 작업은 함수여야 합니다.');
    return defer(Math.max(seconds(at), now()), job);
  }
  function sleep_until(at) {
    if (seconds(at) <= now()) return Promise.resolve();
    return new Promise(resolve => schedule(at, resolve));
  }
  return { now, schedule, sleep_until };
}

export function lockstepClock({ epoch = 0 } = {}) {
  let current = seconds(epoch), busy = false, failed = false;
  const queue = [];
  function defer(at, job) {
    const entry = { at, job };
    queue.push(entry);
    queue.sort((a, b) => a.at - b.at); // Stable sort preserves registration order.
    return () => { entry.job = null; };
  }
  async function tick(target) {
    if (failed) throw new Error('이전 작업이 실패한 시계입니다.');
    if (busy) throw new Error('앞선 tick의 완료를 기다리세요.');
    if (seconds(target) < current) throw new RangeError('시각을 되돌릴 수 없습니다.');
    busy = true;
    try {
      while (queue.length && queue[0].at <= target) {
        const { at, job } = queue.shift();
        if (!job) continue;
        current = at;
        await job();
      }
      current = target;
      return { ack: target };
    } catch (error) {
      failed = true;
      throw error;
    } finally {
      busy = false;
    }
  }
  return { ...timing(() => current, defer), tick };
}

const system = {
  now: () => performance.now(),
  setTimeout: (job, ms) => setTimeout(job, ms),
  clearTimeout: id => clearTimeout(id),
};

export function acceleratedClock({ epoch = 0, speed, host = system } = {}) {
  seconds(epoch);
  if (!Number.isFinite(speed) || speed < 2 || speed > 20) {
    throw new RangeError('M2 배속은 2~20 사이여야 합니다.');
  }
  const start = host.now();
  const now = () => epoch + (host.now() - start) * speed / 1000;
  function defer(at, job) {
    let id;
    function arm() {
      const wait = Math.max(0, Math.ceil((at - now()) * 1000 / speed));
      id = host.setTimeout(() => now() < at ? arm() : job(), Math.min(wait, 2 ** 31 - 1));
    }
    arm();
    return () => host.clearTimeout(id);
  }
  return timing(now, defer);
}
