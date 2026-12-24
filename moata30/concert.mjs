// Page behaviour of concert.html. It opens paused at the busiest recorded stand.
import {drawNetwork, fit, indexRoads, readJSON, zoomAt} from "./view.mjs";
import {
  ChunkStore, ZONE_COLORS, assertPart, createLanes, createService, decodeChunk, drawLanes,
  indexLanes, pick, safetyView, taxiState, wallClock
} from "./live.mjs";
import {
  ABSENCE, LEGEND, TAXI_COLORS, ZONES, absence, checkCalls, checkConcert, concertFrame, createParked,
  drawStands, drawTaxis, duration, flowLayout, percent, qualityView, recordNotes, resultRows, sceneList,
  sinceShow, snapshot, taxiLabel
} from "./concert_view.mjs";

const DATA = "data/concert5/", MAX_SCALE = 14, OVERSCAN = 180, STAND_VIEW_M = 110, FLOW_H = 122;
const $ = id => document.getElementById(id);
const text = (id, value) => { $(id).textContent = value; };
const number = value => Number.isFinite(value) ? value.toLocaleString("ko-KR") : "–";
const pressed = (node, value) => node.setAttribute("aria-pressed", String(value));
const element = (tag, content = "", className = "") => {
  const node = document.createElement(tag);
  node.textContent = content;
  if (className) node.className = className;
  return node;
};

function failed(message, detail) {
  const box = $("loading"), retry = element("button", "다시 불러오기");
  retry.onclick = () => location.reload();
  box.className = "loading failed";
  box.hidden = false;
  box.replaceChildren(element("strong", message), element("span", detail), retry);
}

