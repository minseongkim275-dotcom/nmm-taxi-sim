import {decisionAt} from "../street/scene.mjs";
import {gehSummary,hourlySeries,joinReplay,largestCountGap,moving,septemberSummary,viewAt,viewport,volumeSummary} from "./model.mjs";
import {drawMap,drawTraffic} from "./render.mjs";

const $=id=>document.getElementById(id);
const set=(id,text)=>{if($(id).textContent!==String(text)) $(id).textContent=text;};
const map=$("moving"), ctx=map.getContext("2d"), base=$("base").getContext("2d");
const layers=Object.fromEntries([...document.querySelectorAll("#layers input, #travel")].map(i=>[i.name,i.checked]));
let scene,atlas,standard,cam,needMap=true,changed=true,active="all",drag=null;
let playing=false,stamp=0,t=450,previous=null,pending=false,canRun=false;
const clock=s=>"22:"+[Math.floor(s/60),Math.floor(s%60)].map(x=>String(x).padStart(2,"0")).join(":");
const integer=n=>Number.isFinite(n)?Math.round(n).toLocaleString("ko-KR"):"–";
const side=s=>s==="N"?"북측":"남측";

async function read(response) {
  if(!response.ok) throw Error(response.status===409?"다른 SUMO 실행이 끝난 뒤 다시 적용해 주세요.":response.status>=500?"SUMO 계산에 실패했습니다.":"재생 자료를 불러오지 못했습니다.");
  const bytes=await response.arrayBuffer(), head=new Uint8Array(bytes,0,2);
  if(head[0]===31 && head[1]===139) {
    const stream=new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
    return new Response(stream).json();
  }
  return JSON.parse(new TextDecoder().decode(bytes));
}

function change(c,key="") {
  cam=c; active=key; needMap=changed=true;
  for(const b of $("presets").children) b.setAttribute("aria-pressed",String(b.dataset.view===key));
}
function size() {
  const w=map.clientWidth,h=map.clientHeight;
  const pixel=Math.min(2,devicePixelRatio||1);
  for(const g of [base,ctx]) {
    g.canvas.width=Math.round(w*pixel); g.canvas.height=Math.round(h*pixel);
    g.setTransform(pixel,0,0,pixel,0,0);
  }
  if(!scene) return;
  if(active) preset(active); else change({...cam,w,h});
}
function focus(x,y,width,height,key="") {
  change(viewport(map.clientWidth,map.clientHeight,x,y,width,height),key);
}
function stopPoint(s) {
  const [i,a,b]=scene.stops[s];
  return scene.geometry.pose(i,(a+b)/2);
}
function preset(key) {
  if(!scene) return;
  const n=stopPoint("N"),s=stopPoint("S"),j=scene.official.find(item=>item.id==="126");
  const [x,y]=scene.center;
  if(key==="main") focus((j.x+s.x)/2,(j.y+s.y)/2,440,195,key);
  if(key==="gates") focus(x,y-146,1480,1150,key);
  if(key==="all") focus(x,y,5480,5360,key);
  // 백제고분로7길 and 올림픽로8길 on the projected district map.
  if(key==="local") focus(x+570,y-615,920,580,key);
  if(key==="junction") focus(j.x,j.y,176,132,key);
  if(key==="N" || key==="S") {
    const p=key==="N"?n:s;
    focus(p.x,p.y+(key==="N"?1.6:-1.6),53,25,key);
  }
}
function zoom(x,y,factor) {
  if(cam) change(viewAt(cam,x,y,cam.k*factor));
}
$("presets").onclick=e=>{if(e.target.dataset.view) preset(e.target.dataset.view)};
$("plus").onclick=()=>zoom(map.clientWidth/2,map.clientHeight/2,1.55);
$("minus").onclick=()=>zoom(map.clientWidth/2,map.clientHeight/2,1/1.55);
map.onwheel=e=>{e.preventDefault();zoom(e.offsetX,e.offsetY,Math.exp(-Math.sign(e.deltaY)*.2))};
map.onpointerdown=e=>{
  if(!cam) return;
  drag={x:e.clientX,y:e.clientY,id:e.pointerId}; map.setPointerCapture(e.pointerId);
};
map.onpointermove=e=>{
  if(drag?.id!==e.pointerId) return;
  change({...cam,x:cam.x-(e.clientX-drag.x)/cam.k,y:cam.y+(e.clientY-drag.y)/cam.k});
  drag.x=e.clientX; drag.y=e.clientY;
};
map.onlostpointercapture=()=>{drag=null;};
$("layers").onchange=$("travel").onchange=e=>{
  layers[e.target.name]=e.target.checked;
  $("routeLegend").hidden=!layers.travel;
  needMap=changed=true;
};
new ResizeObserver(size).observe($("map"));

