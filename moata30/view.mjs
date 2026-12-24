// SUMO coordinates are in metres, with north pointing up. Camera units are CSS pixels.
export async function readJSON(response) {
  if (!response.ok) throw Error(`데이터 요청 실패 (HTTP ${response.status})`);
  const file = await response.blob();
  const [a, b] = new Uint8Array(await file.slice(0, 2).arrayBuffer());
  if (a !== 31 || b !== 139) return new Response(file).json();
  if (!globalThis.DecompressionStream) throw Error("gzip 압축을 풀 수 있는 최신 브라우저가 필요합니다.");
  return new Response(file.stream().pipeThrough(new DecompressionStream("gzip"))).json();
}

export function assertNetwork(roads, plan) {
  if (!roads.net_sha256 || roads.net_sha256 !== plan.net_sha256)
    throw Error("도로망과 배차 계획의 버전이 일치하지 않습니다. 새로고침해 주세요.");
}

export function distanceMeters(row, [x, y]) {
  return row.distance_m ?? Math.hypot(row.destination[0] - x, row.destination[1] - y);
}

export function curbFields(curb) {
  const offset = Number.isFinite(curb.offset_m) ? curb.offset_m.toFixed(2) + " m" : "–";
  return [curb.street?.trim() || "이름 없는 도로", offset, curb.edge];
}

export function clock(seconds) {
  const s = Math.round(seconds);
  return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
    .map(n => String(n).padStart(2, "0")).join(":");
}

export function assignment(rows, id) {
  return rows.find(row => String(row.id) === String(id)) ?? rows[0];
}

export function statistics(rows) {
  const counts = {A: 0, B: 0, C: 0};
  let total = 0;
  for (const row of rows) {
    counts[row.zone]++;
    total += row.pickup - row.requested;
  }
  return {counts, meanSeconds: rows.length ? total / rows.length : null};
}

export function screen(c, [x, y]) {
  return [c.w / 2 + (x - c.x) * c.k, c.h / 2 - (y - c.y) * c.k];
}

export function fit(w, h, points, padding = 36, minSpan = 1, maxScale = 5) {
  let west = Infinity, east = -Infinity, north = -Infinity, south = Infinity;
  for (const [x, y] of points) {
    west = Math.min(west, x); east = Math.max(east, x);
    south = Math.min(south, y); north = Math.max(north, y);
  }
  const k = Math.min(maxScale, Math.max(1, w - padding * 2) / Math.max(minSpan, east - west),
    Math.max(1, h - padding * 2) / Math.max(minSpan, north - south));
  return {w, h, k, x: (east + west) / 2, y: (north + south) / 2};
}

export function zoomAt(c, x, y, factor, maxScale = 5) {
  const k = Math.max(Math.min(c.w, c.h) / 84000, Math.min(maxScale, c.k * factor));
  const delta = 1 / c.k - 1 / k;
  return {...c, k, x: c.x + (x - c.w / 2) * delta, y: c.y - (y - c.h / 2) * delta};
}

export function closestTrip(rows, c, x, y, radius = 12) {
  let hit = null, best = radius;
  for (const row of rows) {
    const [px, py] = screen(c, row.destination);
    const distance = Math.hypot(px - x, py - y);
    if (distance < best) { best = distance; hit = row; }
  }
  return hit;
}

export function rankLimit(c) {
  const span = Math.max(c.w, c.h) / c.k;
  return span > 24000 ? 1 : span > 7500 ? 2 : 3;
}

