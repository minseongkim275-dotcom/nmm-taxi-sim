// 브라우저용 시뮬 엔진: sim/ (Python) 의 demand·pooling·engine 을 그대로 옮긴 것.
// 규칙을 바꾸면 Python 쪽도 같이 바꿀 것 (tests/는 Python 엔진을 검증, check_engine_js.mjs 가 두 엔진 결과를 비교).
(function (root) {
  const EXTRA_MPS = 7.0, MAX_T = 6 * 3600;

  function rngOf(seed) { // mulberry32
    let a = seed >>> 0;
    return () => { a = (a + 0x6D2B79F5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  }
  const choice = (rnd, w) => { let s = 0; for (const x of w) s += x; let r = rnd() * s; for (let i = 0; i < w.length; i++) { r -= w[i]; if (r < 0) return i; } return w.length - 1; };
  const hav = (a, b) => { const R = 6371000, r = Math.PI / 180, dp = (b[0] - a[0]) * r, dl = (b[1] - a[1]) * r;
    const h = Math.sin(dp / 2) ** 2 + Math.cos(a[0] * r) * Math.cos(b[0] * r) * Math.sin(dl / 2) ** 2; return 2 * R * Math.asin(Math.sqrt(h)); };

  function fare(d, t, endHour) {
    const base = 4800 + Math.max(0, d - 1600) / 131 * 100, hour = endHour + Math.floor(t / 3600);
    const night = (hour >= 23 || hour < 2) ? 1.4 : hour >= 22 ? 1.2 : 1.0;
    return Math.round(base * night / 100) * 100;
  }

  function makeParties(P, G, rnd) {
    const st = G.stadium, shape = G.curve.shape, bin = G.curve.bin_s, nz = G.zones.length;
    const w = G.dests.map(d => d.pop_k * Math.exp(-hav(st, [d.lat, d.lon]) / 1000 / 15));
    const out = []; let people = 0;
    while (people < P.people) {
      let size = choice(rnd, P.party_size_p) + 1; size = Math.min(size, P.people - people);
      const gender = (size === 1 || rnd() < P.same_gender_p) ? (rnd() < 0.5 ? "M" : "F") : "X";
      const b = choice(rnd, shape), t = Math.floor(b * bin + rnd() * bin);
      const dest = nz + choice(rnd, w), optin = rnd() < P.optin, extra = 60 + Math.floor(rnd() * 361);
      out.push({ id: 0, t_req: t, size, gender, optin, dest, extra, zone: -1, group: -1, t_release: -1, t_at_zone: -1, t_board: -1 });
      people += size;
    }
    out.sort((a, b) => a.t_req - b.t_req); out.forEach((p, i) => p.id = i);
    return out;
  }

  function Router(G, P) {
    const T = G.T, D = G.D;
    const solo = (p, z) => [T[z][p.dest] + p.extra, D[z][p.dest] + p.extra * EXTRA_MPS];
    const leg = (a, b) => a.dest === b.dest ? [b.extra, b.extra * EXTRA_MPS]
      : [T[a.dest][b.dest] + b.extra + Math.floor(a.extra / 2), D[a.dest][b.dest] + (b.extra + a.extra / 2) * EXTRA_MPS];
    function evaluate(order, zone, t) {
      const ride = {}; let tt = 0, d = 0;
      order.forEach((p, i) => { const [lt, ld] = i === 0 ? solo(p, zone) : leg(order[i - 1], p); if (i) tt += P.drop_dwell_s; tt += lt; d += ld; ride[p.id] = tt; });
      for (const p of order) { const s = solo(p, zone)[0]; if (ride[p.id] - s > Math.max(P.detour_min_s, P.detour_frac * s)) return null; }
      if (order.length === 1) { const f = fare(d, t, P.end_hour); return { ride, t: tt, d, shares: { [order[0].id]: f }, total: f }; }
      const sf = {}; let sum = 0; for (const p of order) { sf[p.id] = fare(solo(p, zone)[1], t, P.end_hour); sum += sf[p.id]; }
      const total = fare(d, t, P.end_hour) * P.pooled_premium;
      if (total >= sum) return null;
      const shares = {}; for (const id in sf) { shares[id] = Math.round(total * sf[id] / sum / 100) * 100; if (shares[id] >= sf[id]) return null; }
      return { ride, t: tt, d, shares, total: Math.round(total) };
    }
    function bestInsertion(order, c, zone, t) {
      let best = null;
      for (let pos = 0; pos <= order.length; pos++) {
        const trial = [...order.slice(0, pos), c, ...order.slice(pos)], ev = evaluate(trial, zone, t);
        if (ev && (!best || ev.t < best.ev.t)) best = { trial, ev };
      }
      return best;
    }
    function formGroups(waiting, zone, t) {
      const pool = [...waiting].sort((a, b) => solo(b, zone)[0] - solo(a, zone)[0]), used = new Set(), groups = [];
      for (const seed of pool) {
        if (used.has(seed.id)) continue;
        let order = [seed], ev = evaluate(order, zone, t); used.add(seed.id);
        while (order.reduce((s, p) => s + p.size, 0) < P.seats) {
          const room = P.seats - order.reduce((s, p) => s + p.size, 0); let best = null;
          for (const c of pool) {
            if (used.has(c.id) || c.gender !== seed.gender || c.size > room) continue;
            const ins = bestInsertion(order, c, zone, t);
            if (ins && (!best || ins.ev.t < best.ev.t)) best = { ...ins, c };
          }
          if (!best) break;
          order = best.trial; ev = best.ev; used.add(best.c.id);
        }
        groups.push(order);
      }
      return groups;
    }
    return { solo, evaluate, formGroups };
  }

  function run(policy, P, G, seed) {
    const rnd = rngOf(seed * 7919 + policy.charCodeAt(0)), router = Router(G, P);
    const parties = makeParties(P, G, rngOf(seed)), gate = rngOf(seed + 1);
    const zones = G.zones, nz = zones.length, st = G.stadium, T = G.T;
    const walk = zones.map(z => Math.round(hav(st, [z.lat, z.lon]) * P.walk_detour / P.walk_mps));
    const slots = zones.map(z => z.slots), pooling = policy !== "A";
    for (const p of parties) p.zone = choice(gate, P.gate_pref);
    const groups = new Map(), final = [], taxis = [], zq = zones.map(() => []), inSlot = zones.map(() => []);
    const load = zones.map(() => 0), timeline = [], events = [], returning = [];
    let ready = [], boarded = 0, nxt = 0, gid = 0;

    function newGroup(members, zone, t) {
      const ev = router.evaluate(members, zone, t); if (!ev) return null;
      const g = { id: gid++, members, zone, ride: ev.ride, route_s: ev.t, fare: ev.total, shares: ev.shares, t_eval: t, taxi: null };
      for (const p of members) p.group = g.id;
      groups.set(g.id, g); ready.push(g); return g;
    }
    const chooseZoneC = (p, t) => { const start = Math.max(p.t_req + P.concourse_s, t); let best = -1, bv = 1e18;
      for (let z = 0; z < nz; z++) { if (walk[z] > P.walk_limit_s) continue; const v = Math.max(start + walk[z], t + load[z] * (P.board_s + 20) / slots[z]); if (v < bv) { bv = v; best = z; } } return best; };
    function arrive(p, t) {
      if (policy === "C") p.zone = chooseZoneC(p, t);
      p.t_release = t; p.t_at_zone = Math.max(p.t_req + P.concourse_s, t) + walk[p.zone]; load[p.zone]++;
      newGroup([p], p.zone, t);
    }
    const drop = g => { ready = ready.filter(x => x !== g); groups.delete(g.id); };
    function regroup(t) {
      for (let z = 0; z < nz; z++) {
        const free = ready.filter(g => g.zone === z && !g.taxi && g.members.every(p => p.optin && p.gender !== "X"));
        if (free.length < 2 && !free.some(g => g.members.length > 1)) continue;
        const members = free.flatMap(g => g.members); free.forEach(drop);
        for (const order of router.formGroups(members, z, t)) if (!newGroup(order, z, t)) order.forEach(p => newGroup([p], z, t));
      }
    }
    const rate = t => (P.taxi_per_min_start + (P.taxi_per_min_max - P.taxi_per_min_start) * Math.min(1, Math.max(0, t) / P.taxi_ramp_s)) / 60;
    function dispatch(t, backFrom) {
      const waiting = ready.filter(g => !g.taxi); if (!waiting.length) return;
      const key = policy === "C" ? g => Math.max(...g.members.map(p => p.t_at_zone)) : g => Math.min(...g.members.map(p => p.t_req));
      let g = waiting.reduce((a, b) => key(b) < key(a) ? b : a);
      if (g.members.length > 1) {
        const stay = g.members.filter(() => rnd() >= P.decline_p);
        if (stay.length < g.members.length) {
          drop(g);
          for (const p of g.members) if (!stay.includes(p)) { p.optin = false; newGroup([p], g.zone, t); }
          g = stay.length ? newGroup(stay, g.zone, t) : null;
          if (!g) { stay.forEach(p => newGroup([p], p.zone, t)); return; }
        }
      }
      const entry = backFrom == null ? Math.floor(rnd() * G.entries) : G.toward[g.zone][backFrom - nz];
      const tin = G.inPaths[entry][g.zone].t;
      const tx = { id: taxis.length, group: g.id, zone: g.zone, entry, t_spawn: t, t_arrive: t + tin, t_slot: null, t_board: null, t_depart: null,
        src: backFrom == null ? "new" : "return", t_end: null, t_back: null };
      g.taxi = tx; taxis.push(tx); final.push(g);
    }

    let t = 0;
    while (t < MAX_T) {
      while (nxt < parties.length && parties[nxt].t_req <= t) arrive(parties[nxt++], t);
      if (pooling && t % P.pool_every_s === 0) regroup(t);
      while (returning.length && returning[0][0] <= t) { const [, src] = returning.shift(); if (ready.some(g => !g.taxi)) dispatch(t, src); }
      if (ready.some(g => !g.taxi)) for (let k = 0; k < 4; k++) if (rnd() < rate(t) / 4) dispatch(t);
      for (const tx of taxis) if (tx.t_arrive === t) { const z = tx.zone; if (inSlot[z].length < slots[z]) { tx.t_slot = t; inSlot[z].push(tx); } else zq[z].push(tx); }
      for (let z = 0; z < nz; z++) for (const tx of [...inSlot[z]]) {
        const g = groups.get(tx.group);
        if (tx.t_board == null && g.members.every(p => p.t_at_zone <= t)) {
          tx.t_board = t; tx.t_depart = t + P.board_s + P.board_extra_s * (g.members.length - 1);
          for (const p of g.members) p.t_board = t;
          boarded += g.members.reduce((s, p) => s + p.size, 0);
          tx.t_end = tx.t_depart + g.route_s;
          if (rnd() < P.return_p) { const last = g.members[g.members.length - 1].dest; tx.t_back = tx.t_end + T[last][g.zone];
            let i = returning.length; while (i && returning[i - 1][0] > tx.t_back) i--; returning.splice(i, 0, [tx.t_back, last]); }
          if (g.members.length > 1) events.push({ t, type: "pool", g: g.id });
        }
        if (tx.t_depart != null && tx.t_depart <= t) {
          inSlot[z].splice(inSlot[z].indexOf(tx), 1); load[z] -= g.members.length; ready = ready.filter(x => x !== g);
          if (zq[z].length) { const q = zq[z].shift(); q.t_slot = t; inSlot[z].push(q); }
        }
      }
      if (t % 30 === 0) {
        let waiting = 0; for (let i = 0; i < nxt; i++) { const p = parties[i]; if (p.t_board < 0 || p.t_board > t) waiting += p.size; }
        const zp = zones.map(() => 0); for (const g of ready) for (const p of g.members) if (p.t_at_zone <= t && (p.t_board < 0 || p.t_board > t)) zp[g.zone] += p.size;
        timeline.push({ t, boarded, waiting, zone_people: zp, zone_taxi_q: zq.map(q => q.length) });
      }
      if (nxt === parties.length && !ready.length) break;
      t++;
    }
    return { policy, parties, groups: final, taxis, timeline, events, walk, metrics: metrics(parties, final, taxis, timeline, router) };
  }

  const pct = (xs, q) => { const s = [...xs].sort((a, b) => a - b); return s.length ? s[Math.min(s.length - 1, Math.floor(q * s.length))] : 0; };
  const avg = xs => xs.reduce((a, b) => a + b, 0) / Math.max(1, xs.length);
  const r1 = x => Math.round(x * 10) / 10;
  function metrics(parties, groups, taxis, timeline, router) {
    const waits = [], door = [], ride = [], detour = []; let lastHome = 0, saved = 0;
    for (const g of groups) for (const p of g.members) {
      const home = g.taxi.t_depart + g.ride[p.id]; lastHome = Math.max(lastHome, home);
      saved += router.evaluate([p], g.zone, g.t_eval).total - g.shares[p.id];
      for (let k = 0; k < p.size; k++) { waits.push(p.t_board - p.t_req); door.push(home - p.t_req); ride.push(g.ride[p.id]); if (g.members.length > 1) detour.push(g.ride[p.id] - router.solo(p, g.zone)[0]); }
    }
    const seats = g => g.members.reduce((s, p) => s + p.size, 0), pooled = groups.filter(g => g.members.length > 1);
    const placed = groups.flatMap(g => g.members.map(p => p.id));
    return {
      people: parties.reduce((s, p) => s + p.size, 0), unboarded: parties.filter(p => p.t_board < 0).reduce((s, p) => s + p.size, 0),
      taxi_trips: taxis.length, people_per_taxi: Math.round(avg(groups.map(seats)) * 100) / 100,
      pooled_people_share: Math.round(pooled.reduce((s, g) => s + seats(g), 0) / Math.max(1, groups.reduce((s, g) => s + seats(g), 0)) * 1000) / 1000,
      wait_avg_min: r1(avg(waits) / 60), wait_p95_min: r1(pct(waits, 0.95) / 60),
      last_board_min: r1(Math.max(0, ...parties.map(p => p.t_board)) / 60),
      home_avg_min: r1(avg(door) / 60), home_p95_min: r1(pct(door, 0.95) / 60), last_home_min: r1(lastHome / 60),
      ride_avg_min: r1(avg(ride) / 60), detour_avg_min: r1(avg(detour) / 60),
      taxi_hours: Math.round(groups.reduce((s, g) => s + g.route_s, 0) / 3600), return_pickups: taxis.filter(x => x.src === "return").length,
      rider_saving_won: saved, driver_fare_per_trip: Math.round(avg(groups.map(g => g.fare))),
      max_taxi_queue: timeline[0].zone_taxi_q.map((_, z) => Math.max(...timeline.map(x => x.zone_taxi_q[z]))),
      max_zone_people: timeline[0].zone_people.map((_, z) => Math.max(...timeline.map(x => x.zone_people[z]))),
      party_missing_or_duplicated: parties.length - new Set(placed).size + (placed.length - new Set(placed).size),
      taxi_double_assigned: taxis.length - new Set(taxis.map(x => x.group)).size,
    };
  }

  root.NmmSim = { run, fare };
})(typeof window !== "undefined" ? window : globalThis);
