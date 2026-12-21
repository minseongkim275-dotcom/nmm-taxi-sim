import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {defaultPolicy, names, renderReport, replayFiles} from "../street/report.mjs";

const html=readFileSync(new URL("../street/index.html",import.meta.url),"utf8");
const targets=JSON.parse(readFileSync(new URL("../seoul/targets.json",import.meta.url)));
const keys=["A","B","C","live","stress","liveStress"];

class Element {
  children=[];
  style={};
  textContent="";
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children=nodes; }
  insertRow() { const el=new Element(); this.append(el); return el; }
  insertCell() { return this.insertRow(); }
}
function mockDocument() {
  const elements=Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)].map(([,id])=>[id,new Element()]));
  elements.metric.value="pickup_s";
  return {elements,createElement:()=>new Element(),getElementById:id=>elements[id]};
}
const estimate=(mean,n=30)=>({mean,n,low:mean-1,high:mean+1});
function fixture() {
  const summary={};
  for (const key of keys) {
    summary[key]={
      valid:30,collisions:0,teleports:0,person_teleports:0,person_collision_warnings:0,
      metrics:{pickup_s:estimate(888)}, // diagnostic values must never be used
      valid_metrics:{
        north_people:estimate(300),south_people:estimate(200),
        peak_north_waiters:estimate(22),peak_south_waiters:estimate(15),
        walk_s:estimate(190),person_wait_s:estimate(100),person_wait_p95_s:estimate(230),
        pickup_s:estimate(290),pickup_p95_s:estimate(430),
        speed_kmh:estimate(25),time_loss_s:estimate(40),peak_minute_waiting:estimate(50)
      }
    };
  }
  return {
    seeds:30,people:500,sumo_version:"SUMO",summary,
    differences:{liveC:{pickup_s:estimate(999)}},
    valid_differences:{
      liveC:{pickup_s:estimate(-12.3),peak_north_waiters:estimate(-3)},
      liveStressStress:{pickup_s:estimate(8.5),peak_north_waiters:estimate(1)},
      liveB:{pickup_s:estimate(0),peak_north_waiters:estimate(0)}
    },
    valid_wins:{liveC:{pickup_s:{n:30,wins:25,ties:1,losses:4}}}
  };
}
const texts=el=>el.children.map(node=>node.textContent);

test("street viewer defaults to C+ and preserves the original B replay paths",()=>{
  const buttons=[...html.matchAll(/<button data-policy="(\w+)"[^>]*>([^<]+)<\/button>/g)];
  assert.deepEqual(buttons.map(([,key])=>key),keys);
  assert.equal(defaultPolicy,"live");
  assert.deepEqual(buttons.filter(([tag])=>tag.includes('aria-pressed="true"')).map(([,key])=>key),[defaultPolicy]);
  for(const [,key,label] of buttons) {
    assert.equal(label,names[key]);
    const suffix=key==="B"?"":"-"+key;
    assert.deepEqual(replayFiles(key),{audit:"audit"+suffix+".json",replay:"replay"+suffix+".json"});
  }
  assert.match(html,/id="metric"[^>]*>\s*<option value="pickup_s"/);
});

test("paired deltas, intervals and decreases come from valid matched runs, not differences of group means",()=>{
  const doc=mockDocument();
  renderReport(fixture(),targets,doc);
  const {sample,bars,pairs,passengers,rows,holdout,metric}=doc.elements;
  assert.match(sample.textContent,/6개 조건 · 180\/180회 유효/);
  assert.deepEqual(pairs.children.map(el=>texts(el)[1]),["−12.30초","+8.50초","0.00초"]);
  assert.equal(texts(pairs.children[0])[2],"30쌍 · 95% 구간 −13.30 ~ −11.30");
  assert.equal(texts(pairs.children[0])[3],"감소 25 · 동일 1 · 증가 4");
  assert.equal(bars.children.length,6);
  assert.deepEqual(texts(passengers.children[3]),["C+ 실시간","300.0","200.0","22.0","15.0","190.0","100.0","230.0","290.0","430.0"]);
  assert.deepEqual(texts(rows.children[5]),["C+ 교통 1.5배","30/30","25.0","40.0","50.0","0 / 0"]);
  assert.equal(holdout.children.length,2);
  metric.value="peak_north_waiters";
  metric.onchange();
  assert.deepEqual(pairs.children.map(el=>texts(el)[1]),["−3.00명","+1.00명","0.00명"]);
  assert.equal(pairs.children[0].children.length,3);
  assert.equal(texts(bars.children[0])[2],"22.0");
  renderReport(fixture(),targets,doc);
  assert.deepEqual([bars,passengers,rows,holdout].map(el=>el.children.length),[6,6,6,2]);
});

