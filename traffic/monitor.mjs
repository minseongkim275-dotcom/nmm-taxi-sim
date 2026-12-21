import '../params/registry.js';

const isId = id => typeof id === 'string' && id.trim() !== '';
const nonnegative = value => Number.isFinite(value) && value >= 0;
const share = value => nonnegative(value) && value <= 1;

// Each tick is a complete snapshot of the microscopic region. Do not interpolate
// between sparse replay positions or infer teleports from disappearing vehicles.
export function createMonitor({ maxTeleportRate = null } = {}) {
  const {
    traffic_sample_s: period, traffic_stopped_s: duration,
    traffic_curb_m: radius, traffic_gridlock_share: limit,
  } = globalThis.NmmParams.defaults;
  if (maxTeleportRate !== null && !share(maxTeleportRate)) throw new Error('텔레포트 한도는 0~1 범위입니다.');
  const seen = new Set();
  let last = -1, previous = new Map(), firstGridlock = null, teleports = 0;
  let missingOccupancy = false, missingTeleports = false;

  function tick({ t, vehicles, occupancy, teleport_ids: events }) {
    if (t !== last + 1 || !Array.isArray(vehicles)) {
      throw new Error('t=0부터 매초 모든 차량을 순서대로 기록하세요.');
    }
    if (events == null) missingTeleports = true;
    else {
      if (!Array.isArray(events) || events.some(id => !isId(id)) || new Set(events).size !== events.length) {
        throw new Error(`${t}초 텔레포트 ID 오류`);
      }
      for (const id of events) {
        seen.add(id);
        previous.delete(id); // a new uninterrupted stop cannot span a teleport
      }
      teleports += events.length;
    }
    const current = new Map();
    let stopped = 0, stalled = 0, curbTaxis = 0;
    for (const { id, speed_mps, taxi, planned_stop, curb_m } of vehicles) {
      if (!isId(id) || current.has(id) || !nonnegative(speed_mps) ||
          typeof taxi !== 'boolean' || typeof planned_stop !== 'boolean' || (taxi && !nonnegative(curb_m))) {
        throw new Error(`${t}초 차량 ID 중복 또는 관측값 오류`);
      }
      seen.add(id);
      const old = previous.get(id);
      if (speed_mps === 0) stopped++;
      const blocked = speed_mps === 0 && !planned_stop;
      const since = blocked ? old?.since ?? t : null;
      const near = blocked && taxi && curb_m <= radius ? old?.near ?? t : null;
      current.set(id, { since, near });
      if (since !== null && t - since >= duration) stalled++;
      if (near !== null && t - near >= duration) curbTaxis++;
    }
    previous = current;
    last = t;
    const total = vehicles.length;
    if (!firstGridlock && stalled > 0 && stalled / total >= limit) {
      firstGridlock = { t, stalled, total };
    }
    if (t % period !== 0) return null;
    if (occupancy != null && (typeof occupancy !== 'object' || Array.isArray(occupancy) ||
      !Object.values(occupancy).every(share))) throw new Error(`${t}초 링크 점유율 오류`);
    const links = occupancy && Object.keys(occupancy).length ? occupancy : null;
    if (!links) missingOccupancy = true;
    return {
      t, total, stopped, stalled, curb_taxis_stalled: curbTaxis, occupancy: links,
      teleports: missingTeleports ? null : teleports,
    };
  }

  function summary() {
    if (last === -1) throw new Error('관측 기록이 비어 있습니다.');
    const issues = [], missing = [];
    const rate = missingTeleports || !seen.size ? null : teleports / seen.size;
    if (firstGridlock) {
      const { t, stalled, total } = firstGridlock;
      issues.push(`${t}초 교착 의심 (차량 ${total}대 중 ${stalled}대가 ${duration}초 이상 정지)`);
    }
    if (rate !== null && maxTeleportRate !== null && rate > maxTeleportRate) {
      issues.push(`텔레포트 한도 초과 (${teleports}건 / ${seen.size}대)`);
    }
    if (!seen.size) missing.push('차량 관측 없음');
    if (missingOccupancy) missing.push('링크 점유율 누락');
    if (missingTeleports) missing.push('텔레포트 기록 누락');
    if (maxTeleportRate === null) missing.push('텔레포트 한도 미설정');
    return {
      status: issues.length ? 'invalid' : missing.length ? 'partial' : 'valid',
      reasons: [...issues, ...missing],
      end_s: last, gridlock: seen.size ? Boolean(firstGridlock) : null, first_gridlock: firstGridlock,
      vehicles: seen.size, teleports: missingTeleports ? null : teleports, teleport_rate: rate,
      policy: { sample_s: period, stopped_s: duration, curb_m: radius,
        gridlock_share: limit, max_teleport_rate: maxTeleportRate },
    };
  }
  return { tick, summary };
}
