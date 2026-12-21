export const names = {
  A:"A 단독", B:"B 합승", C:"C 기존", live:"C+ 실시간",
  stress:"C 교통 1.5배", liveStress:"C+ 교통 1.5배"
};
export const defaultPolicy = "live";

export function replayFiles(policy, revision="") {
  const suffix=policy==="B"?"":"-"+policy;
  return {replay:"replay"+suffix+".json",audit:"audit"+suffix+".json"+revision};
}

export function spacingSummary(audit) {
  const {raw_pedestrian_overlap_pairs:raw,pedestrian_overlap_pairs:display}=audit;
  if (!Number.isFinite(raw) || !Number.isFinite(display)) return "";
  return "보행자 간격 0.5m 미만 누계 · 원본 "+raw.toLocaleString("ko-KR")+
    "쌍 → 화면 "+display.toLocaleString("ko-KR")+"쌍";
}

const contrasts = [
  ["liveC","C+ − C","기본 교통"],
  ["liveStressStress","C+ − C","교통 1.5배"],
  ["liveB","C+ − B","기본 교통"]
];
const passengerMetrics = [
  "north_people","south_people","peak_north_waiters","peak_south_waiters",
  "walk_s","person_wait_s","person_wait_p95_s","pickup_s","pickup_p95_s"
];
const unit = key=>key.endsWith("_s")?"초":key==="speed_kmh"?" km/h":key==="peak_minute_waiting"?"대":"명";
const fmt = (x,n=1)=>Number.isFinite(x)?x.toFixed(n):"–";
const signed = x=>Math.abs(x)<0.005?"0.00":(x>0?"+":"−")+fmt(Math.abs(x),2);
const hasInterval = m=>m?.n>=30 && Number.isFinite(m.low) && Number.isFinite(m.high);