function row(body,values) {
  const tr=body.insertRow();
  for(const value of values) {
    const td=tr.insertCell();
    if(value instanceof Node) td.append(value); else td.textContent=value;
  }
  return tr;
}
function inspectIntersection(id,move) {
  const item=scene.official.find(j=>j.id===id);
  if(move) {
    focus(item.x,item.y,230,180);
    $("map").scrollIntoView({block:"center"});
  }
  const refs=scene.summary.signals.matches.find(m=>m.id===id);
  set("cycle",refs?"모의 신호 주기 "+refs.cycle_s+"초 · 서울시 저녁 관측 기반":"이 지점에는 관측 주기를 적용하지 않았습니다.");
  const table=document.createElement("table");
  row(table,["진입 방향","등록 차로","직진","좌회전","우회전","유턴"]);
  const names={N:"북",E:"동",W:"서",S:"남",NW:"북서",NE:"북동",SW:"남서",SE:"남동"};
  for(const [k,a] of Object.entries(item.approaches)) {
    const matched=scene.summary.approaches.matches.some(m=>m.id===id && m.side===k);
    row(table,[names[k]+(matched?" · 적용":""),a.lanes,a.through,a.left,a.right,a.uturn]);
  }
  const note=document.createElement("p");
  note.className="note";
  note.textContent="숫자는 서울시 등록 자료입니다. 한 차로가 여러 방향으로 연결될 수 있습니다. ‘적용’은 차로 수를 모형에 반영한 방향입니다."+
    (id==="126"?" 종합운동장 사거리는 확인된 차로 연결 26쌍을 사용합니다.":"")+
    (refs?.separate_approaches?" 대치사거리는 한 차로로 합류하는 회전 차량이 겹치지 않도록 삼성로 양방향에 녹색을 32초씩 따로 배정했습니다. 이 순서는 모형에서 가정했습니다.":"");
  $("approaches").replaceChildren(table,note);
}

const decimal=value=>Number.isFinite(value)?value.toFixed(1):"–";
const stationID=r=>r.station+"-"+r.direction;
const direction=r=>r.label.replace("->"," → ");
const station=r=>r.source==="proxy"?"올림픽로 · 추정":r.station+" "+r.name.split("(")[0];
const selectedStation=()=>scene.detectors.find(r=>stationID(r)===$("counterChoice").value);

function inspectStation() {
  const r=selectedStation();
  $("counterJump").disabled=!r;
  $("hourRows").replaceChildren();
  for(const {hour,values,percent} of hourlySeries(r)) {
    const mean=document.createElement("span");
    mean.textContent=integer(values?.mean);
    mean.style.setProperty("--share",percent+"%");
    const range=Number.isFinite(values?.p10) && Number.isFinite(values?.p90)
      ?integer(values.p10)+"~"+integer(values.p90):"–";
    const tr=row($("hourRows"),[hour+"시",mean,integer(values?.p50),range,values?values.days+"일":"관측 없음"]);
    tr.classList.toggle("simulationHour",hour===22);
  }
  set("holdout",Number.isFinite(r?.holdout)
    ?"보정에서 제외한 9월 주말 22시 평균은 "+integer(r.holdout)+"대/시입니다."
    :"이 방향은 9월 비교 집계에 포함되지 않았습니다.");
  for(const tr of $("counters").rows) tr.classList.toggle("selected",tr.dataset.station===$("counterChoice").value);
}
function showStation(r) {
  if(!r) return;
  focus(r.x,r.y,370,255);
  $("map").focus({preventScroll:true});
  $("map").scrollIntoView({block:"center"});
}
$("counterChoice").onchange=inspectStation;
$("counterJump").onclick=()=>showStation(selectedStation());

