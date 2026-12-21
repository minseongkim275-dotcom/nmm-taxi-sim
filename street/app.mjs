import {createGeometry} from "./geometry.mjs";
import {sceneAt,cameraFor,toWorld,toScreen,decisionAt} from "./scene.mjs";
import {drawBase,drawFrame} from "./draw.mjs";
import {renderReport,renderSensors,names,defaultPolicy,spacingSummary} from "./report.mjs";
import {BASE_PEOPLE,accepts,adjust,limits,loadDemand} from "./demand.mjs";

const $=id=>document.getElementById(id);
const map=$("map"), canvas=$("scene");
const base=$("base").getContext("2d",{alpha:false});
const front=canvas.getContext("2d");
const presets=document.querySelectorAll("[data-preset]"), policies=document.querySelectorAll("[data-policy]");
const revision=new URL(import.meta.url).search;
const count=$("passengers"), slider=$("demandSlider");
let options={presets:[250,BASE_PEOPLE,750]};
const clock=t=>"22:"+[Math.floor(t/60),Math.floor(t%60)].map(n=>String(n).padStart(2,"0")).join(":");
const clamp=(v,lo,hi)=>Math.min(hi,Math.max(lo,v));
const methods={
  A:"선호 승차장에서 일행별로 택시 한 대를 이용합니다.",
  B:"선호 승차장에서 합승 조건이 맞는 일행과 택시를 함께 탑니다.",
  C:"예약 내역과 예상 도보 시간으로 승차장을 정합니다.",
  live:"첫 호출 때 양쪽 승차장의 대기 인원, 택시 줄, 접근 속도와 최근 배정을 반영해 승차장을 확정합니다."
};
let data,geo,context,c,frame,drag=null,follow=null,generation=0;
let preset=new URLSearchParams(location.search).get("view")==="people" || map.clientWidth<520 ? "people" : "main";
let playing=!matchMedia("(prefers-reduced-motion: reduce)").matches;
let t=558,previous=0,anim=0,dirty=true,loading=true;