export function renderReport(results,targets,doc=document) {
  const $=id=>doc.getElementById(id);
  const {summary,seeds,people,valid_differences:diff}=results;
  const keys=Object.keys(names).filter(key=>summary[key]);
  const metric=(key,field)=>summary[key]?.valid_metrics?.[field];
  const value=(key,field)=>metric(key,field)?.mean;
  const total=keys.length*seeds, valid=keys.reduce((s,key)=>s+summary[key].valid,0);
  $("sample").textContent=results.sumo_version+" · 승객 "+people+"명 · 동일 시드 "+seeds+"개 × "+keys.length+"개 조건 · "+valid+"/"+total+"회 유효";
  const benefit=results.live_benefit;
  $("benefit").hidden=!benefit;
  if(benefit) {
    const statuses=[
      benefit.passed?"세 지표 동시 감소 기준 충족":"세 지표 동시 감소 기준 미충족",
      ...contrasts.slice(0,2).map(([key,,scale])=>scale+" "+(benefit.conditions[key].passed?"충족":"미충족"))
    ];
    $("benefit").textContent=statuses.join(" · ")+
      ". 두 교통량에서 C+와 기존 C의 북측 승차 인원, 승차장 대기 시간, 택시 출발까지 걸린 시간을 비교했습니다. "+
      "각 지표의 유효 시드가 "+benefit.minimum_pairs+"쌍 이상이고 차이의 95% 신뢰구간이 모두 0보다 낮아야 합니다.";
  }

  function chart() {
    const selected=$("metric").value;
    $("pairs").replaceChildren();
    for(const [key,title,scale] of contrasts) {
      const m=diff?.[key]?.[selected];
      const pair=doc.createElement("div");
      const label=doc.createElement("span");
      label.textContent=title+" · "+scale;
      const delta=doc.createElement("strong");
      const available=m?.n>0 && Number.isFinite(m.mean);
      delta.textContent=available?signed(m.mean)+unit(selected):"비교 불가";
      const detail=doc.createElement("small");
      const interval=hasInterval(m)?"95% 구간 "+signed(m.low)+" ~ "+signed(m.high):"구간 미산출";
      detail.textContent=available?m.n+"쌍 · "+interval:"유효한 시드 쌍 없음";
      pair.append(label,delta,detail);
      const counts=results.valid_wins?.[key]?.[selected];
      if(available && counts?.n===m.n) {
        const trend=doc.createElement("small");
        trend.textContent="감소 "+counts.wins+" · 동일 "+counts.ties+" · 증가 "+counts.losses;
        pair.append(trend);
      }
      $("pairs").append(pair);
    }
    const metrics=keys.map(k=>metric(k,selected));
    const max=Math.max(1,...metrics.map(m=>hasInterval(m)?m.high:m?.mean??0))*1.05;
    $("bars").replaceChildren();
    for(const [i,m] of metrics.entries()) {
      const bar=doc.createElement("div");
      bar.className=keys[i].startsWith("live")?"bar live":"bar";
      const label=doc.createElement("span");
      label.textContent=names[keys[i]];
      const rail=doc.createElement("div");
      rail.className="rail";
      const length=doc.createElement("b");
      length.style.width=100*(m?.mean??0)/max+"%";
      rail.append(length);
      const result=doc.createElement("output");
      result.textContent=fmt(m?.mean);
      const interval=doc.createElement("small");
      if (hasInterval(m)) {
        const line=doc.createElement("i");
        line.style.left=100*m.low/max+"%";
        line.style.width=100*(m.high-m.low)/max+"%";
        rail.append(line);
        interval.textContent=fmt(m.low)+" – "+fmt(m.high);
      } else interval.textContent="구간 미산출";
      result.append(interval);
      bar.append(label,rail,result);
      $("bars").append(bar);
    }
  }
  chart();
  $("metric").onchange=chart;
  function row(parent,items) {
    const tr=parent.insertRow();
    for(const item of items) tr.insertCell().textContent=item;
  }
  for(const id of ["passengers","rows","holdout"]) $(id).replaceChildren();
  for(const key of keys) {
    const s=summary[key];
    row($("passengers"), [names[key],...passengerMetrics.map(k=>fmt(value(key,k)))]);
    row($("rows"), [names[key],s.valid+"/"+seeds,
      ...["speed_kmh","time_loss_s","peak_minute_waiting"].map(k=>fmt(value(key,k))),
      s.collisions+" / "+(s.teleports+s.person_teleports)]);
  }
  const earlyShare=key=>100*value(key,"early_north_people")/value(key,"early_people");
  const hasEarly=["C","live","stress","liveStress"].every(k=>Number.isFinite(earlyShare(k)));
  $("early").hidden=!hasEarly;
  if(hasEarly) {
    const ratio=(x,y)=>fmt(earlyShare(x))+"% → "+fmt(earlyShare(y))+"%";
    $("early").textContent="첫 15분에 출발한 승객 중 북측 배정 비율은 기존 C에서 C+로 전환하면 기본 교통에서 "+
      ratio("C","live")+", 교통 1.5배에서 "+ratio("stress","liveStress")+"로 바뀝니다.";
  }
  const warnings=keys.reduce((n,k)=>n+summary[k].person_collision_warnings,0);
  $("note").textContent="유효한 시드 또는 시드 쌍이 30개 미만이면 95% 신뢰구간을 생략합니다. 속도는 총 주행 거리를 승하차 정차를 뺀 총 통행 시간으로 나눈 값입니다. 최대 정지는 차로별 대기 시간을 1분씩 합산해 구합니다. 충돌과 강제 이동은 전체 실행의 합계입니다. 보행자 간 접촉 경고 "+warnings+"건, 무효 실행 "+(total-valid)+"회입니다.";
  for(const [direction,label] of [["inbound","유입"],["outbound","유출"]]) {
    const error=value("B",direction+"_holdout_error_pct");
    row($("holdout"),[label,fmt(targets.targets[direction][22]),fmt(targets.holdout[direction][22]),
      fmt(value("B",direction)),Number.isFinite(error)?fmt(error)+"%":"–"]);
  }
}

export function renderSensors(study, doc=document) {
  const $=id=>doc.getElementById(id);
  const body=$("sensorRows");
  body.replaceChildren();
  for(const [key,label] of [["history","배정 이력"],["queue","이력 + 대기열"],["live","이력 + 대기열 + 접근 속도"]]) {
    const {valid,valid_metrics:m}=study.summary[key];
    const row=body.insertRow();
    row.insertCell().textContent=label;
    row.insertCell().textContent=valid+"/"+study.seeds;
    for(const k of ["north_people","peak_north_waiters","walk_s","person_wait_s","pickup_s","time_loss_s"])
      row.insertCell().textContent=fmt(m[k]?.mean);
  }
  const describe=(title,key)=>{
    const d=study.valid_differences[key]?.pickup_s;
    if(!hasInterval(d)) return title+"의 차이는 유효 시드가 부족해 판단하기 어렵습니다.";
    const direction=d.high<0?"단축됐습니다.":d.low>0?"늘어났습니다.":"증감 방향을 판단하기 어렵습니다.";
    return title+"의 차이는 "+signed(d.mean)+"초로, 95% 신뢰구간은 "+signed(d.low)+"~"+signed(d.high)+"초입니다. "+
      (d.high<0||d.low>0?"택시 출발까지 걸린 시간이 ":"")+direction;
  };
  $("sensorEffect").textContent=describe("대기열 추가 전후","queueHistory")+" "+describe("접근 속도 추가 전후","liveQueue");
}