function trafficVolume() {
  const rows=scene.detectors, summary=volumeSummary(rows);
  const missing=rows.filter(r=>r.source==="missing").length;
  set("volumeSize","관측 "+summary.stations+"곳 · "+summary.directions+"개 방향"+
    (missing?" · 22시 관측 없음 "+missing+"개 방향":""));
  set("currentScope","평균 절대오차 · "+summary.valid+"개 방향");
  set("currentError",summary.valid?decimal(summary.current)+"대":"자료 없음");
  set("pairScope","이전과 비교 · 공통 "+summary.matched+"개 방향");
  set("pairedError",summary.matched?
    "이전 "+decimal(summary.before)+"대 → 현재 "+decimal(summary.after)+"대":"이전 기록 없음");
  const geh=gehSummary(rows);
  set("geh",geh.valid?"시간당으로 환산한 GEH가 5 미만인 방향은 "+geh.valid+"개 중 "+geh.good+"개("+Math.round(100*geh.good/geh.valid)+
    "%)이고 가장 큰 값은 "+decimal(geh.worst)+"입니다. 통상 85% 이상이면 교통량이 맞는 것으로 봅니다. 같은 관측으로 차량을 만들었으므로 독립 검증은 아닙니다.":"");
  const sep=septemberSummary(rows);
  set("september",sep.matched?
    "같은 시연을 보정에 쓰지 않은 9월 주말 22시 평균과 비교하면 "+sep.matched+
    "개 방향의 평균 절대오차는 이전 "+decimal(sep.before)+"대, 현재 "+decimal(sep.after)+"대입니다.":
    sep.valid?"9월 주말 22시 평균과의 차이는 "+sep.valid+"개 방향에서 평균 "+decimal(sep.current)+"대입니다.":"");

  const chooser=$("counterChoice"), previous=chooser.value;
  chooser.replaceChildren();
  $("counters").replaceChildren();
  for(const r of rows) {
    const measured=r.source==="TOPIS", id=stationID(r);
    const name=station(r), label=direction(r);
    if(r.source!=="proxy") chooser.add(new Option(name+" · "+label,id));
    const b=document.createElement("button"), detail=document.createElement("small");
    b.type="button";
    b.textContent=name;
    detail.textContent=label;
    b.append(detail);
    b.setAttribute("aria-label",name+" "+label+" 지도 보기");
    b.onclick=()=>{
      if(r.source!=="proxy") { chooser.value=id; inspectStation(); }
      showStation(r);
    };
    const gap=measured && Number.isFinite(r.count) && Number.isFinite(r.expected)?r.count-r.expected:null;
    const tr=row($("counters"),[
      b,measured?integer(r.profile?.[22]?.mean??r.target):r.source==="missing"?"관측 없음":"–",
      measured?decimal(r.expected):"–",integer(r.baseline),integer(r.count),
      (gap>=.05?"+":"")+decimal(gap),decimal(r.speed_kmh)
    ]);
    tr.dataset.station=id;
  }
  if([...chooser.options].some(o=>o.value===previous)) chooser.value=previous;
  inspectStation();
  const widest=largestCountGap(rows);
  $("countGap").hidden=!widest;
  if(widest) {
    set("countGap","차이가 가장 큰 지점은 "+station(widest)+" ("+direction(widest)+")입니다. 5분 환산 "+
      decimal(widest.expected)+"대, 모의 통과 "+integer(widest.count)+"대입니다.");
  }
}

function info() {
  const {coverage,generated}=scene.traffic??{};
  $("travelSummary").hidden=!coverage;
  if(coverage) {
    const {all,arterial,local}=coverage;
    const share=group=>group.union.pct.toFixed(1)+"%";
    set("travelShare",share(all));
    $("travelMeter").value=all.union.pct;
    set("travelLength",all.union.km.toFixed(1)+" / "+all.total.km.toFixed(1)+" km");
    set("travelClasses","간선 "+share(arterial)+" · 생활도로 "+share(local));
  }
  const changes=Object.values(scene.traffic?.types??{}).reduce((n,r)=>n+r.replaced,0);
  set("trafficSources",generated?
    "준비 시간 포함 12분 30초 동안 관측값과 추정치로 계획한 일반차 "+integer(generated.base)+
    "대 중 "+integer(changes)+"대는 같은 검지기를 지나는 지역 통행으로 경로를 바꿨습니다. 이 지점들을 거치지 않는 "+
    integer(generated.extra)+"대를 추가했습니다. 상가와 주거지 등 OSM 시설 분포에 따라 출발지와 목적지를 추정했습니다.":"");
  trafficVolume();
  const {approaches,signals,ignored_restrictions:ignored,osm}=scene.summary;
  set("coverage","종합운동장 중심 약 5.2 × 5.1km의 OSM 도로망을 사용합니다. 서울시 자료에서 진입 방향 "+approaches.matched+"곳의 차로 수와 교차로 "+signals.matched+"곳의 신호 주기를 반영했습니다. OSM 회전 제한 "+osm.restrictions+"건 중 "+ignored.length+"건은 변환 과정에서 제외됐습니다.");
  set("foot",scene.gates.map(g=>g.name).join("·")+"에서 출발해 북측 학생체육관 입구 또는 남측 종합운동장역 1번 출구로 이동합니다.");
  $("crossroads").replaceChildren();
  for(const j of [...scene.official].sort((a,b)=>String(a.name).localeCompare(b.name,"ko"))) {
    $("crossroads").add(new Option(j.name+" · "+j.id,j.id));
  }
  $("crossroads").value="126";
  inspectIntersection("126",false);
}
$("crossroads").onchange=e=>inspectIntersection(e.target.value,true);

