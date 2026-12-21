// NMMREC/1 • SUMO archive profile. Node and the browser share this codec.
// The viewer only accepts the four exact source recordings shipped in this build.
import fingerprints from "./fingerprints.mjs";

const MAGIC = "NMMREC/1\n";
const PERIOD = 60;
const encoder = new TextEncoder(), decoder = new TextDecoder("utf-8", { fatal: true });
const json = value => encoder.encode(JSON.stringify(value));
const MAX_FILE = 16 * 1024 * 1024, MAX_BLOCK = 4 * 1024 * 1024;

function check(ok, reason = "기록 파일의 형식이 올바르지 않습니다.") {
  if (!ok) throw new Error(reason);
}
async function sha256(bytes) {
  check(globalThis.crypto?.subtle, "기록 파일은 HTTPS 또는 localhost에서 열어 주세요.");
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), x => x.toString(16).padStart(2, "0")).join("");
}

// Each minute starts at an original absolute observation. Include one point
// before and after the interval when available so it can be sought in isolation.
function* chapters(tracks, end) {
  const cursor = new Uint32Array(tracks.length);
  for (let start = 0; start <= end; start += PERIOD) {
    const rows = [];
    tracks.forEach((track, id) => {
      if (track[0][0] >= start + PERIOD || track.at(-1)[0] < start) return;
      const row = [id];
      let t = 0, edge = 0, pos = 0;
      for (let i = Math.max(0, cursor[id] - 1); i < track.length; i++) {
        const [time, e, meters] = track[i], dm = Math.round(meters * 10);
        check(dm / 10 === meters, "원본 위치의 정밀도가 기록 규격보다 높습니다.");
        row.push(time - t, e - edge, dm - pos);
        t = time; edge = e; pos = dm;
        if (t >= start + PERIOD) break;
        cursor[id] = i + 1;
      }
      rows.push(row);
    });
    yield { start, rows };
  }
}

function eventsFor(run) {
  const ids = new Map(), events = [];
  run.parties.forEach((party, id) => {
    const [, zone, request, atZone] = party;
    ids.set(party.join(","), id);
    events.push([request, "request", id, null, zone], [atZone, "at_zone", id, null, zone]);
  });
  check(ids.size === run.parties.length, "일행 ID를 구별할 수 없습니다.");
  for (const taxi of run.taxis) {
    for (const [size, dest, request, atZone, board, drop] of taxi.m) {
      const id = ids.get([size, taxi.z, request, atZone, board].join(","));
      check(id !== undefined, "탑승 일행을 찾지 못했습니다.");
      events.push([board, "board", id, taxi.id, taxi.z], [drop, "drop", id, taxi.id, dest]);
    }
  }
  return events.sort((a, b) => a[0] - b[0]);
}

// Exclude fields cached by the map (expanded paths, colors, display names).
export async function encodeRecording(meta, scenario, run) {
  check(meta.keys.includes(scenario), "저장된 SUMO 시나리오를 선택하세요.");
  const { params, optin_nyc, stadium, zones, dests, edges, seed } = meta;
  const { metrics, timeline, walk_s, parties, bg } = run;
  const taxis = run.taxis.map(({ id, src, z, fare, m, t, ph }, i) => {
    check(id === i);
    return { id, src, z, fare, m, t, ph };
  });
  const tracks = run.taxis.map(x => x.kf).concat(bg);
  const header = {
    profile: "sumo-archive", scenario, seed,
    coordinates: "EPSG:4326 (lon,lat)", roadSHA256: await sha256(json(edges)),
    ids: { taxis: taxis.length, background: bg.length, parties: parties.length },
    periodSeconds: PERIOD, compression: "gzip", hashes: []
  };
  const blocks = [];
  async function append(value) {
    const raw = json(value);
    check(raw.length <= MAX_BLOCK);
    header.hashes.push(await sha256(raw));
    const stream = new Blob([raw]).stream().pipeThrough(new CompressionStream("gzip"));
    blocks.push(await new Response(stream).blob());
  }
  await append({
    map: { params, optin_nyc, stadium, zones, dests, edges },
    run: { metrics, timeline, walk_s, taxis, parties },
    events: eventsFor(run)
  });
  for (const chapter of chapters(tracks, metrics.end_t)) await append(chapter);
  const digest = await sha256(json(header));
  const sizes = blocks.map(x => x.size);
  const prefix = json({ header, sizes });
  const length = new DataView(new ArrayBuffer(4));
  length.setUint32(0, prefix.length, true);
  const file = new Blob([MAGIC, length, prefix, ...blocks], { type: "application/octet-stream" });
  check(file.size <= MAX_FILE);
  return { file, digest, header };
}