// A road is indexed by its entire bounding box, including empty space between
// vertices. Query stamps avoid redrawing long roads that span several cells.
export function indexRoads(roads, cell = 1200) {
  const tiles = new Map(), seen = new Uint32Array(roads.length);
  const bounds = new Float64Array(roads.length * 4);
  let stamp = 0;
  const bin = value => Math.floor(value / cell);
  let left = Infinity, right = -Infinity, top = -Infinity, bottom = Infinity;
  for (let id = 0; id < roads.length; id++) {
    const line = roads[id];
    if (line.length < 5 || !(line.length % 2) || ![1, 2, 3].includes(line[0])) {
      throw Error("도로 데이터 형식을 확인해 주세요.");
    }
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    for (let j = 1; j < line.length; j += 2) {
      const x = line[j], y = line[j + 1];
      if (!Number.isFinite(x) || !Number.isFinite(y)) throw Error("도로 좌표가 올바르지 않습니다.");
      x0 = Math.min(x0, x); x1 = Math.max(x1, x);
      y0 = Math.min(y0, y); y1 = Math.max(y1, y);
    }
    bounds.set([x0, y0, x1, y1], id * 4);
    left = Math.min(left, bin(x0)); right = Math.max(right, bin(x1));
    bottom = Math.min(bottom, bin(y0)); top = Math.max(top, bin(y1));
    for (let x = bin(x0); x <= bin(x1); x++) {
      for (let y = bin(y0); y <= bin(y1); y++) {
        const key = x + "," + y;
        if (!tiles.has(key)) tiles.set(key, [[], [], [], []]);
        tiles.get(key)[line[0]].push(id);
      }
    }
  }
  return c => {
    const out = [[], [], [], []], rank = rankLimit(c);
    const dx = (c.w / 2 + 4) / c.k, dy = (c.h / 2 + 4) / c.k;
    const x0 = c.x - dx, x1 = c.x + dx, y0 = c.y - dy, y1 = c.y + dy;
    if (++stamp > 0xffffffff) { stamp = 1; seen.fill(0); }
    for (let x = Math.max(left, bin(x0)); x <= Math.min(right, bin(x1)); x++) {
      for (let y = Math.max(bottom, bin(y0)); y <= Math.min(top, bin(y1)); y++) {
        const tile = tiles.get(x + "," + y);
        if (!tile) continue;
        for (let r = 1; r <= rank; r++) {
          for (const id of tile[r]) {
            if (seen[id] === stamp) continue;
            seen[id] = stamp;
            const i = id * 4;
            if (bounds[i] <= x1 && bounds[i + 2] >= x0 &&
                bounds[i + 1] <= y1 && bounds[i + 3] >= y0) out[r].push(roads[id]);
          }
        }
      }
    }
    return out;
  };
}

const zones = {A: "#ffd16b", B: "#5ce0c8", C: "#c4afff"};
const gold = zones.A, mint = zones.B, ink = "#0b1924";

function polyline(g, points) {
  g.beginPath();
  g.moveTo(...points[0]);
  for (let i = 1; i < points.length; i++) g.lineTo(...points[i]);
}

function circle(g, x, y, r, color) {
  g.beginPath(); g.arc(x, y, r, 0, 2 * Math.PI);
  g.fillStyle = color; g.fill();
}

export function drawNetwork(g, c, {center, boundary, visible}) {
  g.fillStyle = "#0d1b27"; g.fillRect(0, 0, c.w, c.h);
  g.save();
  g.translate(c.w / 2, c.h / 2);
  g.scale(c.k, -c.k);
  g.translate(-c.x, -c.y);
  polyline(g, boundary);
  g.fillStyle = "#122636"; g.fill();

  // Keep the number of commands per stroke bounded on the metropolitan view.
  const roads = visible(c);
  const colors = ["", "#57758c", "#39566d", "#263f53"];
  g.lineJoin = "round";
  g.lineCap = "round";
  for (let rank = 3; rank >= 1; rank--) {
    g.lineWidth = Math.max([0, 1.15, 1, .9][rank] / c.k, [0, 6, 4, 3][rank]);
    g.strokeStyle = colors[rank];
    const lines = roads[rank];
    for (let i = 0; i < lines.length; i += 1200) {
      g.beginPath();
      for (let j = i; j < Math.min(i + 1200, lines.length); j++) {
        const line = lines[j];
        g.moveTo(line[1], line[2]);
        for (let p = 3; p < line.length; p += 2) g.lineTo(line[p], line[p + 1]);
      }
      g.stroke();
    }
  }
  polyline(g, boundary);
  g.strokeStyle = "#7cc4d7"; g.lineWidth = 1.3 / c.k; g.stroke();
  g.restore();

  if (rankLimit(c) === 1) {
    const [x, y] = screen(c, center);
    g.save();
    g.setLineDash([3, 5]);
    g.font = "600 11px system-ui";
    g.strokeStyle = "#b1e4fa55"; g.fillStyle = "#bdd9ec";
    for (const km of [10, 20]) {
      const r = km * 1000 * c.k;
      g.beginPath(); g.arc(x, y, r, 0, 2 * Math.PI); g.stroke();
      g.fillText(km + " km", x + 4, y - r - 5);
    }
    g.restore();
  }
}

