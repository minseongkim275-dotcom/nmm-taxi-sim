const RAD = Math.PI / 180, METRES = 111320;
const gap = (a, b) => Math.hypot((b[0] - a[0]) * Math.cos(b[1] * RAD), b[1] - a[1]) * METRES;

export function createTracks(edges, links) {
  const roads = edges.map(([size, pts]) => {
    const cum = [0];
    for (let i = 1; i < pts.length; i++) cum.push(cum[i - 1] + gap(pts[i - 1], pts[i]));
    return {pts, cum, L: cum.at(-1) || 1, size: size || 1};
  });
  const along = (road, pos) => Math.max(0, Math.min(road.L, pos * road.L / road.size));

  function pointOn(road, d) {
    let i = 1;
    while (i < road.cum.length - 1 && road.cum[i] < d) i++;
    const a = road.pts[i - 1], b = road.pts[i] ?? a, f = (d - road.cum[i - 1]) / ((road.cum[i] - road.cum[i - 1]) || 1);
    return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f];
  }

  function expand(kf) {
    const path = [], ts = [], cuts = new Set();
    kf.forEach(([t, e, pos], i) => {
      const road = roads[e], d = along(road, pos), here = pointOn(road, d);
      if (i) {
        const [t0, e0, pos0] = kf[i - 1], old = roads[e0], d0 = along(old, pos0), link = links[`${e0},${e}`];
        const between = e0 === e ? road.pts.filter((_, j) => road.cum[j] > d0 && road.cum[j] < d)
          : link && [...old.pts.filter((_, j) => old.cum[j] > d0), ...link, ...road.pts.filter((_, j) => road.cum[j] < d)];
        if (!between) cuts.add(path.length - 1);
        else {
          const far = [];
          let total = 0, last = path.at(-1);
          for (const p of [...between, here]) { far.push(total += gap(last, p)); last = p; }
          between.forEach((p, j) => { path.push(p); ts.push(t0 + (t - t0) * far[j] / (total || 1)); });
        }
      }
      path.push(here); ts.push(t);
    });
    return {path, ts, cuts};
  }
  return {expand};
}

export function at({path, ts, cuts}, t) {
  if (!ts.length || t < ts[0] || t > ts.at(-1)) return null;
  let lo = 0, hi = ts.length - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (ts[m] <= t) lo = m; else hi = m; }
  if (t >= ts[hi]) lo = hi;
  if (cuts.has(lo)) {
    if (t > ts[lo]) return null;
    hi = lo;
  }
  const f = ts[hi] > ts[lo] ? (t - ts[lo]) / (ts[hi] - ts[lo]) : 0, a = path[lo], b = path[hi];
  const pos = [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f];
  const same = (p, q) => Math.hypot(p[0] - q[0], p[1] - q[1]) < 2e-6;
  let j = hi, k = lo;
  while (j < path.length - 1 && !cuts.has(j) && same(path[j], a)) j++;
  while (k > 0 && !cuts.has(k - 1) && same(path[k], path[j])) k--;
  const p = path[k], q = path[j];
  return {pos, hd: Math.atan2((q[0] - p[0]) * Math.cos(pos[1] * RAD), q[1] - p[1]) / RAD, lo};
}

export function pieces(full, from = full.ts[0], to = full.ts.at(-1)) {
  const out = [];
  let path = [], ts = [];
  const add = (p, t) => { path.push(p); ts.push(t); };
  const close = () => { if (path.length > 1) out.push({path, ts}); path = []; ts = []; };
  const first = at(full, from), last = at(full, to);
  if (first) add(first.pos, from);
  full.ts.forEach((t, i) => {
    if (t > from && t < to) add(full.path[i], t);
    if (full.cuts.has(i) && t >= from && t < to) close();
  });
  if (last) add(last.pos, to);
  close();
  return out;
}
