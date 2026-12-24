import {
  assertNetwork, assignment, clock, closestTrip, curbFields, distanceMeters,
  drawNetwork, drawPlan, fit, indexRoads, rankLimit,
  readJSON, statistics, zoomAt
} from "./view.mjs";

const $ = id => document.getElementById(id);
const text = (id, value) => { $(id).textContent = value; };
const number = value => value.toLocaleString("ko-KR");
const labels = {nearest: "최근접", spread: "분산"};
const map = $("route"), base = $("base").getContext("2d"), overlay = map.getContext("2d");
const root = $("plan");
const headers = root.querySelectorAll("[data-policy]");
const presets = root.querySelectorAll("[data-view]");
const zones = ["A", "B", "C"];
const duration = value => {
  const secs = Math.round(value), mins = Math.floor(secs / 60);
  return mins ? mins + "분" + (secs % 60 ? " " + secs % 60 + "초" : "") : secs + "초";
};
const xy = ({x, y}) => [x, y];
let network, plan, rows, selected, camera;
let policy = "nearest", mode = "all", drawBase = true, frame = 0, drag;

function schedule(background = false) {
  drawBase ||= background;
  if (frame) return;
  frame = requestAnimationFrame(() => {
    frame = 0;
    if (drawBase) {
      drawNetwork(base, camera, network);
      const distance = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]
        .filter(m => m * camera.k < Math.min(110, camera.w * .32)).at(-1) ?? 1;
      $("scale").style.width = distance * camera.k + "px";
      text("scale", distance >= 1000 ? distance / 1000 + " km" : distance + " m");
      text("detail", ["", "간선도로", "간선 · 보조간선", "생활도로까지 표시"][rankLimit(camera)]);
      drawBase = false;
    }
    drawPlan(overlay, camera, rows, selected, plan.curbs, $("destinations").checked);
  });
}

function move(view, key = "") {
  camera = view;
  mode = key;
  for (const button of presets) button.setAttribute("aria-pressed", String(button.dataset.view === key));
  schedule(true);
}

function focus(key, scroll = false) {
  const w = map.clientWidth, h = map.clientHeight;
  let points, padding = 40, span = 1;
  if (key === "all") {
    points = network.boundary;
    padding = 28;
  } else if (key === "curbs") {
    points = Object.values(plan.curbs).map(xy);
    padding = 72;
    span = 520;
  } else if (key === "route") {
    points = [...selected.path, selected.origin, selected.destination, xy(plan.curbs[selected.zone])];
    padding = 65;
  } else {
    points = [xy(plan.curbs[key])];
    span = 240;
  }
  move(fit(w, h, points, padding, span), key);
  if (scroll && $("map").getBoundingClientRect().top < 0) $("map").scrollIntoView({block: "center"});
}