async function read(file) {
  const r=await fetch(file);
  if (!r.ok) throw new Error(file+" ("+r.status+")");
  return r.json();
}
function set(id,txt) {
  const el=$(id);
  if(el.textContent!==String(txt)) el.textContent=txt;
}
function updateDemand(value) {
  if(value!==undefined) count.value=value;
  const n=count.valueAsNumber, valid=accepts(options,n);
  if(valid) slider.value=n;
  $("applyDemand").disabled=!valid || n===data?.people;
  $("resetDemand").disabled=n===BASE_PEOPLE && data?.people===BASE_PEOPLE;
  $("decrease").disabled=valid && n<=Number(count.min);
  $("increase").disabled=valid && n>=Number(count.max);
}
async function setupDemand() {
  try {
    options=await read("demand/options.json"+revision);
  } catch {
    // Plain static hosts can always use the three bundled recordings.
  }
  const {min,max,step,increment}=limits(options);
  for (const input of [count,slider]) Object.assign(input,{min,max,step});
  set("demandHint",options.max ? "1~"+max.toLocaleString("ko-KR")+"명 · 직접 입력 또는 ±"+increment+"명" :
    "저장된 250·500·750명 중 선택");
  updateDemand(BASE_PEOPLE);
  scenario(defaultPolicy,BASE_PEOPLE);
}
count.oninput=()=>updateDemand();
slider.oninput=()=>updateDemand(slider.value);
for (const [id,dir] of [["decrease",-1],["increase",1]]) {
  $(id).onclick=()=>updateDemand(adjust(options,count.valueAsNumber,dir));
}
$("demandForm").onsubmit=event=>{
  event.preventDefault();
  if(!loading && accepts(options,count.valueAsNumber))
    scenario(data?.policy??defaultPolicy,count.valueAsNumber);
};
$("resetDemand").onclick=()=>{
  updateDemand(BASE_PEOPLE);
  if(data?.people!==BASE_PEOPLE) scenario(data?.policy??defaultPolicy,BASE_PEOPLE);
};
function updateView() {
  for(const el of presets) el.setAttribute("aria-pressed",String(el.dataset.preset===preset));
  dirty=true;
}
function resize() {
  const w=map.clientWidth,h=map.clientHeight,ratio=Math.min(2,devicePixelRatio||1);
  if (!w || !h) return;
  for (const g of [base,front]) {
    g.canvas.width=Math.round(w*ratio); g.canvas.height=Math.round(h*ratio);
    g.setTransform(ratio,0,0,ratio,0,0);
  }
  c=preset?cameraFor(preset,w,h):{...c,w,h};
  updateView(); paint();
}
let lastDecision=null;
function booking() {
  const d=decisionAt(data.decisions,t);
  if(d===lastDecision) return;
  lastDecision=d;
  $("booking").hidden=!d;
  if(!d) return;
  set("requestTime",clock(d.time));
  set("chosen","호출 #"+(d.group+1)+"  →  "+(d.side==="N"?"북측":"남측"));
  $("signals").replaceChildren();
  for(const side of ["N","S"]) {
    const r=d[side], tr=$("signals").insertRow();
    if(d.side===side) tr.className="chosen";
    for(const item of [side==="N"?"북측":"남측",r.waiters+"명",r.queued+"대",r.occupied+"대",
                       r.pending+"팀",r.approach_s.toFixed(1)+"초",r.score_s.toFixed(1)]) {
      tr.insertCell().textContent=item;
    }
  }
  const reason=d.without_road!==d.side?"접근 지연을 제외하면 반대편이 선택됩니다. ":
    d.without_queue!==d.side?"관측한 승차장 대기열을 제외하면 반대편이 선택됩니다. ":"";
  set("decisionNote",reason+"첫 요청 당시의 점수가 낮은 쪽을 선택합니다. 점수는 도보 시간과 혼잡 부담을 합산한 비교값입니다.");
  $("earlier").disabled=!data.decisions.some(x=>x.time>=data.start && x.time<d.time);
  $("later").disabled=!data.decisions.some(x=>x.time>d.time);
}
function stepBooking(direction) {
  if (loading || !lastDecision) return;
  const candidates=data.decisions.filter(x=>x.time>=data.start && (x.time-lastDecision.time)*direction>0);
  const next=direction<0?candidates.at(-1):candidates[0];
  if(next) {playing=false;start();seek(next.time);}
}
$("earlier").onclick=()=>stepBooking(-1);
$("later").onclick=()=>stepBooking(1);
function status() {
  booking();
  set("speed",frame.speed.toFixed(1)); set("cars",frame.cars.length);
  set("halted",frame.halted); set("people",frame.people.length);
  set("crossing","횡단 중 "+frame.crossing+"명");
  for(const [i,id] of ["east","north","walk"].entries()) {
    const {color,left}=frame.signals[i];
    const txt=({G:i===2?"보행":"진행",r:"정지",y:"황색"})[color];
    set(id,txt+" "+left+"초");
    $(id).style.setProperty("--light",({G:"#5dffd3",r:"#ff908c",y:"#ffca45"})[color]);
  }
  $("seek").value=t;
  $("seek").setAttribute("aria-valuetext",clock(t));
  set("clock",clock(t));
}
function paint() {
  if (!data || !c || loading) return;
  frame=sceneAt(data,geo,t);
  if(frame.invalid || frame.overlaps.length || frame.pedestrianOverlaps) {
    playing=false;
    $("incident").hidden=false;
    set("incident",clock(t)+" · 위치 오류 "+frame.invalid+"건, 차량 겹침 "+frame.overlaps.length+
      "쌍, 보행자 표시 겹침 "+frame.pedestrianOverlaps+"쌍. 재생을 멈췄습니다.");
    playbackIcon();
  }
  const target=follow&&frame.cars.find(p=>p.id===follow);
  if(target) {
    if (target.x!==c.x||target.y!==c.y) { c.x=target.x; c.y=target.y; dirty=true; }
    set("follow",(target.kind==="taxi"?"택시 ":"차량 ")+target.id+"  ·  "+(target.speed*3.6).toFixed(1)+" km/h   ×");
  } else follow=null;
  $("follow").hidden=!target;
  if(dirty) {
    drawBase(base,c,data,geo,context);
    const metres=[1,2,5,10,20,50,100,200,500].filter(m=>m*c.k<95).at(-1)??1;
    $("scale").style.width=metres*c.k+"px";set("scale",metres+" m");
    dirty=false;
  }
  front.clearRect(0,0,c.w,c.h);
  drawFrame(front,c,data,geo,frame,follow);
  status();
}
function playbackIcon() {
  $("playIcon").setAttribute("d",playing?"M6 5h4v14H6zM14 5h4v14h-4z":"M7 4v16l13-8z");
  $("play").setAttribute("aria-label",playing?"일시정지":"재생");
}
function tick(now) {
  anim=0;
  if (!playing || loading || document.hidden) return;
  if(!previous) previous=now;
  if(now-previous>=1000/30-0.5) {
    const dt=Math.min(0.125,(now-previous)/1000)*Number($("rate").value);
    t=Math.round((t+dt)*1e9)/1e9;
    previous=now;
    if(t>data.end) {t=data.end;playing=false;playbackIcon();}
    paint();
  }
  if(playing) anim=requestAnimationFrame(tick);
}
function start() {
  cancelAnimationFrame(anim); previous=0; playbackIcon();
  if(playing && !loading && !document.hidden) anim=requestAnimationFrame(tick);
}
function toggle() {
  if(loading || !data) return;
  if (!playing && t>=data.end) t=data.start;
  playing=!playing; start();
}
function seek(time) {
  if (loading || !data) return;
  t=clamp(time,data.start,data.end);previous=0;paint();
}
function showAudit(audit,file) {
  $("auditLink").hidden=!audit;
  $("incident").hidden=true;
  set("spacing","");
  if (!audit) {
    $("auditLink").removeAttribute("href");
    set("auditTitle","재생 중 검사");
    set("auditText","차량끼리, 보행자끼리 겹치는지 매 프레임 확인합니다. 5분 전체 검사 기록은 500명 조건에서 제공합니다.");
    return;
  }
  set("auditTitle","5분 재생 검사");
  set("auditText",audit.interval_s+"초 간격으로 차량 위치 "+audit.active_poses.toLocaleString("ko-KR")+"건 검사 · 차체 겹침 "+audit.overlap_pairs+
    "건 · 도로 이탈 "+audit.off_road_bodies+"건 · 차량과 보행자 접촉 "+audit.vehicle_pedestrian_overlaps+"건");
  set("spacing",spacingSummary(audit));
  $("auditLink").href=file;
  if (!audit.ok) {
    playing=false; $("incident").hidden=false;
    set("incident","재생 검사에서 이상이 발견됐습니다. 기록을 확인하세요.");
  }
}
async function scenario(policy,people=data?.people??BASE_PEOPLE) {
  const token=++generation;
  const scale=policy==="stress" || policy==="liveStress";
  const method=policy==="stress"?"C":policy==="liveStress"?"live":policy;
  const saved=options.presets.includes(people);
  loading=true;
  $("demandControls").disabled=$("play").disabled=$("seek").disabled=true;
  for(const el of policies) el.disabled=true;
  $("demandError").hidden=true;
  $("overlay").hidden=false;
  set("overlay",names[policy]+" · "+people.toLocaleString("ko-KR")+"명 "+(saved?"기록을 불러오는 중입니다.":"조건으로 SUMO 계산 중입니다."));
  try {
    const [{clip,audit,auditFile},world]=await Promise.all([
      loadDemand(policy,people,options,revision),context||read("context.json")
    ]);
    if(token!==generation) return;
    // Commit the policy, counts and scene together only after a successful load.
    const geometry=createGeometry(clip.lanes);
    data=clip; geo=geometry; context=world; follow=null; dirty=true;
    lastDecision=null; $("booking").hidden=true;
    set("policy",names[policy]);
    set("appliedCount",clip.people.toLocaleString("ko-KR")+"명");
    set("method",methods[method]+(scale?" 일반 차량 유입은 1.5배입니다.":""));
    for(const el of policies) el.setAttribute("aria-pressed",String(el.dataset.policy===policy));
    $("baselineNote").hidden=clip.people===BASE_PEOPLE;
    showAudit(audit,auditFile);
    updateDemand(clip.people);
    $("seek").min=data.start; $("seek").max=data.end; set("end",clock(data.end));
    t=clamp(t,data.start,data.end);
  } catch(e) {
    if(token!==generation) return;
    if(data) {
      set("demandError",e.message+" 이전 "+data.people+"명 재생을 유지합니다.");
      $("demandError").hidden=false;
    } else {
      set("auditText","이 조건의 검사 결과를 표시할 수 없습니다.");
      set("overlay","기록을 열 수 없습니다. "+e.message);
    }
    console.error(e);
  } finally {
    if(token===generation) {
      loading=false;
      for(const el of policies) el.disabled=false;
      $("demandControls").disabled=false;
      $("play").disabled=$("seek").disabled=!data;
      $("overlay").hidden=!!data;
      if(data) { paint(); start(); }
    }
  }
}