function dashboard(frame) {
  for(const [key,val] of Object.entries({cars:frame.cars.length,stopped:frame.stopped,taxis:frame.taxis,walkers:frame.people.length})) set(key,integer(val));
  set("clock",clock(t)); $("seek").value=t;
  const d=decisionAt(scene.decisions,t);
  if(d===previous) return;
  previous=d; $("decision").replaceChildren();
  set("gate",d?clock(d.time)+" · "+d.gate+" 출발":"이 시각까지 접수된 호출이 없습니다.");
  set("side",d?side(d.side):"–");
  if(!d) return;
  for(const [name,key,unit] of [["보행 예상","walk_s","초"],["승객 대기","waiters","명"],["승차장 앞 빈 택시","queued","대"],["도로 지연","approach_s","초"],["이동 중 일행","pending","팀"]]) {
    row($("decision"),[name,...["N","S"].map(s=>integer(d[s][key])+unit)]);
  }
}

function play(flag) {
  if(flag && t>=scene.end) t=scene.start;
  playing=flag; set("toggle",flag?"일시정지":"재생"); changed=true;
}
$("toggle").onclick=()=>play(!playing);
$("seek").oninput=e=>{t=Number(e.target.value);changed=true};
function tick(now) {
  const dt=Math.max(0,Math.min(.1,(now-stamp)/1000));
  stamp=now;
  if(playing) {
    t=Math.min(scene.end,t+dt*Number($("rate").value));
    if(t>=scene.end) play(false);
    changed=true;
  }
  if(needMap) {
    drawMap(base,cam,scene,layers);
    const dist=[1,2,5,10,20,50,100,200,500,1000,2000].filter(n=>n*cam.k<=102).at(-1)??1;
    set("scale",dist>=1000?dist/1000+" km":dist+" m");
    $("scale").style.width=dist*cam.k+"px";
    needMap=false;
  }
  if(changed) {
    const frame=moving(scene,t);
    drawTraffic(ctx,cam,scene,frame,layers); dashboard(frame);
    changed=false;
  }
  requestAnimationFrame(tick);
}
function apply(clip) {
  const next=joinReplay(atlas,clip);
  scene=next; previous=undefined;
  t=Math.min(clip.end,Math.max(clip.start,558));
  $("seek").min=clip.start; $("seek").max=clip.end;
  $("seek").disabled=$("toggle").disabled=false;
  set("applied","시간당 "+integer(scene.people)+"명");
  $("people").value=scene.people;
  size(); info(); play(true);
}
function form() {
  $("people").disabled=pending||!canRun;
  $("submit").disabled=pending||!canRun||Number($("people").value)===scene?.people;
  $("reset").disabled=pending||!canRun||($("people").value==="500" && scene?.people===500);
}
$("people").oninput=form;
$("reset").onclick=()=>{$("people").value=500;form();$("demand").requestSubmit()};
$("demand").onsubmit=async e=>{
  e.preventDefault();
  const people=Number($("people").value);
  if(!canRun || pending || people===scene.people) return;
  pending=true; form(); set("status","잠실 도로망에서 SUMO가 새 호출 수로 계산하고 있습니다. 기존 기록은 계속 재생됩니다.");
  try {
    const clip=people===500?standard:await read(await fetch("./replay",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({policy:"live",people})}));
    apply(clip); set("status","");
  } catch(e) {set("status",(e instanceof TypeError?"서버에 연결할 수 없습니다.":e.message)+" 기존 기록을 유지합니다.")}
  finally {pending=false;form()}
};

try {
  [atlas,standard]=await Promise.all(["atlas","replay"].map(name=>fetch("data/"+name+".json.gz?v=road-2").then(read)));
  apply(standard); $("loading").hidden=true;
  tick(performance.now());
  const config=await fetch("options.json").then(r=>r.ok?r.json():null).catch(()=>null);
  canRun=!!config?.max;
  if(canRun) $("people").max=config.max;
  else set("status","저장된 500명 기록입니다. 인원 변경은 SUMO가 설치된 로컬 서버에서 지원합니다.");
  form();
} catch(error) {
  $("loading").hidden=false;set("loading",error.message);
}
