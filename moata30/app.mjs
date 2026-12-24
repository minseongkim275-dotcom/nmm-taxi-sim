import {drawNetwork, fit, indexRoads, readJSON, zoomAt} from "./view.mjs";
import {
  ChunkStore, INCIDENTS, TAXI_STATES, ZONE_COLORS, assertPart, checkManifest, createLanes, createService,
  decodeChunk, drawCurbs, drawLanes, drawVehicles, frameAt, indexLanes, pick, safetyView, taxiState,
  wallClock, zoneCounts
} from "./live.mjs";

const $ = id => document.getElementById(id);
const text = (id, value) => { $(id).textContent = value; };
const number = value => Number.isFinite(value) ? value.toLocaleString("ko-KR") : "–";
const DATA = "data/live/", MAX_SCALE = 14, OVERSCAN = 180;
const EVENTS = {
  assigned: "호출 배정", approaching: "승차장으로 출발", assignment_cancelled: "배정 취소",
  at_curb: "승차장 도착", boarded: "승객 탑승", departed: "승차장 출발", dropped: "하차 완료",
  returning: "공차 복귀 시작", idle: "대기", lost: "주행 기록 이탈", ...INCIDENTS
};
const REJECTED = {
  walk_limit: "도보 시간 초과", no_taxi: "가능한 택시 없음", unreachable: "연결 경로 없음",
  turning: "회전 중이라 경로 변경 불가"
};

const duration = value => {
  if (!Number.isFinite(value)) return "–";
  const s = Math.round(value), m = Math.floor(s / 60);
  return m ? `${m}분${s % 60 ? ` ${s % 60}초` : ""}` : `${s}초`;
};
const element = (tag, content = "", className = "") => {
  const node = document.createElement(tag);
  node.textContent = content;
  if (className) node.className = className;
  return node;
};

// ---- Tabs. The earlier plan comparison is loaded only when it is opened. ----
let plan, live;
function show(name) {
  for (const key of ["live", "plan"]) {
    $(key).hidden = key !== name;
    $("tab-" + key).setAttribute("aria-pressed", String(key === name));
  }
  text("lead", name === "live"
    ? "SUMO가 계산한 택시와 일반차의 주행 기록을 재생합니다. 호출은 합성이며 실제 운행 기록이 아닙니다."
    : "합성 호출로 만든 고정 운행 계획입니다. 최근접 배정과 분산 배정을 비교합니다.");
  live?.visible(name === "live");
  if (name === "plan" && !plan) {
    plan = import("./plan.mjs").catch(error => {
      plan = null;
      $("loading").classList.add("failed");
      $("loading").textContent = "배차 계획을 열지 못했습니다. " + error.message;
    });
  }
}
function openTab(name) {
  history.replaceState(null, "", name === "plan" ? "#plan" : "#live");
  show(name);
}
$("tab-live").onclick = () => openTab("live");
$("tab-plan").onclick = () => openTab("plan");
window.addEventListener("hashchange", () => show(location.hash === "#plan" ? "plan" : "live"));

function unavailable(message, detail) {
  const box = $("live-loading"), actions = element("div", "", "actions");
  const compare = element("button", "배차 계획 보기", "gold"), retry = element("button", "다시 불러오기");
  compare.onclick = () => openTab("plan");
  retry.onclick = () => location.reload();
  actions.append(compare, retry);
  box.className = "loading failed";
  box.hidden = false;
  box.replaceChildren(element("strong", message), element("span", detail), actions);
}