function createReplay(manifest, net, roads, events, parked) {
  const {window: range, curbs, concert} = manifest, {gates, scenes} = concert;
  const clock = t => wallClock(t, manifest.origin_clock);
  const map = $("map"), canvas = $("cars"), g = canvas.getContext("2d"), base = $("base").getContext("2d");
  const network = {center: roads.center, boundary: roads.boundary, visible: indexRoads(roads.roads)};
  const visible = indexLanes(net), service = createService(events);
  const askedAt = new Map(), boardedAt = new Map();
  const spans = new Map((manifest.taxis ?? []).map(([id, first, end]) => [id, [first, end]]));
  let firstZone = scenes.peak.zone;
  for (const [t, event, , request, , zone] of events) {
    if (event === "requested") askedAt.set(request, t);
    if (event === "boarded") {
      if (!boardedAt.size) firstZone = zone;
      boardedAt.set(request, t);
    }
  }
  const store = new ChunkStore(manifest.chunks,
    (c, signal) => fetch(DATA + c.file, {signal}).then(readJSON).then(raw => decodeChunk(assertPart(manifest, raw))),
    {changed: () => wake()});
  const viewButtons = [...document.querySelectorAll("[data-view]")];
  const speedButtons = [...document.querySelectorAll("[data-speed]")];
  const sceneButtons = [], rows = standRows(), pointers = new Map();

  let t = Math.max(range.start, Math.min(range.end, scenes.peak.t));
  let playing = false, speed = 4, camera, painted, view = scenes.peak.zone, blocked = [];
  let selected = "", follow = false, request = 0, last = 0, panelAt = -Infinity, drag = null;
  let frame = {cars: [], counts: null, focus: null}, stale = true, chunk = null;

  function wake() {
    if (!request && camera) request = requestAnimationFrame(tick);
  }

  // ---- Frame ----
  function background() {
    const moved = painted && Math.max(Math.abs(camera.x - painted.x), Math.abs(camera.y - painted.y)) * camera.k;
    if (!painted || painted.k !== camera.k || moved > OVERSCAN) {
      painted = {...camera, w: camera.w + 2 * OVERSCAN, h: camera.h + 2 * OVERSCAN};
      drawNetwork(base, painted, network);
      drawLanes(base, painted, net, visible);
      const metres = [5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000].filter(m => m * camera.k < 100).at(-1) ?? 5;
      $("scale").style.width = metres * camera.k + "px";
      text("scale", metres >= 1000 ? metres / 1000 + " km" : metres + " m");
    }
    const x = (painted.x - camera.x) * camera.k, y = (camera.y - painted.y) * camera.k;
    base.canvas.style.transform = `translate(${x}px,${y}px)`;
  }

  function tick(now) {
    request = 0;
    const elapsed = Math.min(.2, Math.max(0, (now - last) / 1000 || 0));
    last = now;
    let data = store.at(t);
    if (data && playing) { // The clock waits for the recording, never the other way round.
      t = Math.min(range.end, t + elapsed * speed);
      if (t >= range.end) setPlaying(false);
      data = store.at(t);
    }
    const state = service(t);
    chunk = data;
    if (data) {
      const draw = () => concertFrame(net, data, t, camera, state, manifest.vehicles, selected, parked);
      frame = draw();
      if (follow && frame.focus) {
        camera = {...camera, x: frame.focus.x, y: frame.focus.y};
        frame = draw();
      }
      stale = false;
    } else if (stale) {
      // After a jump, the previous time's taxis must not stand beside the new clock.
      frame = {cars: [], counts: null, focus: null};
    }
    const numbers = snapshot(state, gates);
    background();
    g.clearRect(0, 0, camera.w, camera.h);
    drawTaxis(g, camera, frame);
    drawStands(g, camera, net, curbs, numbers.stands, blocked);
    const error = store.error(t);
    $("wait").hidden = !!data;
    if (!data) {
      text("wait-text", error ? "이 구간을 불러오지 못했습니다." : "주행 기록을 불러오는 중입니다.");
      $("retry").hidden = !error;
    }
    text("clock", clock(t));
    if (now - panelAt > 200 || !playing) { panelAt = now; panels(state, numbers); }
    if (playing && !error) wake();
  }

  // ---- Panel ----
  function standRows() {
    const result = {};
    $("stands").replaceChildren(...ZONES.map(zone => {
      const row = element("tr", "", zone.toLowerCase()), head = element("th"), name = element("button");
      const cells = {}, slots = element("span", "", "slots");
      const marks = Array.from({length: curbs[zone].slots}, () => element("i"));
      name.append(element("b", zone), element("span", curbs[zone].name ?? ""));
      name.title = `${zone} 승차대로 지도 이동`;
      name.onclick = () => focus(zone);
      head.append(name);
      slots.append(...marks);
      const used = element("td"), usedText = element("span");
      used.append(slots, usedText);
      row.append(head, used);
      for (const key of ["approaching", "walking", "waiting", "boarded"]) row.append(cells[key] = element("td", "–"));
      result[zone] = {cells, marks, usedText};
      return row;
    }));
    return result;
  }

  function panels(state, {calls, exits, flow, stands}) {
    const at = (t - range.start) / (range.end - range.start), seekbar = $("seek");
    text("since", sinceShow(t, concert.show_end_s));
    text("now-clock", clock(t));
    if (!seekbar.matches(":active")) seekbar.value = String(t);
    seekbar.style.setProperty("--done", at * 100 + "%");
    seekbar.setAttribute("aria-valuetext", `${clock(t)}, ${sinceShow(t, concert.show_end_s)}`);
    for (const {node, scene} of sceneButtons) pressed(node, Math.abs(scene.t - t) < 1);

    for (const key of ["total", "boarded", "assigned", "unassigned"]) text("calls-" + key, number(calls[key]));
    for (const key of ["boarded", "assigned", "unassigned"])
      $("bar-" + key).style.width = (calls.total ? calls[key] / calls.total * 100 : 0) + "%";
    const share = percent(exits.A, calls.total);
    $("exits").replaceChildren("출구별 누적 호출: ", element("b", `A ${number(exits.A)}건${share == null ? "" : ` (${share}%)`}`),
      `, B ${number(exits.B)}건, C ${number(exits.C)}건`);
    drawFlow(flow.A, exits.A);

    for (const zone of ZONES) {
      const s = stands[zone], {cells, marks, usedText} = rows[zone];
      marks.forEach((mark, i) => { mark.className = i < s.occupied ? "on" : ""; });
      usedText.textContent = `${s.occupied}/${curbs[zone].slots}`;
      for (const key of Object.keys(cells)) cells[key].textContent = number(s[key]);
    }
    let hidden = 0;
    if (frame.counts) {
      for (const [first, end] of spans.values()) hidden += t >= first && t <= end;
      hidden = Math.max(0, hidden - frame.counts.taxi);
    }
    $("gap-now").hidden = !hidden;
    text("gap-now", hidden ? `현재 위치 기록 공백 ${hidden}대` : "");
    details(state);
  }

  let flowKey = "";
  function drawFlow(counts, total) {
    const key = JSON.stringify(counts);
    if (key === flowKey) return;
    flowKey = key;
    const parts = [...ZONES.map(z => ({key: z, n: counts[z], label: `${z} 승차대`, color: ZONE_COLORS[z]})),
      {key: "undecided", n: counts.undecided, label: "승차대 미정", color: "#8097a9"}];
    const bands = flowLayout(parts, FLOW_H), f = n => n.toFixed(1);
    const top = bands[0].from - bands[0].size / 2, height = bands.reduce((sum, b) => sum + b.size, 0);
    const middle = FLOW_H / 2;
    $("flow").setAttribute("aria-label", `A 출구 호출 ${total}건. ` + parts.map(p => `${p.label} ${p.n}건`).join(", "));
    $("flow").innerHTML = `<text x="0" y="${middle - 3}">A 출구</text><text class="sub" x="0" y="${middle + 14}">${number(total)}건</text>` +
      (total ? `<rect x="58" y="${f(top)}" width="5" height="${f(height)}" rx="1.5" fill="#dbe7f0"/>` : "") +
      bands.map(({from, to, size, color, label, n, share}) => {
        const h = size / 2;
        const ribbon = n ? `<path d="M65 ${f(from - h)}C125 ${f(from - h)} 125 ${f(to - h)} 184 ${f(to - h)}V${f(to + h)}` +
          `C125 ${f(to + h)} 125 ${f(from + h)} 65 ${f(from + h)}Z" fill="${color}" opacity=".5"/>` : "";
        return ribbon + `<rect x="185" y="${f(to - Math.max(1, h))}" width="5" height="${f(Math.max(2, size))}" rx="1.5" fill="${color}"/>` +
          `<text x="199" y="${f(to + 4.5)}">${label}</text>` +
          `<text x="340" y="${f(to + 4.5)}" text-anchor="end">${number(n)}건${total ? ` ${Math.round(share * 100)}%` : ""}</text>`;
      }).join("");
  }

  function details(state) {
    if (!selected) return;
    const info = taxiState(state, selected), car = frame.focus, call = state.requests.get(info.request);
    text("taxi-id", selected);
    text("taxi-state", taxiLabel(info));
    $("taxi-state").style.color = TAXI_COLORS[info.state];
    text("taxi-speed", car ? car.parked ? "정차" : `${Math.round(car.speed * 3.6)} km/h` : "–");
    $("taxi-gap").hidden = !!car;
    text("taxi-gap", car ? "" : !chunk ? "주행 기록을 불러오는 중입니다."
      : ABSENCE[absence(chunk.vehicles.find(v => v.id === selected), t, spans.get(selected), range.step)]);
    text("taxi-trip", info.trip == null ? "–" : `${info.trip}번째 배정`);
    text("taxi-call", info.request ?? "없음");
    text("taxi-route", call ? `${gates[info.request]} 출구→${info.zone} 승차대` : "–");
    const asked = askedAt.get(info.request);
    text("taxi-passenger", !call ? "없음"
      : call.status === "boarded" ? `호출 ${duration(boardedAt.get(info.request) - asked)} 만에 탑승`
      : `${call.present ? "승차대 도착" : "걷는 중"}, 호출 후 ${duration(Math.floor(t) - asked)}`);
  }

  // ---- Time ----
  function setPlaying(value) {
    if (value && t >= range.end) { t = Math.max(range.start, scenes.show_end.t); stale = true; }
    playing = value;
    $("play").classList.toggle("playing", value);
    $("play").setAttribute("aria-label", value ? "일시정지" : t >= range.end ? "공연 종료부터 다시 재생" : "재생");
    last = performance.now();
    wake();
  }

  function seek(value) {
    t = Math.max(range.start, Math.min(range.end, value));
    stale = true;
    $("play").setAttribute("aria-label", playing ? "일시정지" : "재생");
    panelAt = -Infinity;
    wake();
  }

  // ---- Camera and selection ----
  function mark(key) {
    view = key;
    for (const button of viewButtons) pressed(button, button.dataset.view === key);
  }

  function setFollow(value) {
    follow = value && !!selected;
    pressed($("taxi-follow"), follow);
    text("taxi-follow", follow ? "따라가는 중" : "따라가기");
    if (follow) {
      mark("");
      if (camera.k < 3) camera = {...camera, k: 3.5};
    }
    wake();
  }

  function focus(key) {
    setFollow(false);
    const w = map.clientWidth, h = map.clientHeight, all = ZONES.map(z => [curbs[z].x, curbs[z].y]);
    if (key === "all") camera = fit(w, h, network.boundary, 24);
    else if (key === "stands") camera = fit(w, h, all, Math.min(110, w * .18), 200, MAX_SCALE);
    else camera = fit(w, h, [[curbs[key].x, curbs[key].y]], 20, STAND_VIEW_M, MAX_SCALE);
    mark(key);
    wake();
  }

  function select(id) {
    selected = id;
    frame.focus = frame.cars.find(car => car.id === id) ?? null;
    panelAt = -Infinity;
    $("taxi").hidden = !id;
    if (!id) setFollow(false);
    details(service(t));
    measure();
    wake();
  }

  function zoom(factor, x = camera.w / 2, y = camera.h / 2) {
    if (follow) { x = camera.w / 2; y = camera.h / 2; }
    const least = fit(camera.w, camera.h, network.boundary, 24).k * .8;
    camera = zoomAt(camera, x, y, Math.max(factor, least / camera.k), MAX_SCALE);
    mark("");
    wake();
  }

  // Page controls lying over the map, which stand labels must avoid.
  function measure() {
    const o = map.getBoundingClientRect();
    blocked = ["views", "tools", "legend", "taxi", "scale", "credit"].map($).filter(node => !node.hidden)
      .map(node => node.getBoundingClientRect()).filter(r => r.width)
      .map(r => ({x: r.left - o.left + r.width / 2, y: r.top - o.top + r.height / 2, w: r.width, h: r.height}));
  }

  function resize() {
    const w = map.clientWidth, h = map.clientHeight, dpr = Math.min(2, window.devicePixelRatio || 1);
    if (!w || !h) return;
    for (const [context, pad] of [[g, 0], [base, OVERSCAN]]) {
      const c = context.canvas;
      c.width = Math.round((w + 2 * pad) * dpr); c.height = Math.round((h + 2 * pad) * dpr);
      Object.assign(c.style, {left: -pad + "px", top: -pad + "px", width: w + 2 * pad + "px", height: h + 2 * pad + "px"});
      context.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    painted = null;
    if (view || !camera) focus(view || scenes.peak.zone); else { camera = {...camera, w, h}; wake(); }
    measure();
  }

  // ---- Input ----
  function gestures() {
    const spread = () => {
      const [a, b] = [...pointers.values()];
      return {x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, d: Math.hypot(a.x - b.x, a.y - b.y)};
    };
    canvas.addEventListener("wheel", e => {
      e.preventDefault();
      const delta = e.deltaY * (e.deltaMode === 0 ? 1 : 18);
      zoom(Math.exp(Math.max(-.45, Math.min(.45, -delta * .003))), e.offsetX, e.offsetY);
    }, {passive: false});
    canvas.onpointerdown = e => {
      if (e.button !== 0) return;
      canvas.setPointerCapture(e.pointerId);
      pointers.set(e.pointerId, {x: e.offsetX, y: e.offsetY});
      drag = {camera, x: e.offsetX, y: e.offsetY, moved: pointers.size > 1, pinch: pointers.size === 2 ? spread() : null};
    };
    canvas.onpointermove = e => {
      if (!drag || !pointers.has(e.pointerId)) return;
      pointers.set(e.pointerId, {x: e.offsetX, y: e.offsetY});
      if (drag.pinch && pointers.size === 2) {
        const now = spread();
        zoom(now.d / Math.max(1, drag.pinch.d), now.x, now.y);
        drag.pinch = now;
        return;
      }
      const dx = e.offsetX - drag.x, dy = e.offsetY - drag.y, c = drag.camera;
      if (drag.pinch || (!drag.moved && Math.hypot(dx, dy) < 5)) return;
      if (!drag.moved) { drag.moved = true; setFollow(false); mark(""); }
      camera = {...camera, x: c.x - dx / c.k, y: c.y + dy / c.k};
      wake();
    };
    const release = e => {
      pointers.delete(e.pointerId);
      const [rest] = pointers.values(); // The remaining finger continues from here.
      drag = rest ? {camera, x: rest.x, y: rest.y, moved: true, pinch: null} : null;
    };
    canvas.onpointerup = e => {
      if (drag && !drag.moved) {
        const taxis = frame.cars.filter(car => car.taxi);
        select(pick(taxis, camera, e.offsetX, e.offsetY, e.pointerType === "touch" ? 24 : 16)?.id ?? "");
      }
      release(e);
    };
    canvas.onlostpointercapture = e => { if (pointers.has(e.pointerId)) release(e); };
    canvas.onkeydown = e => {
      const d = 65 / camera.k;
      const steps = {ArrowRight: [d, 0], ArrowLeft: [-d, 0], ArrowUp: [0, d], ArrowDown: [0, -d]};
      if (["+", "="].includes(e.key)) zoom(1.5);
      else if (e.key === "-") zoom(1 / 1.5);
      else if (e.key === "Escape") select("");
      else if (Object.hasOwn(steps, e.key)) {
        setFollow(false); mark("");
        camera = {...camera, x: camera.x + steps[e.key][0], y: camera.y + steps[e.key][1]};
        wake();
      } else return;
      e.preventDefault();
    };
    document.addEventListener("keydown", e => {
      if (e.key !== " " || e.target.closest?.("button,input,a,dialog")) return;
      e.preventDefault();
      setPlaying(!playing);
    });
  }

  function controls() {
    const seekbar = $("seek");
    Object.assign(seekbar, {min: range.start, max: range.end, step: "any", value: t});
    seekbar.oninput = () => seek(Number(seekbar.value));
    seekbar.onkeydown = e => {
      const jump = {ArrowRight: 5, ArrowUp: 5, ArrowLeft: -5, ArrowDown: -5, PageUp: 60, PageDown: -60}[e.key];
      if (!jump) return;
      e.preventDefault();
      seek(t + jump);
    };
    const places = {first_boarding: firstZone, calls: "stands", peak: scenes.peak.zone};
    const list = sceneList(manifest);
    for (const scene of list) {
      const node = element("button", scene.label);
      node.append(element("span", scene.clock));
      node.title = `${scene.clock} ${scene.label} 장면으로 이동`;
      node.onclick = () => { seek(scene.t); if (places[scene.key]) focus(places[scene.key]); };
      sceneButtons.push({node, scene});
    }
    $("scenes").replaceChildren(...sceneButtons.map(row => row.node));
    $("ticks").replaceChildren(...list.map(scene => {
      const tick = element("i");
      tick.style.setProperty("--at", scene.at * 100 + "%");
      return tick;
    }));
    $("play").onclick = () => setPlaying(!playing);
    for (const button of speedButtons) button.onclick = () => {
      speed = Number(button.dataset.speed);
      for (const other of speedButtons) pressed(other, other === button);
    };
    for (const button of viewButtons) button.onclick = () => focus(button.dataset.view);
    $("zoom-in").onclick = () => zoom(1.5);
    $("zoom-out").onclick = () => zoom(1 / 1.5);
    $("taxi-close").onclick = () => select("");
    $("taxi-follow").onclick = () => setFollow(!follow);
    $("retry").onclick = () => { store.retry(); last = performance.now(); wake(); };
    for (const node of [...viewButtons, ...speedButtons, seekbar, $("play"), $("zoom-in"), $("zoom-out")])
      node.disabled = false;
  }

  gestures();
  controls();
  resize();
  setPlaying(false);
  new ResizeObserver(resize).observe(map);
}

// ---- Facts that do not change with the replay clock --------------------------------
function facts(manifest) {
  const {concert, simulation, window: range} = manifest, off = concert.teleport_s === -1;
  const short = t => wallClock(t, manifest.origin_clock).slice(0, 5);
  text("fact-seed", `seed ${manifest.seed ?? "기록 없음"}`);
  text("fact-teleport", off ? "강제 이동 사용 안 함" : `${concert.teleport_s}초 정체 시 강제 이동`);
  text("final-range", `${short(simulation.start)}~${short(simulation.end ?? range.end)}, 재생 시각과 무관`);
  const list = rows => rows.map(([name, value, note]) => {
    const row = element("div"), dd = element("dd", value);
    if (note) dd.append(element("small", note));
    row.append(element("dt", name), dd);
    return row;
  });
  $("results").replaceChildren(...list(resultRows(manifest)));
  $("legend-items").replaceChildren(...LEGEND.map(([key, label]) => {
    const item = element("span"), swatch = element("i");
    swatch.style.background = TAXI_COLORS[key];
    item.append(swatch, label);
    return item;
  }));
  const paragraphs = lines => lines.map(line => element("p", line)), quality = qualityView(concert.quality);
  text("verdict", quality.verdict);
  $("quality").replaceChildren(...list(quality.rows));
  $("quality-notes").replaceChildren(...paragraphs(quality.lines));
  $("record-notes").replaceChildren(...paragraphs(recordNotes(manifest)));
  if (quality.abnormal) {
    $("verdict").className = $("about-open").className = "abnormal";
    text("about-open", "기록 안내: 이상 있음");
  }
  const safety = safetyView(manifest);
  $("safety").replaceChildren(...list(safety.rows));
  $("safety-notes").replaceChildren(...paragraphs([...safety.shares, ...safety.notes]));
  text("source", `실행 ${manifest.run_id}, 도로망 ${manifest.net_sha256.slice(0, 12)}, 투입 가능 택시 ${number(concert.fleet_taxis)}대 중 ` +
    `주행 기록 ${number(manifest.counts?.taxi)}대. ${(manifest.sources ?? []).join(", ")}`);
  $("about-open").onclick = () => $("about").showModal();
  $("about-open").disabled = false;
}

async function start() {
  let response;
  try {
    response = await fetch(DATA + "manifest.json", {cache: "no-store"});
  } catch (error) {
    failed("주행 기록에 연결하지 못했습니다.", "로컬 웹 서버로 이 페이지를 열었는지 확인해 주세요. " + error.message);
    return;
  }
  if (response.status === 404) {
    failed("공개된 5km 주행 기록이 없습니다.",
      "프로젝트 폴더에서 moata30/.venv/bin/python -B -m moata30.concert_replay <5km 실행 폴더>를 실행해 주세요.");
    return;
  }
  try {
    const manifest = checkConcert(await readJSON(response));
    const [lanes, roads, service] = await Promise.all(["lanes", "roads", "events"].map(key =>
      fetch(DATA + manifest.files[key]).then(readJSON).then(part => assertPart(manifest, part))));
    const events = checkCalls(service.events, manifest.concert.gates);
    const parked = createParked(service.parked);
    facts(manifest);
    createReplay(manifest, createLanes(lanes), roads, events, parked);
    $("loading").hidden = true;
  } catch (error) {
    failed("주행 기록을 열지 못했습니다.", error.message);
  }
}

start();