export function drawPlan(g, c, rows, trip, curbs, showAll) {
  g.clearRect(0, 0, c.w, c.h);
  const onMap = ([x, y]) => x >= -8 && x <= c.w + 8 && y >= -8 && y <= c.h + 8;
  if (showAll) {
    g.beginPath();
    const r = c.k < .018 ? 1.9 : 3;
    for (const row of rows) {
      const p = screen(c, row.destination);
      if (!onMap(p)) continue;
      g.moveTo(p[0] + r, p[1]); g.arc(...p, r, 0, 2 * Math.PI);
    }
    g.fillStyle = "#90cfffdf"; g.fill();
  }
  g.lineJoin = "round"; g.lineCap = "round";
  polyline(g, trip.path.map(p => screen(c, p)));
  g.lineWidth = 6; g.strokeStyle = "#102331eb"; g.stroke();
  g.lineWidth = 3; g.strokeStyle = gold; g.stroke();

  // All labels are anchored to the source coordinates, even when the three
  // curbs collapse into one symbol in the 60 km overview.
  const used = [];
  g.font = '600 12px system-ui, "Apple SD Gothic Neo", sans-serif';
  g.textBaseline = "middle"; g.textAlign = "center";
  function label([x, y], text, color) {
    const w = g.measureText(text).width + 16;
    for (const [dx, dy] of [[0, -25], [0, 25], [w / 2 + 14, 0], [-w / 2 - 14, 0]]) {
      const a = Math.max(w / 2 + 5, Math.min(x + dx, c.w - w / 2 - 5)), b = y + dy;
      if (b < 15 || b > c.h - 36 || (a + w / 2 > c.w - 57 && b < 110)) continue;
      if (used.some(([u, v, width]) => Math.abs(a - u) < (w + width) / 2 + 5 && Math.abs(b - v) < 26)) continue;
      g.fillStyle = "#091721f2"; g.strokeStyle = color + "99"; g.lineWidth = 1;
      g.beginPath(); g.roundRect(a - w / 2, b - 11, w, 22, 6); g.fill(); g.stroke();
      g.fillStyle = color; g.fillText(text, a, b);
      used.push([a, b, w]);
      break;
    }
  }
  function endpoint(point, text, color) {
    if (!onMap(point)) return;
    circle(g, ...point, 7, ink); circle(g, ...point, 5, color);
    circle(g, ...point, 2, ink);
    if (text) label(point, text, color);
  }

  const detail = c.k >= .09;
  const [ox, oy] = screen(c, trip.origin);
  endpoint([ox, oy], detail ? "택시 출발" : "", "#f3f8ff");
  endpoint(screen(c, trip.destination), "하차", mint);
  for (const key of Object.keys(zones)) {
    const current = key === trip.zone;
    if (!current && !detail) continue;
    const {x, y, name} = curbs[key];
    const p = screen(c, [x, y]);
    if (!onMap(p)) continue;
    if (current) circle(g, ...p, 13, gold + "4d");
    circle(g, ...p, current ? 8 : 6, ink);
    circle(g, ...p, current ? 5.5 : 3.5, zones[key]);
    const text = !detail ? "잠실 · " + key + " 승차장" :
      c.k < .3 ? key + " 승차장" : key + " · " + name;
    label(p, text, zones[key]);
  }
}