// ---- Replay ----------------------------------------------------------------
function createReplay(manifest, net, roads, events) {
  const {window: range, curbs} = manifest, origin = manifest.origin_clock;
  const map = $("live-map"), canvas = $("live-cars"), g = canvas.getContext("2d");
  const base = $("live-base").getContext("2d");
  const network = {center: roads.center, boundary: roads.boundary, visible: indexRoads(roads.roads)};
  const visible = indexLanes(net), service = createService(events);
  const names = new Set(manifest.taxis.map(row => row[0]));
  const store = new ChunkStore(manifest.chunks,
    (c, signal) => fetch(DATA + c.file, {signal}).then(readJSON).then(raw => decodeChunk(assertPart(manifest, raw))),
    {changed: () => wake()});
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  let t = range.start, playing = !calm, speed = 2, camera, painted, view = "home";
  let selected = "", follow = false, active = true, request = 0, last = 0, panelAt = -Infinity;
  let frame = {cars: [], counts: {taxi: 0, background: 0, stopped: 0}, focus: null}, stale = true, drag;
  const pointers = new Map();
  const clock = value => wallClock(value, origin);

  function wake() {
    // A replay prepared behind the plan tab has no size, and so no camera, yet.
    if (!request && active && camera) request = requestAnimationFrame(tick);
  }

  function background() {
    const moved = painted && Math.max(Math.abs(camera.x - painted.x), Math.abs(camera.y - painted.y)) * camera.k;
    if (!painted || painted.k !== camera.k || moved > OVERSCAN) {
      painted = {...camera, w: camera.w + 2 * OVERSCAN, h: camera.h + 2 * OVERSCAN};
      drawNetwork(base, painted, network);
      drawLanes(base, painted, net, visible);
      const metres = [2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
        .filter(m => m * camera.k < Math.min(110, camera.w * .32)).at(-1) ?? 2;
      $("live-scale").style.width = metres * camera.k + "px";
      text("live-scale", metres >= 1000 ? metres / 1000 + " km" : metres + " m");
    }
    const x = (painted.x - camera.x) * camera.k, y = (camera.y - painted.y) * camera.k;
    base.canvas.style.transform = `translate(${x}px,${y}px)`;
  }

  function tick(now) {
    request = 0;
    const elapsed = Math.min(.2, Math.max(0, (now - last) / 1000 || 0));
    last = now;
    let data = store.at(t);
    if (data && playing) {
      t = Math.min(range.end, t + elapsed * speed);
      if (t >= range.end) setPlaying(false);
      data = store.at(t);
    }
    const state = service(t);
    if (data) {
      frame = frameAt(net, data, t, camera, state, manifest.vehicles, selected);
      if (follow && frame.focus) {
        camera = {...camera, x: frame.focus.x, y: frame.focus.y};
        frame = frameAt(net, data, t, camera, state, manifest.vehicles, selected);
      }
      stale = false;
    } else if (stale) {
      // Never show the previous time's vehicles beside a newly chosen clock.
      frame = {cars: [], counts: null, focus: null};
    }
    background();
    const zones = zoneCounts(state, Object.keys(curbs));
    g.clearRect(0, 0, camera.w, camera.h);
    drawVehicles(g, camera, frame, $("live-background").checked);
    drawCurbs(g, camera, net, curbs, zones.zones);
    const error = store.error(t), gap = range.gaps?.some(([a, b]) => t > a && t < b);
    $("live-wait").hidden = !!data && !gap;
    if (!data || gap) {
      text("live-wait-text", error ? "이 구간을 불러오지 못했습니다." : gap ? "이 시각에는 주행 기록이 없습니다." : "주행 기록을 불러오는 중입니다.");
      $("live-retry").hidden = !error;
    }
    text("live-clock", clock(t));
    if (!$("live-seek").matches(":active")) $("live-seek").value = String(t);
    if (now - panelAt > 250 || !playing) { panelAt = now; panels(state, zones); }
    if (playing && !error) wake();
  }

  function panels(state, {zones, unassigned}) {
    text("live-elapsed", `${duration(t - range.start)} / ${duration(range.end - range.start)}`);
    $("live-seek").setAttribute("aria-valuetext", clock(t));
    text("count-taxi", number(frame.counts?.taxi));
    text("count-car", number(frame.counts?.background));
    text("count-stopped", number(frame.counts?.stopped));
    for (const [zone, row] of Object.entries(zones)) {
      for (const key of ["curb", "waiting", "approach"]) text(`zone-${zone}-${key}`, number(row[key]));
    }
    text("live-calls", `이 시각까지 호출 ${number(state.requested)}건 · 탑승 ${number(state.boarded)}명 · ` +
      `하차 ${number(state.dropped)}명 · 배정 대기 ${number(unassigned)}건`);
    details(state);
  }

  let shown = "";
  function details(state) {
    $("live-empty").hidden = !!selected;
    $("live-detail").hidden = !selected;
    if (!selected) return;
    const isTaxi = names.has(selected), info = taxiState(state, selected), car = frame.focus;
    const status = TAXI_STATES[info.state];
    text("live-state", isTaxi ? status.label : "일반차");
    $("live-state").style.color = isTaxi ? status.color : "#c6d7e3";
    text("live-speed", car ? car.parked ? "도로변 정차" : `${Math.round(car.speed * 3.6)} km/h` : "도로 위에 없음");
    $("live-trip").hidden = !isTaxi;
    if (!isTaxi) { shown = ""; $("live-history").replaceChildren(); $("live-reason").hidden = true; return; }
    text("live-trip-no", info.trip == null ? "–" : `${info.trip}회차`);
    text("live-request", info.request ?? "없음");
    text("live-zone", info.zone ? `${info.zone} · ${curbs[info.zone]?.name ?? ""}` : "없음");
    const key = [selected, info.since, info.event].join("|");
    if (key === shown) return;
    shown = key;
    reasons(info);
    const list = $("live-history");
    list.replaceChildren();
    for (const [at, event, taxi, , trip, zone] of events) {
      if (taxi !== selected || !EVENTS[event]) continue;
      const item = element("li", "", at <= t ? "past" : "");
      const inside = at >= range.start && at <= range.end;
      const row = element(inside ? "button" : "span");
      row.append(element("time", clock(at)), element("span", EVENTS[event] + (zone ? ` · ${zone}` : "")),
        element("small", trip == null ? "" : `${trip}회차`));
      if (inside) { row.title = "이 시각으로 이동"; row.onclick = () => seek(at); }
      item.append(row);
      list.append(item);
    }
    const current = [...list.querySelectorAll(".past")].at(-1);
    current?.classList.add("now");
    if (current) list.scrollTop = Math.max(0, current.offsetTop - list.offsetTop - 60);
  }

  function reasons({candidates, zone}) {
    $("live-reason").hidden = !candidates?.length;
    if (!candidates?.length) return;
    const body = $("live-options");
    body.replaceChildren();
    for (const row of candidates) {
      const tr = body.insertRow();
      if (row.zone === zone) tr.className = "current";
      const lost = Object.entries(row.rejected ?? {}).map(([k, n]) => `${REJECTED[k] ?? k} ${n}`).join(", ");
      const cells = [row.zone, duration(row.walk_s), duration(row.eta_s),
        Number.isFinite(row.board_s) ? clock(row.board_s) : "불가"];
      for (const cell of cells) tr.insertCell().textContent = cell;
      if (lost) tr.title = "제외한 후보: " + lost;
    }
  }

  function setPlaying(value) {
    if (value && t >= range.end) { t = range.start; stale = true; }
    playing = value;
    const label = value ? "일시정지" : t >= range.end ? "다시 재생" : "재생";
    text("live-play-text", label);
    $("live-play").classList.toggle("paused", !value);
    last = performance.now();
    wake();
  }

  function seek(value) {
    t = Math.max(range.start, Math.min(range.end, value));
    stale = true;
    if (!playing) setPlaying(false);
    wake();
  }

  function setFollow(value) {
    follow = value;
    $("live-follow").setAttribute("aria-pressed", String(value));
    if (value) {
      mark("");
      if (camera.k < 2) camera = {...camera, k: 2.4};
    }
    wake();
  }

  function mark(key) {
    view = key;
    for (const button of document.querySelectorAll("[data-live-view]"))
      button.setAttribute("aria-pressed", String(button.dataset.liveView === key));
  }

  function focus(key) {
    setFollow(false);
    const w = map.clientWidth, h = map.clientHeight, all = Object.values(curbs).map(c => [c.x, c.y]);
    if (key === "all") camera = fit(w, h, network.boundary, 28);
    else if (key === "home") camera = fit(w, h, all, 30, 1300, MAX_SCALE);
    else if (key === "curbs") camera = fit(w, h, all, 72, 420, MAX_SCALE);
    else camera = fit(w, h, [[curbs[key].x, curbs[key].y]], 30, 130, MAX_SCALE);
    mark(key);
    wake();
  }

  function select(id, jump = false) {
    selected = id;
    shown = "";
    $("live-taxi").value = names.has(id) ? id : "";
    text("live-selected", id || "택시를 선택해 주세요");
    if (!id) setFollow(false);
    if (jump) {
      const [, first, end] = manifest.taxis.find(row => row[0] === id);
      if (t < first || t > end) seek(first);
    }
    wake();
  }

  function followAny() {
    if (follow) { setFollow(false); return; }
    if (!selected) {
      const order = {riding: 0, approach: 1, returning: 2, curb: 3, unknown: 4};
      const taxi = frame.cars.filter(car => car.taxi).sort((a, b) =>
        (a.speed < 1) - (b.speed < 1) || order[a.state] - order[b.state])[0];
      const spare = manifest.taxis.find(([, a, b]) => t >= a && t <= b) ?? manifest.taxis[0];
      const id = taxi?.id ?? spare?.[0];
      if (!id) return;
      select(id, true);
    }
    setFollow(true);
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
    if (view || !camera) focus(view || "home"); else { camera = {...camera, w, h}; wake(); }
  }

  function zoom(factor, x = camera.w / 2, y = camera.h / 2) {
    if (follow) { x = camera.w / 2; y = camera.h / 2; }
    camera = zoomAt(camera, x, y, factor, MAX_SCALE);
    mark("");
    wake();
  }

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
      // The remaining finger starts a new drag from the pinched camera.
      const [rest] = pointers.values();
      drag = rest ? {camera, x: rest.x, y: rest.y, moved: true, pinch: null} : null;
    };
    canvas.onpointerup = e => {
      if (drag && !drag.moved) {
        const cars = $("live-background").checked ? frame.cars : frame.cars.filter(car => car.taxi);
        select(pick(cars, camera, e.offsetX, e.offsetY)?.id ?? "");
      }
      release(e);
    };
    canvas.onlostpointercapture = e => { if (pointers.has(e.pointerId)) release(e); };
    canvas.onkeydown = e => {
      const d = 65 / camera.k;
      const steps = {ArrowRight: [d, 0], ArrowLeft: [-d, 0], ArrowUp: [0, d], ArrowDown: [0, -d]};
      if (e.key === " ") setPlaying(!playing);
      else if (e.key === "Home") focus("home");
      else if (["+", "="].includes(e.key)) zoom(1.55);
      else if (e.key === "-") zoom(1 / 1.55);
      else if (Object.hasOwn(steps, e.key)) {
        setFollow(false); mark("");
        camera = {...camera, x: camera.x + steps[e.key][0], y: camera.y + steps[e.key][1]};
        wake();
      } else return;
      e.preventDefault();
    };
  }

  function controls() {
    const seekbar = $("live-seek");
    Object.assign(seekbar, {min: range.start, max: range.end, step: "any", value: t});
    seekbar.oninput = () => seek(Number(seekbar.value));
    seekbar.onkeydown = e => {
      const jump = {ArrowRight: 5, ArrowUp: 5, ArrowLeft: -5, ArrowDown: -5, PageUp: 30, PageDown: -30}[e.key];
      if (!jump) return;
      e.preventDefault();
      seek(t + jump);
    };
    $("live-play").onclick = () => setPlaying(!playing);
    for (const button of document.querySelectorAll("[data-speed]")) button.onclick = () => {
      speed = Number(button.dataset.speed);
      for (const other of document.querySelectorAll("[data-speed]"))
        other.setAttribute("aria-pressed", String(other === button));
    };
    for (const button of document.querySelectorAll("[data-live-view]"))
      button.onclick = () => focus(button.dataset.liveView);
    $("live-follow").onclick = followAny;
    $("live-track").onclick = () => { if (!follow) followAny(); };
    $("live-plus").onclick = () => zoom(1.55);
    $("live-minus").onclick = () => zoom(1 / 1.55);
    $("live-background").onchange = wake;
    $("live-retry").onclick = () => { store.retry(); wake(); };
    const trips = new Map();
    for (const [, event, taxi] of events) if (event === "boarded") trips.set(taxi, (trips.get(taxi) ?? 0) + 1);
    $("live-taxi").replaceChildren(new Option("택시 선택", ""), ...manifest.taxis.map(([id]) =>
      new Option(trips.get(id) > 1 ? `${id} · ${trips.get(id)}회 탑승` : id, id)));
    $("live-taxi").onchange = e => {
      select(e.target.value, !!e.target.value);
      if (selected) setFollow(true);
    };
    for (const node of $("live").querySelectorAll("[disabled]")) node.disabled = false;
  }

  gestures();
  controls();
  resize();
  new ResizeObserver(resize).observe(map);
  setPlaying(playing);
  document.addEventListener("visibilitychange", () => { last = performance.now(); wake(); });
  return {
    visible(value) {
      active = value;
      if (!value && request) { cancelAnimationFrame(request); request = 0; }
      last = performance.now();
      wake();
    }
  };
}

