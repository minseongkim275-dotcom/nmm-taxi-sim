import { readFile } from 'node:fs/promises';
import { isDeepStrictEqual } from 'node:util';

// The original files assign JSON to a global. Do not execute their JavaScript.
export async function readReplay(directory, key) {
  if (!/^[A-Za-z0-9_]+$/.test(key)) throw new Error('시나리오 이름 오류');
  const prefix = key === 'meta' ? 'window.SUMO_META=' :
    `(window.SUMO_RUNS=window.SUMO_RUNS||{})["${key}"]=`;
  const text = (await readFile(new URL(`${key}.js`, directory), 'utf8')).trim();
  if (!text.startsWith(prefix) || !text.endsWith(';')) throw new Error('기록 파일 형식 오류');
  return JSON.parse(text.slice(prefix.length, -1));
}

function blank(key) {
  return {
    key, source: 'replay', status: 'invalid', reason: '',
    people: null, home_avg_min: null, wait_avg_min: null, ride_vs_plan: null,
    lost_taxis: null, unboarded: null, max_taxi_queue: null,
    exit_home_avg_min: null, exit_home_p50_min: null, exit_home_p95_min: null,
    exit_home_max_min: null, max_keyframe_gap_s: null, gridlock: null, teleports: null,
  };
}

function verify(condition, message) {
  if (!condition) throw new Error(message);
}

function checkTracks(run, edges) {
  let gap = 0;
  for (const frames of [...run.taxis.map(taxi => taxi.kf), ...run.bg]) {
    verify(frames.length > 0, '차량 궤적 누락');
    let last = null;
    for (const [t, edge, offset] of frames) {
      verify(Number.isFinite(t) && t >= 0 && (last === null || t > last), '궤적 시각 오류');
      verify(Number.isInteger(edge) && Number.isFinite(offset) &&
        offset >= 0 && offset <= edges[edge]?.[0], '도로 위치 오류');
      if (last !== null) gap = Math.max(gap, t - last);
      last = t;
    }
  }
  return gap;
}

export function inspectReplay(meta, key, run) {
  const { metrics, timeline, parties, taxis } = run;
  verify(isDeepStrictEqual(metrics, meta.summary[key]?.metrics) &&
    isDeepStrictEqual(timeline, meta.summary[key]?.timeline), '메타데이터와 재생 기록 불일치');
  for (const [field, label] of [
    ['unboarded', '미탑승'], ['party_missing_or_duplicated', '일행 누락 또는 중복'],
    ['taxi_double_assigned', '택시 중복 배정'], ['lost_taxis', '택시 유실'],
  ]) verify(metrics[field] === 0, `${label} 지표 확인 필요 (${metrics[field] ?? '누락'})`);
  verify(metrics.people === meta.params.people && metrics.people > 0 &&
    parties.length === metrics.parties && taxis.length === metrics.taxi_trips, '수요 또는 운행 건수 불일치');
  verify(timeline.at(-1)?.boarded === metrics.people && timeline.at(-1)?.waiting === 0,
    '마지막 탑승 집계 불일치');
  const queues = meta.zones.map((_, z) => Math.max(...timeline.map(frame => frame.zone_taxi_q[z])));
  verify(isDeepStrictEqual(queues, metrics.max_taxi_queue), '승차장별 최대 대기 행렬 불일치');

  // No party IDs in this export. Compare multiplicities of the five shared fields.
  const remaining = new Map(), taxiIds = new Set(), arrivals = [];
  for (const party of parties) {
    const tuple = JSON.stringify(party);
    remaining.set(tuple, (remaining.get(tuple) ?? 0) + 1);
  }
  let total = 0, fromRequest = 0, waiting = 0;
  for (const taxi of taxis) {
    verify(taxi.id != null && !taxiIds.has(taxi.id), '택시 운행 ID 누락 또는 중복');
    taxiIds.add(taxi.id);
    for (const [size, , request, atZone, board, drop, extra] of taxi.m) {
      const tuple = JSON.stringify([size, taxi.z, request, atZone, board]);
      verify(remaining.get(tuple) > 0, '탑승 기록과 일행 불일치');
      remaining.set(tuple, remaining.get(tuple) - 1);
      verify(Number.isSafeInteger(size) && size > 0 && arrivals.length + size <= metrics.people &&
        [request, atZone, board, drop, extra].every(t => Number.isFinite(t) && t >= 0) &&
        request <= atZone && atZone <= board && board === taxi.t[2] && board <= drop,
      '일행 인원 또는 승하차 시각 오류');
      // Use the replay viewer's arrival time, including its modeled last leg.
      const home = drop + extra;
      for (let i = 0; i < size; i++) arrivals.push(home);
      total += size * home;
      fromRequest += size * (home - request);
      waiting += size * (board - request);
    }
  }
  const n = arrivals.length;
  verify(n === metrics.people && [...remaining.values()].every(v => v === 0), '탑승 일행 누락');
  arrivals.sort((a, b) => a - b);
  const percentile = q => arrivals[Math.ceil(q * n) - 1] / 60;
  const agrees = (value, published) => Number.isFinite(published) && Math.abs(value - published) <= 0.050001;
  verify(agrees(fromRequest / n / 60, metrics.home_avg_min) && agrees(waiting / n / 60, metrics.wait_avg_min) &&
    agrees(percentile(1), metrics.last_home_min), '기록에서 재계산한 도착 또는 대기 시간 불일치');
  return {
    ...blank(key), status: 'partial', reason: '승하차·궤적 대조 완료. 교착·텔레포트 판정 자료 부족',
    people: n, home_avg_min: metrics.home_avg_min, wait_avg_min: metrics.wait_avg_min,
    ride_vs_plan: metrics.ride_vs_plan, lost_taxis: metrics.lost_taxis, unboarded: metrics.unboarded,
    max_taxi_queue: queues, max_keyframe_gap_s: checkTracks(run, meta.edges),
    exit_home_avg_min: total / n / 60, exit_home_p50_min: percentile(0.5),
    exit_home_p95_min: percentile(0.95), exit_home_max_min: percentile(1),
  };
}

export async function auditArchive(directory = new URL('../sumo/', import.meta.url)) {
  const meta = await readReplay(directory, 'meta');
  const runs = [];
  for (const key of meta.keys) {
    try {
      runs.push(inspectReplay(meta, key, await readReplay(directory, key)));
    } catch (error) {
      const reason = error.code === 'ENOENT' ? '재생 파일 누락' :
        error instanceof SyntaxError ? '기록 JSON 오류' : error.message;
      runs.push({ ...blank(key), reason });
    }
  }
  if (!meta.keys.includes('C_60')) {
    runs.push({
      ...blank('C_60'), source: 'spec', gridlock: true, ride_vs_plan: 2.19,
      reason: '명세 1.3절에서 교착으로 제외. 택시 110대 승차장 진입 실패, 운행 시간 계획 대비 2.19배. 원본 기록 미제공',
    });
  }
  return {
    seed: meta.seed,
    note: 'SUMO 단일 시드의 저장 기록입니다. 재생용 위치 표본만으로 연속 정지 시간, 링크 점유율, 텔레포트 횟수를 확인할 수 없습니다.',
    runs,
  };
}