function resize() {
  const w = map.clientWidth, h = map.clientHeight, dpr = Math.min(2, window.devicePixelRatio || 1);
  if (!w || !h) return; // The other tab is open.
  for (const g of [base, overlay]) {
    g.canvas.width = Math.round(w * dpr);
    g.canvas.height = Math.round(h * dpr);
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  if (mode) focus(mode); else move({...camera, w, h});
}

function compare() {
  const table = $("compare");
  table.replaceChildren();
  for (const key of Object.keys(labels)) {
    const row = assignment(plan.policies[key], selected.id);
    const tr = table.insertRow();
    if (policy === key) tr.className = "current";
    const values = row && String(row.id) === String(selected.id)
      ? [row.zone, duration(row.walk_s), clock(row.pickup), duration(row.pickup - row.requested)]
      : ["미배정", "–", "–", "–"];
    for (const value of [labels[key], ...values]) tr.insertCell().textContent = value;
  }
}

function select(row, follow = false) {
  selected = row;
  $("trip").value = row.id;
  text("position", (rows.indexOf(row) + 1) + " / " + rows.length);
  text("assignment", row.gate + " 출구 → " + row.zone + " 승차장");
  text("planned", "예약까지 " + duration(row.pickup - row.requested));
  for (const key of ["requested", "depart", "pickup"]) text(key, clock(row[key]));
  text("walking", duration(row.walk_s));
  const meters = distanceMeters(row, network.center);
  text("radius", (meters / 1000).toFixed(1) + " km");
  compare();
  if (follow || mode === "route") focus("route", follow);
  else schedule();
}

function applyPolicy(key) {
  policy = key;
  rows = plan.policies[key];
  for (const button of headers) button.setAttribute("aria-pressed", String(button.dataset.policy === key));
  const {counts, meanSeconds} = statistics(rows);
  text("total", number(rows.length) + "대");
  $("curbs").replaceChildren();
  zones.forEach((zone, i) => {
    const bar = root.querySelectorAll(".strip i")[i];
    bar.style.flex = String(counts[zone]);
    bar.hidden = !counts[zone];
    const button = document.createElement("button");
    const badge = document.createElement("b"), count = document.createElement("span");
    badge.textContent = zone;
    count.textContent = number(counts[zone]) + "대";
    button.append(badge, plan.curbs[zone].name, count);
    button.title = "지도에서 보기 · " + plan.curbs[zone].edge;
    button.onclick = () => focus(zone, true);
    $("curbs").append(button);
  });
  const rule = key === "nearest" ? "승객이 가장 짧게 걷는 승차장을 선택합니다." :
    "보행과 차량 접근, 빈칸이 생길 시각을 고려해 가장 먼저 정차할 수 있는 곳을 고릅니다.";
  text("rule", rule + " 호출부터 정차 예약까지 걸리는 시간은 평균 " + duration(meanSeconds) + "입니다.");
  $("trip").replaceChildren(...rows.map(row => new Option(row.id + " · " + row.zone + " 승차장", row.id)));
  select(assignment(rows, selected?.id));
}

function controls() {
  for (const button of headers) button.onclick = () => applyPolicy(button.dataset.policy);
  for (const button of presets) button.onclick = () => focus(button.dataset.view);
  $("fitRoute").onclick = () => focus("route", true);
  $("destinations").onchange = () => schedule();
  $("trip").onchange = e => select(assignment(rows, e.target.value), true);
  const step = n => select(rows[(rows.indexOf(selected) + n + rows.length) % rows.length], true);
  $("prev").onclick = () => step(-1);
  $("next").onclick = () => step(1);
  const zoom = factor => move(zoomAt(camera, camera.w / 2, camera.h / 2, factor));
  $("plus").onclick = () => zoom(1.55);
  $("minus").onclick = () => zoom(1 / 1.55);
  map.addEventListener("wheel", e => {
    e.preventDefault();
    const delta = e.deltaY * (e.deltaMode === 0 ? 1 : 18);
    move(zoomAt(camera, e.offsetX, e.offsetY, Math.exp(Math.max(-.45, Math.min(.45, -delta * .003)))));
  }, {passive: false});
  map.onpointerdown = e => {
    if (!e.isPrimary || e.button !== 0) return;
    drag = {camera, x: e.clientX, y: e.clientY, id: e.pointerId, moved: false};
    map.setPointerCapture(e.pointerId);
  };
  map.onpointermove = e => {
    if (!drag || drag.id !== e.pointerId) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y, c = drag.camera;
    if (!drag.moved && Math.hypot(dx, dy) < 4) return;
    drag.moved = true;
    move({...c, x: c.x - dx / c.k, y: c.y + dy / c.k});
  };
  map.onpointerup = e => {
    if (!drag || drag.id !== e.pointerId) return;
    if (!drag.moved && $("destinations").checked) {
      const row = closestTrip(rows, camera, e.offsetX, e.offsetY);
      if (row) select(row, true);
    }
    drag = null;
  };
  map.onlostpointercapture = () => { drag = null; };
  map.onkeydown = e => {
    const d = 65 / camera.k;
    const steps = {ArrowRight: [d, 0], ArrowLeft: [-d, 0], ArrowUp: [0, d], ArrowDown: [0, -d]};
    if (e.key === "Home") focus("all");
    else if (["+", "="].includes(e.key)) zoom(1.55);
    else if (e.key === "-") zoom(1 / 1.55);
    else if (Object.hasOwn(steps, e.key)) {
      const [dx, dy] = steps[e.key];
      move({...camera, x: camera.x + dx, y: camera.y + dy});
    } else return;
    e.preventDefault();
  };
  for (const element of root.querySelectorAll("[disabled]")) element.disabled = false;
}

function validate(roads, data) {
  assertNetwork(roads, data);
  const point = p => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite);
  if (!roads.roads?.length || !point(roads.center) || !roads.boundary?.length || !roads.boundary.every(point))
    throw Error("도로망 경계와 좌표를 확인해 주세요.");
  for (const key of zones) {
    if (!data.curbs[key] || !point(xy(data.curbs[key]))) throw Error("승차장 좌표가 없습니다.");
  }
  for (const key of Object.keys(labels)) {
    const list = data.policies[key];
    if (!list?.length || !list.every(row => row.id != null && zones.includes(row.zone) &&
        [row.walk_s, row.depart, row.pickup, row.requested].every(Number.isFinite) &&
        point(row.origin) && point(row.destination) && row.path?.length >= 2 && row.path.every(point)))
      throw Error(labels[key] + " 배정 경로가 비어 있거나 형식이 올바르지 않습니다.");
  }
}

try {
  const [roads, data] = await Promise.all(["roads", "plan"].map(key => fetch("data/" + key + ".json.gz").then(readJSON)));
  validate(roads, data);
  plan = data;
  network = {center: roads.center, boundary: roads.boundary, visible: indexRoads(roads.roads)};
  const pattern = {concentrated: "A 출구 집중", uniform: "출구 균등"}[plan.pattern] ?? plan.pattern;
  const supply = {normal: "기본", short: "부족"}[plan.supply] ?? plan.supply;
  const level = {low: "낮음", normal: "기본", high: "높음"}[plan.level] ?? plan.level;
  text("settings", "시드 " + plan.seed + " · " + pattern + " · 택시 공급 " + supply +
    " · 일반차 시간당 " + number(plan.background) + "대 (" + level + ")");
  text("coverage", "올림픽주경기장 중심에서 직선거리 30km 이내를 대상으로 합니다. SUMO 도로 " +
    number(roads.edge_count ?? roads.roads.length) + "개 구간 중 화면 범위와 확대 단계에 맞는 도로를 표시합니다. " + roads.source);
  for (const zone of zones) {
    const row = $("curbDetails").insertRow();
    for (const value of [zone, ...curbFields(plan.curbs[zone])]) row.insertCell().textContent = value;
  }
  applyPolicy(policy);
  resize();
  new ResizeObserver(resize).observe($("map"));
  controls();
  $("loading").hidden = true;
} catch (error) {
  const loading = $("loading");
  loading.className = "loading failed";
  const retry = document.createElement("button");
  retry.textContent = "다시 불러오기";
  retry.onclick = () => location.reload();
  loading.replaceChildren("배차 계획을 열지 못했습니다. " + error.message, retry);
}