test("partial batches never show stale intervals, missing observations as zero, or invalid wins",()=>{
  const doc=mockDocument(), results=fixture();
  results.summary.live.valid=29;
  results.summary.live.valid_metrics.pickup_s=estimate(200,29);
  results.valid_differences.liveC.pickup_s=estimate(-1,29);
  results.valid_differences.liveB.pickup_s={n:0,mean:null,low:null,high:null};
  results.summary.liveStress.valid=0;
  results.summary.liveStress.valid_metrics={};
  delete results.valid_differences.liveStressStress.pickup_s;
  renderReport(results,targets,doc);
  const {sample,pairs,bars,passengers}=doc.elements;
  assert.match(sample.textContent,/149\/180회 유효/);
  assert.deepEqual(texts(pairs.children[0]),["C+ − C · 기본 교통","−1.00초","29쌍 · 구간 미산출"]);
  for(const i of [1,2]) assert.equal(texts(pairs.children[i])[1],"비교 불가");
  assert.deepEqual(texts(bars.children[3].children[2]),["구간 미산출"]);
  assert.equal(texts(passengers.children[5])[8],"–");
});

test("three-metric result uses the batch decision at both scales independently of the chart metric",()=>{
  const doc=mockDocument(), results=fixture();
  results.live_benefit={
    minimum_pairs:30,passed:false,conditions:{liveC:{passed:true},liveStressStress:{passed:false}}
  };
  renderReport(results,targets,doc);
  const {benefit}=doc.elements;
  assert.equal(benefit.hidden,false);
  assert.match(benefit.textContent,/기준 미충족 · 기본 교통 충족 · 교통 1.5배 미충족/);
  renderReport(fixture(),targets,doc);
  assert.equal(benefit.hidden,true);
});

test("sensor comparison distinguishes uncertain differences from decreases",async()=>{
  const {renderSensors}=await import("../street/report.mjs");
  const doc=mockDocument();
  const table={valid:30,valid_metrics:{pickup_s:estimate(320),time_loss_s:estimate(40)}};
  const diffs={liveHistory:{pickup_s:estimate(-15)},liveQueue:{pickup_s:estimate(-.5)},queueHistory:{pickup_s:estimate(-14.5)}};
  const sample={seeds:30,summary:{history:table,queue:table,live:table},valid_differences:diffs};
  renderSensors(sample,doc);
  assert.equal(doc.elements.sensorRows.children.length,3);
  assert.match(doc.elements.sensorEffect.textContent,/판단하기 어렵습니다/);
  diffs.liveQueue.pickup_s=estimate(-5);
  renderSensors(sample,doc);
  assert.equal(doc.elements.sensorRows.children.length,3);
  assert.match(doc.elements.sensorEffect.textContent,/단축/);
});

test("published report renders matched early passenger shares",()=>{
  const study=JSON.parse(readFileSync(new URL("../street/results.json",import.meta.url)));
  const doc=mockDocument();
  renderReport(study,targets,doc);
  assert.equal(doc.elements.early.hidden,false);
  assert.match(doc.elements.early.textContent,/첫 15분/);
  assert.equal(doc.elements.passengers.children.length,6);
  for(const [k,s] of Object.entries(study.summary)){
    const entries=study.runs[k].filter(r=>r.valid);
    const north=entries.reduce((sum,r)=>sum+r.early_north_people,0);
    const count=entries.reduce((sum,r)=>sum+r.early_people,0);
    assert.ok(north<=count && count>0 && s.valid===entries.length);
    if(!["A","B"].includes(k)) assert.ok(doc.elements.early.textContent.includes((north/count*100).toFixed(1)+"%"));
  }
});