function zonesTable(curbs) {
  const body = $("live-zones");
  body.replaceChildren();
  for (const [zone, curb] of Object.entries(curbs)) {
    const row = body.insertRow(), head = row.insertCell(), badge = element("b", zone);
    badge.style.color = ZONE_COLORS[zone] ?? "";
    head.append(badge, element("span", curb.name ?? ""));
    const stop = row.insertCell(), used = element("strong", "–");
    used.id = `zone-${zone}-curb`;
    stop.append(used, ` / ${curb.slots ?? "–"}`);
    for (const key of ["waiting", "approach"]) row.insertCell().id = `zone-${zone}-${key}`;
  }
}

function results(manifest) {
  const {summary: s, metrics: m = {}, counts, window: range, simulation, traffic = {}} = manifest;
  const clock = value => wallClock(value, manifest.origin_clock).slice(0, 5);
  const distance = Number.isFinite(m.empty_distance_m) ? (m.empty_distance_m / 1000).toFixed(1) + " km" : "기록 없음";
  const safety = safetyView(manifest);
  const rows = [
    ["전체 호출", number(s.requests) + "건"],
    ["탑승 / 하차 완료", `${number(s.boarded)}명 / ${number(s.dropped)}명`],
    ["종료 시 미탑승", number(s.not_boarded) + "명"],
    ["탑승 후 미하차", number(s.not_dropped) + "명"],
    ["호출부터 탑승까지 중앙값", duration(s.wait_median_s)],
    ["호출부터 탑승까지 p95", duration(s.wait_p95_s)],
    ["두 번 이상 승객을 태운 택시", number(s.reused_taxis) + "대"],
    ["공차 주행거리", distance],
    ...safety.rows
  ];
  $("live-results").replaceChildren(...rows.map(([name, value]) => {
    const row = element("div");
    row.append(element("dt", name), element("dd", value));
    return row;
  }));
  text("live-sample", `대기 시간은 탑승을 마친 ${number(s.wait_samples)}건으로 계산했습니다. 전체 호출은 ${number(s.requests)}건입니다.`);
  $("live-affected").hidden = !safety.times.length;
  $("live-shares").replaceChildren(...safety.shares.map(line => element("p", line)));
  $("live-times").replaceChildren(...safety.times.map(row => {
    const tr = element("tr");
    tr.append(...[row.name, number(row.completed) + "건", duration(row.median), duration(row.p95),
      number(row.unfinished) + "건"].map(cell => element("td", cell)));
    return tr;
  }));
  $("live-safety-notes").replaceChildren(...safety.notes.map(line => element("p", line)));
  text("live-range", `${clock(range.start)}~${clock(range.end)}`);
  text("live-scope", `전체 계산은 ${clock(simulation.start)}~${Number.isFinite(simulation.end) ? clock(simulation.end) : "종료 시각 미기록"}이며, ` +
    `이 화면은 그중 ${clock(range.start)}~${clock(range.end)}의 주행을 ${number(range.step)}초 간격으로 기록한 구간입니다. ` +
    `이 구간에 택시 ${number(counts.taxi)}대와 일반차 ${number(counts.background)}대가 있습니다.` +
    (simulation.end < simulation.planned_end ? ` 계획한 ${clock(simulation.planned_end)} 전에 끝난 단축 계산입니다.` : ""));
  const cuts = Object.values(counts.breaks ?? {}).reduce((a, b) => a + b, 0);
  text("live-breaks", (cuts ? `연결된 차로를 확인할 수 없거나 기록이 빠진 이동 ${number(cuts)}건은 이어 그리지 않았습니다. ` : "") +
    "아직 도로에 나오지 않은 대기 택시는 지도에 표시하지 않습니다.승객의 보행은 시간으로만 계산합니다.");
  text("live-traffic", traffic.available
    ? `교통량 비교 ${number(traffic.compared_directions)}개 방향: 관측 환산 ${number(Math.round(traffic.observed))}대, ` +
      `표본 배율 적용 목표 ${number(Math.round(traffic.target))}대, 모의 통과 ${number(traffic.simulated)}대입니다. 관측이 없는 구간의 일반차는 합성 통행입니다.`
    : "관측 교통량과의 비교 결과가 이 기록에 없습니다. 일반차는 합성 통행으로 보아야 합니다.");
  text("live-source", `실행 ${manifest.run_id} · 시드 ${manifest.seed ?? "–"} · 도로망 ${manifest.net_sha256.slice(0, 12)}`);
}