async function inflate(block, expected) {
  const stream = block.stream().pipeThrough(new DecompressionStream("gzip"));
  const pieces = [];
  let size = 0;
  const reader = stream.getReader();
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.length;
      check(size <= MAX_BLOCK, "기록 블록이 너무 큽니다.");
      pieces.push(value);
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
  const raw = await new Blob(pieces).arrayBuffer();
  check(await sha256(raw) === expected, "기록 파일의 내용이 손상되었습니다.");
  return JSON.parse(decoder.decode(raw));
}

// No imported code runs. Only decode blocks whose digests match the local manifest.
export async function openRecording(file) {
  check(file.size <= MAX_FILE && file.size >= MAGIC.length + 4, "파일 크기가 올바르지 않습니다.");
  const first = await file.slice(0, MAGIC.length + 4).arrayBuffer();
  check(decoder.decode(first.slice(0, MAGIC.length)) === MAGIC, "NMMREC 버전 1 파일을 선택하세요.");
  const length = new DataView(first).getUint32(MAGIC.length, true);
  check(length > 0 && length <= 65536);
  const start = first.byteLength + length;
  const { header, sizes } = JSON.parse(decoder.decode(await file.slice(first.byteLength, start).arrayBuffer()));
  check(typeof header?.scenario === "string" && Object.hasOwn(fingerprints, header.scenario) &&
    fingerprints[header.scenario] === await sha256(json(header)), "현재 배포본에 등록된 SUMO 기록이 아닙니다.");
  check(Array.isArray(sizes) && sizes.length === header.hashes.length);
  const offsets = [start];
  for (const n of sizes) {
    check(Number.isSafeInteger(n) && n > 0 && n <= MAX_FILE);
    offsets.push(offsets.at(-1) + n);
  }
  check(offsets.at(-1) === file.size, "기록 파일의 길이가 맞지 않습니다.");
  const block = i => inflate(file.slice(offsets[i], offsets[i + 1]), header.hashes[i]);
  return {
    header, catalog: () => block(0),
    minute(index) {
      check(Number.isInteger(index) && index >= 0 && index + 1 < sizes.length, "재생 범위 밖입니다.");
      return block(index + 1);
    }
  };
}

// Convert the compact blocks back into the original shape used by deck.gl.
// Only the observations in the half-open interval belong to this chapter.
export async function readRecording(file, viewerMeta) {
  const { header, catalog, minute } = await openRecording(file);
  const { run, map, events } = await catalog();
  if (viewerMeta) {
    const summary = viewerMeta.summary[header.scenario];
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    check(header.seed === viewerMeta.seed && summary &&
      Object.keys(map).every(k => same(map[k], viewerMeta[k])) &&
      same(summary.metrics, run.metrics) && same(summary.timeline, run.timeline),
      "현재 뷰어의 도로망이나 비교 데이터와 맞지 않습니다.");
  }
  const tracks = Array.from({ length: header.ids.taxis + header.ids.background }, () => []);
  for (let n = 0; n < header.hashes.length - 1; n++) {
    const { start, rows } = await minute(n);
    for (const row of rows) {
      const track = tracks[row[0]];
      let t = 0, e = 0, dm = 0;
      for (let j = 1; j < row.length; j += 3) {
        t += row[j]; e += row[j + 1]; dm += row[j + 2];
        if (t >= start && t < start + PERIOD) track.push([t, e, dm / 10]);
      }
    }
  }
  run.taxis.forEach(tx => { tx.kf = tracks[tx.id]; });
  run.bg = tracks.slice(header.ids.taxis);
  return { header, map, events, run };
}