function zoom(ratio,x=c.w/2,y=c.h/2) {
  const fixed=toWorld(c,x,y);
  c.k=clamp(c.k*ratio,Math.min(c.w/1250,c.h/950),42);
  const now=toWorld(c,x,y);
  c.x+=fixed.x-now.x; c.y+=fixed.y-now.y;
  preset=null;updateView();paint();
}
for(const el of presets) el.onclick=()=>{
  follow=null;preset=el.dataset.preset;c=cameraFor(preset,c.w,c.h);updateView();paint();
};
for(const el of policies) el.onclick=()=>scenario(el.dataset.policy);
$("play").onclick=toggle;
$("back").onclick=()=>seek(t-5);
$("seek").oninput=e=>seek(Number(e.target.value));
$("plus").onclick=()=>zoom(1.45);
$("minus").onclick=()=>zoom(1/1.45);
$("follow").onclick=()=>{follow=null;paint();};
canvas.addEventListener("wheel",e=>{
  e.preventDefault();zoom(Math.exp(-clamp(e.deltaY*0.002,-0.45,0.45)),e.offsetX,e.offsetY);
},{passive:false});
canvas.onpointerdown=e=>{
  if(!e.isPrimary||loading) return;
  canvas.setPointerCapture(e.pointerId);
  drag={id:e.pointerId,x:e.offsetX,y:e.offsetY,cx:c.x,cy:c.y,moved:false};
};
canvas.onpointermove=e=>{
  if(!drag||e.pointerId!==drag.id) return;
  const dx=e.offsetX-drag.x,dy=e.offsetY-drag.y;
  if(!drag.moved&&Math.hypot(dx,dy)<4) return;
  drag.moved=true; c.x=clamp(drag.cx-dx/c.k,-600,550);c.y=clamp(drag.cy+dy/c.k,-280,600);
  follow=null;preset=null;updateView();paint();
};
canvas.onpointerup=e=>{
  if(!drag || drag.id!==e.pointerId) return;
  if(!drag.moved && frame) {
    let near=null,limit=Math.max(9,c.k*2.4);
    for(const car of frame.cars) {
      const p=toScreen(c,car.x,car.y),d=Math.hypot(e.offsetX-p.x,e.offsetY-p.y);
      if(d<limit) {near=car.id;limit=d;}
    }
    follow=near===follow?null:near;
    if(follow) {preset=null; c.k=Math.max(7,c.k); updateView();}
    paint();
  }
  drag=null;
};
canvas.onpointercancel=()=>{drag=null;};
document.addEventListener("visibilitychange",start);
document.addEventListener("keydown",e=>{
  if(e.target.closest("button,select,input,a,.tableWrap")||e.metaKey||e.ctrlKey||e.altKey) return;
  if(e.code==="Space") {e.preventDefault();toggle();}
  if(e.key==="ArrowLeft"||e.key==="ArrowRight") {e.preventDefault();seek(t+(e.key==="ArrowLeft"?-1:1));}
  if(e.key==="Escape") {follow=null;paint();}
});
new ResizeObserver(resize).observe(map);
resize();
setupDemand();
Promise.all([read("results.json"),read("../seoul/targets.json")])
  .then(values=>renderReport(...values))
  .catch(e=>{set("sample","실험 집계 파일을 읽을 수 없습니다. "+e.message);console.error(e);});

read("ablation.json").then(study=>renderSensors(study))
  .catch(e=>{set("sensorEffect","추가 실험 결과를 읽을 수 없습니다. "+e.message);console.error(e);});
