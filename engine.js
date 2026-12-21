// 빠른 계산용 이벤트 모형. 네트워크 혼잡은 SUMO 기록에서 별도로 확인한다.
(function (root) {
  "use strict";
  const {defaults, entries} = globalThis.NmmParams;

  function validate(policy, P, G, seed) {
    if (!["A", "B", "C"].includes(policy)) throw new RangeError("정책은 A·B·C 중 하나여야 합니다.");
    if (!Number.isInteger(seed) || seed < 0 || seed > 0xffffffff) throw new RangeError("시드는 32비트 음이 아닌 정수여야 합니다.");
    for (const e of entries) {
      const v = P[e.key], array = Array.isArray(e.value);
      if (Array.isArray(v) !== array || !(array ? v : [v]).every(x => Number.isFinite(x) &&
        (!e.integer || Number.isInteger(x)) && x >= e.min && x <= e.max)) {
        throw new RangeError(`${e.label} (${e.key}) 값이 범위를 벗어났습니다.`);
      }
    }
    for (const key of ["party_size_p", "gate_pref"]) {
      if (Math.abs(P[key].reduce((s, p) => s + p, 0) - 1) > 1e-9) throw new RangeError(`${key}의 합이 1이어야 합니다.`);
    }
    if (P.party_size_p.slice(P.seats).some(Boolean)) throw new RangeError("일행 크기가 차량 정원을 초과합니다.");
    if (P.gate_pref.length !== G.zones.length || P.zone_slots.length !== G.zones.length) throw new RangeError("승차 구역과 설정 수가 다릅니다.");
    if (P.extra_min_s > P.extra_max_s) throw new RangeError("목적지 내부 이동 시간 하한이 상한보다 큽니다.");
    if (Math.max(P.taxi_per_min_start, P.taxi_per_min_max) > P.taxi_trials_s * 60) throw new RangeError("초당 기사 유입 횟수가 추첨 횟수보다 큽니다.");
  }

  function rngOf(seed) { // mulberry32
    let a = seed >>> 0;
    return () => { a = (a + 0x6D2B79F5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  }
  const choice = (rnd, w) => { let s = 0; for (const x of w) s += x; let r = rnd() * s; for (let i = 0; i < w.length; i++) { r -= w[i]; if (r < 0) return i; } return w.length - 1; };
  const hav = (a, b) => { const R = 6371000, r = Math.PI / 180, dp = (b[0] - a[0]) * r, dl = (b[1] - a[1]) * r;
    const h = Math.sin(dp / 2) ** 2 + Math.cos(a[0] * r) * Math.cos(b[0] * r) * Math.sin(dl / 2) ** 2; return 2 * R * Math.asin(Math.sqrt(h)); };

  function fare(d, t, endHour = defaults.end_hour, P = defaults) {
    const base = P.fare_base_won + Math.max(0, d - P.fare_base_m) / P.fare_step_m * P.fare_step_won;
    const hour = endHour + Math.floor(t / 3600);
    const night = (hour >= P.fare_night_peak_h || hour < P.fare_night_end_h) ? P.fare_peak_multiplier :
      hour >= P.fare_night_start_h ? P.fare_night_multiplier : 1;
    return Math.round(base * night / P.fare_round_won) * P.fare_round_won;
  }

  function makeParties(P, G, rnd) {
    const st = G.stadium, shape = G.curve.shape, bin = G.curve.bin_s, nz = G.zones.length;
    const w = G.dests.map(d => d.pop_k * Math.exp(-hav(st, [d.lat, d.lon]) / 1000 / P.distance_decay_km));
    const out = []; let people = 0;
    while (people < P.people) {
      let size = choice(rnd, P.party_size_p) + 1; size = Math.min(size, P.people - people);
      const gender = (size === 1 || rnd() < P.same_gender_p) ? (rnd() < P.male_p ? "M" : "F") : "X";
      const b = choice(rnd, shape), t = Math.floor(b * bin + rnd() * bin);
      const dest = nz + choice(rnd, w), optin = rnd() < P.optin;
      const extra = P.extra_min_s + Math.floor(rnd() * (P.extra_max_s - P.extra_min_s + 1));
      out.push({ id: 0, t_req: t, size, gender, optin, dest, extra, zone: -1, group: -1, t_release: -1, t_at_zone: -1, t_board: -1 });
      people += size;
    }
    out.sort((a, b) => a.t_req - b.t_req); out.forEach((p, i) => p.id = i);
    return out;
  }

  function Router(G, P) {
    const T = G.T, D = G.D;
    const soloTime = (p, zone) => T[zone][p.dest] + p.extra;
    const soloDistance = (p, zone) => D[zone][p.dest] + p.extra * P.extra_mps;
    const price = (distance, t) => fare(distance, t, P.end_hour, P);
    const soloPrices = new Float64Array(P.seats);

    // 매번 재조합할 때 후보가 수만 건이다. 경로 검증은 한곳에서 수행하되
    // 실제로 선택한 조에 대해서만 일행별 도착 시각과 분담금을 저장한다.
    function routeTime(order, zone, t, details) {
      let duration = 0, distance = 0, sum = 0;
      for (let i = 0; i < order.length; i++) {
        const p = order[i], direct = soloTime(p, zone), meters = soloDistance(p, zone);
        if (!i) {
          duration = direct;
          distance = meters;
        } else {
          const prev = order[i-1], same = prev.dest === p.dest;
          const extra = same ? 0 : prev.extra * P.leg_extra_frac;
          duration += P.drop_dwell_s + (same ? 0 : T[prev.dest][p.dest]) + p.extra + Math.floor(extra);
          distance += (same ? 0 : D[prev.dest][p.dest]) + (p.extra + extra) * P.extra_mps;
        }
        if (duration - direct > Math.max(P.detour_min_s, P.detour_frac * direct)) return Infinity;
        if (details) details.ride[p.id] = duration;
        soloPrices[i] = price(meters, t);
        sum += soloPrices[i];
      }
      if (order.length === 1) {
        if (details) details.total = details.shares[order[0].id] = sum;
        return duration;
      }
      const total = price(distance, t) * P.pooled_premium;
      if (total >= sum) return Infinity;
      for (let i = 0; i < order.length; i++) {
        const share = Math.round(total * soloPrices[i] / sum / P.fare_round_won) * P.fare_round_won;
        if (share >= soloPrices[i]) return Infinity;
        if (details) details.shares[order[i].id] = share;
      }
      if (details) details.total = Math.round(total);
      return duration;
    }
    function evaluate(order, zone, t) {
      const result = {ride: {}, shares: {}};
      result.t = routeTime(order, zone, t, result);
      return Number.isFinite(result.t) ? result : null;
    }

    function formGroups(waiting, zone, t) {
      const pool = waiting.sort((a, b) => soloTime(b, zone) - soloTime(a, zone));
      const used = new Set(), groups = [];
      for (const seed of pool) {
        if (used.has(seed.id)) continue;
        const order = [seed];
        used.add(seed.id);
        let room = P.seats - seed.size;
        while (room > 0) {
          let bestTime = Infinity, bestIndex, best;
          const trial = new Array(order.length + 1);
          for (const c of pool) {
            if (used.has(c.id) || c.gender !== seed.gender || c.size > room) continue;
            // 후보를 앞에서 뒤로 한 칸씩 옮긴다. 동률은 기존 순서 우선.
            for (let i = 0; i < order.length; i++) trial[i+1] = order[i];
            for (let pos = 0; pos <= order.length; pos++) {
              trial[pos] = c;
              const duration = routeTime(trial, zone, t);
              if (duration < bestTime) { bestTime = duration; bestIndex = pos; best = c; }
              trial[pos] = order[pos];
            }
          }
          if (!best) break;
          order.splice(bestIndex, 0, best);
          room -= best.size;
          used.add(best.id);
        }
        groups.push(order);
      }
      return groups;
    }
    const soloFare = (p, zone, t) => price(soloDistance(p, zone), t);
    return {soloTime, soloFare, evaluate, formGroups};
  }

  function run(policy, overrides, G, seed, {paired = false} = {}) {
    const P = {...defaults, ...overrides};
    validate(policy, P, G, seed);
    // 기존 4인자 호출은 프로토타입의 순차 난수를 그대로 재생한다.
    // 비교 실험에서는 정책과 무관한 시간축에서 기사 유입을 추첨한다.
    // 거절은 일행 ID, 진입로와 복귀는 최초 유입 시각·시행 번호와 운행 차수에 묶는다.
    const legacy = paired ? null : rngOf(seed * 7919 + policy.charCodeAt(0));
    const source = Math.imul(seed, 0x9e3779b1);
    const supply = paired ? rngOf(source ^ 0x4d8e6aa9) : legacy;
    const draw = (stream, id, trip = 0) => paired
      ? rngOf(source ^ stream ^ Math.imul(id, 0x85ebca6b) ^ Math.imul(trip, 0xc2b2ae35))()
      : legacy();
    const router = Router(G, P);
    const parties = makeParties(P, G, rngOf(seed)), gate = rngOf(paired ? source ^ 0x5af22a57 : seed + 1);
    const zones = G.zones, nz = zones.length, st = G.stadium, T = G.T;
    const walk = zones.map(z => Math.round(hav(st, [z.lat, z.lon]) * P.walk_detour / P.walk_mps));
    const slots = P.zone_slots;
    const pooling = policy !== "A" && P.optin > 0 && (P.taxi_per_min_start > 0 || P.taxi_per_min_max > 0);
    if (policy === "C" && !walk.some(time => time <= P.walk_limit_s)) throw new RangeError("도보 한도 안에 승차 구역이 없습니다.");
    for (const p of parties) p.zone = choice(gate, P.gate_pref);
    const groups = new Map(), final = [], taxis = [], zq = zones.map(() => []), inSlot = zones.map(() => []);
    const load = zones.map(() => 0), timeline = [], events = [], returning = [];
    const ready = new Set(), arrivals = new Map();
    let boarded = 0, nxt = 0, gid = 0;

    function newGroup(members, zone, t) {
      const ev = router.evaluate(members, zone, t); if (!ev) return null;
      const g = { id: gid++, members, zone, ride: ev.ride, route_s: ev.t, fare: ev.total, shares: ev.shares, t_eval: t, taxi: null };
      for (const p of members) p.group = g.id;
      g.priority = policy === "C" ? Math.max(...members.map(p => p.t_at_zone)) : Math.min(...members.map(p => p.t_req));
      groups.set(g.id, g); ready.add(g); return g;
    }
    function chooseZoneC(p, t) {
      const start = Math.max(p.t_req + P.concourse_s, t);
      let best = -1, earliest = Infinity;
      for (let z = 0; z < nz; z++) {
        if (walk[z] > P.walk_limit_s) continue;
        const queue = load[z] * (P.board_s + P.queue_margin_s) / slots[z];
        const board = Math.max(start + walk[z], t + queue);
        if (board < earliest) { earliest = board; best = z; }
      }
      return best;
    }
    function arrive(p, t) {
      if (policy === "C") p.zone = chooseZoneC(p, t);
      p.t_release = t; p.t_at_zone = Math.max(p.t_req + P.concourse_s, t) + walk[p.zone]; load[p.zone]++;
      newGroup([p], p.zone, t);
    }
    const drop = g => { ready.delete(g); groups.delete(g.id); };
    function regroup(t) {
      for (let z = 0; z < nz; z++) {
        const free = [];
        for (const g of ready) if (g.zone === z && g.members.every(p => p.optin && p.gender !== "X")) free.push(g);
        if (free.length < 2 && !free.some(g => g.members.length > 1)) continue;
        const members = free.flatMap(g => g.members); free.forEach(drop);
        for (const order of router.formGroups(members, z, t)) if (!newGroup(order, z, t)) order.forEach(p => newGroup([p], z, t));
      }
    }
    const rate = t => (P.taxi_per_min_start + (P.taxi_per_min_max - P.taxi_per_min_start) * Math.min(1, Math.max(0, t) / P.taxi_ramp_s)) / 60;
    function dispatch(t, driverId, trip = 0, backFrom = null) {
      let g;
      for (const candidate of ready) if (!g || candidate.priority < g.priority) g = candidate;
      if (!g) return;
      if (g.members.length > 1) {
        const stay = g.members.filter(p => draw(0xf624dc01, p.id) >= P.decline_p);
        if (stay.length < g.members.length) {
          drop(g);
          for (const p of g.members) if (!stay.includes(p)) { p.optin = false; newGroup([p], g.zone, t); }
          g = stay.length ? newGroup(stay, g.zone, t) : null;
          if (!g) { stay.forEach(p => newGroup([p], p.zone, t)); return; }
        }
      }
      const entry = backFrom == null ? Math.floor(draw(0x464f42c3, driverId) * G.entries) : G.toward[g.zone][backFrom - nz];
      const tin = G.inPaths[entry][g.zone].t;
      const tx = { id: taxis.length, group: g.id, zone: g.zone, entry, t_spawn: t, t_arrive: t + tin, t_slot: null, t_board: null, t_depart: null,
        src: backFrom == null ? "new" : "return", t_end: null, t_back: null };
      tx.driver_id = driverId;
      tx.trip = trip;
      g.taxi = tx; taxis.push(tx); final.push(g); ready.delete(g);
      if (!arrivals.has(tx.t_arrive)) arrivals.set(tx.t_arrive, []);
      arrivals.get(tx.t_arrive).push(tx);
    }

    let t = 0;
    while (t < P.max_t_s) {
      while (nxt < parties.length && parties[nxt].t_req <= t) arrive(parties[nxt++], t);
      if (pooling && t % P.pool_every_s === 0) regroup(t);
      while (returning.length && returning[0][0] <= t) {
        const [, src, previous] = returning.shift();
        if (ready.size) dispatch(t, previous.driver_id, previous.trip + 1, src);
      }
      if (paired || ready.size) {
        const p = rate(t) / P.taxi_trials_s;
        for (let k = 0; k < P.taxi_trials_s; k++) {
          if (supply() < p && ready.size) dispatch(t, t * P.taxi_trials_s + k);
        }
      }
      const arriving = arrivals.get(t);
      if (arriving) {
        for (const tx of arriving) {
          const z = tx.zone;
          if (inSlot[z].length < slots[z]) { tx.t_slot = t; inSlot[z].push(tx); } else zq[z].push(tx);
        }
        arrivals.delete(t);
      }
      for (let z = 0; z < nz; z++) for (const tx of [...inSlot[z]]) {
        const g = groups.get(tx.group);
        if (tx.t_board == null && g.members.every(p => p.t_at_zone <= t)) {
          tx.t_board = t; tx.t_depart = t + P.board_s + P.board_extra_s * (g.members.length - 1);
          for (const p of g.members) p.t_board = t;
          boarded += g.members.reduce((s, p) => s + p.size, 0);
          tx.t_end = tx.t_depart + g.route_s;
          if (draw(0x1ddc564b, tx.driver_id, tx.trip) < P.return_p) { const last = g.members[g.members.length - 1].dest; tx.t_back = tx.t_end + T[last][g.zone];
            let i = returning.length; while (i && returning[i - 1][0] > tx.t_back) i--; returning.splice(i, 0, [tx.t_back, last, tx]); }
          if (g.members.length > 1) events.push({ t, type: "pool", g: g.id });
        }
        if (tx.t_depart != null && tx.t_depart <= t) {
          inSlot[z].splice(inSlot[z].indexOf(tx), 1); load[z] -= g.members.length; groups.delete(g.id);
          if (zq[z].length) { const q = zq[z].shift(); q.t_slot = t; inSlot[z].push(q); }
        }
      }
      if (t % P.timeline_s === 0) {
        let waiting = 0; for (let i = 0; i < nxt; i++) { const p = parties[i]; if (p.t_board < 0 || p.t_board > t) waiting += p.size; }
        const zp = zones.map(() => 0); for (const g of groups.values()) for (const p of g.members) if (p.t_at_zone <= t && (p.t_board < 0 || p.t_board > t)) zp[g.zone] += p.size;
        timeline.push({ t, boarded, waiting, zone_people: zp, zone_taxi_q: zq.map(q => q.length) });
      }
      if (nxt === parties.length && !groups.size) break;
      t++;
    }
    const result = {policy, parties, groups: final, taxis, timeline, events, walk};
    result.metrics = metrics(result, router, paired);
    return result;
  }

  const avg = xs => xs.reduce((a, b) => a + b, 0) / Math.max(1, xs.length);
  const seats = g => g.members.reduce((s, p) => s + p.size, 0);
  function metrics({parties, groups, taxis, timeline}, router, paired) {
    const waits = [], door = [], ride = [], detour = [], arrival = [];
    const unboarded = parties.reduce((s, p) => s + (p.t_board < 0 ? p.size : 0), 0);
    let saved = 0;
    for (const g of groups) for (const p of g.members) {
      if (g.taxi.t_depart == null) continue;
      const home = g.taxi.t_depart + g.ride[p.id];
      saved += router.soloFare(p, g.zone, g.t_eval) - g.shares[p.id];
      for (let k = 0; k < p.size; k++) {
        arrival.push(home);
        waits.push(p.t_board - p.t_req);
        door.push(home - p.t_req);
        ride.push(g.ride[p.id]);
        if (g.members.length > 1) detour.push(g.ride[p.id] - router.soloTime(p, g.zone));
      }
    }

    // §2.6 귀가 시간은 공연 종료부터 하차까지다. 백분위수는 승객별 최근접 순위로 계산한다.
    // 기존 화면용 지표는 원래의 반올림과 순위 정의를 유지한다. 반복 실험에서는 원값을 쓴다.
    const round = (x, scale = 10) => paired ? x : Math.round(x * scale) / scale;
    const minutes = s => unboarded ? null : round(s / 60);
    const rank = (sorted, q) => sorted[Math.ceil(q * sorted.length) - 1];
    const p95 = xs => {
      xs.sort((a, b) => a - b);
      return paired ? rank(xs, 0.95) : xs[Math.floor(xs.length * 0.95)];
    };
    arrival.sort((a,b) => a-b);
    const arrivalAt = q => unboarded ? null : rank(arrival, q) / 60;
    const pooled = groups.filter(g => g.members.length > 1);
    const placed = groups.flatMap(g => g.members.map(p => p.id));
    const uniqueParties = new Set(placed).size;
    const occupiedUntil = new Map();
    let overlap = 0;
    // 한 조에 여러 차량이 붙거나 복귀한 동일 기사가 이전 운행 중 재배정된 경우를 검출한다.
    for (const tx of taxis) {
      if (occupiedUntil.get(tx.driver_id) > tx.t_spawn) overlap++;
      occupiedUntil.set(tx.driver_id, tx.t_end ?? Infinity);
    }
    const zonePeak = key => timeline[0][key].map((_, z) => timeline.reduce((m, x) => Math.max(m, x[key][z]), 0));
    return {
      people: parties.reduce((s, p) => s + p.size, 0), unboarded,
      exit_home_avg_min: unboarded ? null : avg(arrival) / 60,
      exit_home_p50_min: arrivalAt(0.5), exit_home_p95_min: arrivalAt(0.95), exit_home_max_min: arrivalAt(1),
      taxi_trips: taxis.length, people_per_taxi: round(avg(groups.map(seats)), 100),
      pooled_people_share: round(pooled.reduce((s, g) => s + seats(g), 0) / Math.max(1, groups.reduce((s, g) => s + seats(g), 0)), 1000),
      wait_avg_min: minutes(avg(waits)), wait_p95_min: minutes(p95(waits)),
      last_board_min: minutes(parties.reduce((t, p) => Math.max(t, p.t_board), 0)),
      home_avg_min: minutes(avg(door)), home_p95_min: minutes(p95(door)), last_home_min: minutes(arrival.at(-1)),
      ride_avg_min: minutes(avg(ride)), detour_avg_min: minutes(avg(detour)),
      taxi_hours: round(groups.reduce((s, g) => s + g.route_s, 0) / 3600, 1),
      return_pickups: taxis.filter(x => x.src === "return").length,
      rider_saving_won: saved, driver_fare_per_trip: round(avg(groups.map(g => g.fare)), 1),
      max_taxi_queue: zonePeak("zone_taxi_q"), max_zone_people: zonePeak("zone_people"),
      party_missing_or_duplicated: (parties.length - uniqueParties) + (placed.length - uniqueParties),
      taxi_double_assigned: overlap + taxis.length - new Set(taxis.map(x => x.group)).size,
    };
  }

  root.NmmSim = globalThis.NmmSim = { run, fare };
})(typeof window !== "undefined" ? window : globalThis);