async function startLive() {
  let response;
  try {
    response = await fetch(DATA + "manifest.json", {cache: "no-store"});
  } catch (error) {
    unavailable("주행 기록에 연결하지 못했습니다.", "로컬 서버가 실행 중인지 확인해 주세요. " + error.message);
    return;
  }
  if (response.status === 404) {
    unavailable("아직 만든 주행 기록이 없습니다.",
      "프로젝트 폴더에서 make moata30-live를 실행하면 이 화면에서 재생할 수 있습니다. 지금은 배차 계획만 볼 수 있습니다.");
    return;
  }
  try {
    const manifest = checkManifest(await readJSON(response));
    const [lanes, roads, service] = await Promise.all(["lanes", "roads", "events"].map(key =>
      fetch(DATA + manifest.files[key]).then(readJSON).then(part => assertPart(manifest, part))));
    zonesTable(manifest.curbs);
    results(manifest);
    live = createReplay(manifest, createLanes(lanes), roads, service.events);
    live.visible(!$("live").hidden);
    $("live-loading").hidden = true;
  } catch (error) {
    unavailable("주행 기록을 열지 못했습니다.", error.message + " 배차 계획은 따로 볼 수 있습니다.");
  }
}

for (const [key, {label, color}] of Object.entries(TAXI_STATES)) {
  if (key === "unknown") continue;
  const item = element("span", label, "state");
  item.style.setProperty("--state", color);
  $("live-legend").append(item);
}
show(location.hash === "#plan" ? "plan" : "live");
startLive();
