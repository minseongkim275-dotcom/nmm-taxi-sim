import {policies,names,comparisons,percent,signed,formatResult,summarize,planFor} from './study.mjs';
import {csv,report,statsTable,invalidTable,escapeHtml as esc} from './report.mjs';
import {execute,inputHashes} from './pool.mjs';
import {renderCurves} from './curves.mjs';

const $=selector=>document.querySelector(selector);
const content=$('#content'),context=$('#context'),form=$('#config');
const {defaults,entries}=globalThis.NmmParams;
let tab=location.hash==='#sumo'?'sumo':'compare',scenario=0,study,summary=[],traffic,chart,controller,hashes;
const number=v=>v.toLocaleString('ko-KR');
const hours=p=>String(p.end_hour).padStart(2,'0')+':00';
const table=(heads,rows)=>'<div class="table-wrap"><table><thead><tr>'+heads.map(h=>'<th scope="col">'+h+'</th>').join('')+'</tr></thead><tbody>'+
  rows.map(cells=>'<tr>'+cells.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
const indicator=(s,style='')=>'<span class="indicator '+style+'">'+s+'</span>';
const colored=(k,body)=>'<span style="--color:var(--'+k+')">'+body+'</span>';
function announce(text=''){
  $('#notice').hidden=!text;
  $('#notice').textContent=text;
}
function showStudy(data){
  study=data;
  summary=study.rows.map(summarize);
  scenario=0;
  $('#export').disabled=false;
  render();
}
function selectTab(name){
  tab=name;
  history.replaceState(null,'',name==='sumo'?'#sumo':location.pathname);
  document.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.tab===tab)));
  render();
}
function conditions(){
  const plan=study.plan;
  const p=plan.scenarios[scenario].params;
  const selector=tab==='sensitivity'?'기준 조건':'<select id="scenario" aria-label="실험 조건">'+plan.scenarios.map((s,i)=>
    '<option value="'+i+'" '+(i===scenario?'selected':'')+'>'+esc(s.label)+'</option>').join('')+'</select>';
  const shown=tab==='sensitivity'?plan.scenarios[0].params:p;
  const totals=tab==='sensitivity'?summary:[summary[scenario]];
  const valid=totals.reduce((n,s)=>n+s.valid,0);
  const total=plan.count*totals.length;
  context.innerHTML=`<div class="infos">${selector}<span>관객 <b>${number(shown.people)}명</b></span><span>합승 동의 <b>${percent(shown.optin)}%</b></span><span>기사 유입 <b>${shown.taxi_per_min_max}대/분</b></span><span>복귀 <b>${percent(shown.return_p)}%</b></span></div>
    ${indicator('유효 시드 '+valid+' / '+total,valid===total?'':'warn')}`;
  if($('#scenario')) $('#scenario').onchange=e=>{scenario=Number(e.target.value);render();};
}
function render(){
  chart?.disconnect();
  context.replaceChildren();
  if(tab==='sumo') return showTraffic();
  if(tab==='params') return showParams();
  if(!study){
    content.innerHTML='<div class="panel">실험 설정에서 새 실험을 시작하세요.</div>';
    return;
  }
  conditions();
  const s=summary[scenario];
  if(tab==='sensitivity') return showSensitivity();
  if(tab==='runs') return showRuns(s);
  if(s.valid<30){
    content.innerHTML='<div class="panel"><h2>유효 시드가 30개 미만입니다</h2><p>결과를 산출하지 않았습니다. 무효 사유를 확인하고 실험 조건을 바꿔 주세요.</p>'+invalidTable(s)+'</div>';
    return;
  }
  const p=study.plan.scenarios[scenario].params;
  const avg=s.stats.exit_home_avg_min;
  const diff=avg.CA;
  const direction=diff.mean+diff.ci<0?'단축':diff.mean-diff.ci>0?'증가':'차이 불확실';
  const cards=policies.map(k=>`<div class="panel" style="--color:var(--${k})">
      <div class="label"><span class="badge">${k}</span>${names[k]}</div>
      <div class="num">${signed(avg[k].mean)}<span>분</span></div>
      <small>95% 신뢰구간　±${signed(avg[k].ci)}분</small></div>`).join('');
  content.innerHTML=`<div class="cards" aria-label="공연 종료 후 평균 귀가 시간">${cards}</div>
    <div class="cols">
      <div class="panel"><div class="row"><h2>누적 귀가 인원</h2><div class="legend">${policies.map(k=>colored(k,k+' '+names[k])).join('')}</div></div>
      <p>공연 종료 ${hours(p)} 기준 · 5분 간격 평균 (명)</p><div id="chart"></div></div>
      <div class="panel impact"><h2>단독 탑승 대비 합승과 구역 배정</h2>
      <div class="effect"><div class="num">${signed(Math.abs(diff.mean))}<span>분 ${direction}</span></div>
      <p>C − A의 95% 신뢰구간　${signed(diff.mean-diff.ci)} ~ ${signed(diff.mean+diff.ci)}분</p></div>
      <div class="row"><span>탑승 대기 시간</span><b>${signed(s.stats.wait_avg_min.CA.mean)}분</b></div>
      <div class="row"><span>차내 이동 시간</span><b>${signed(s.stats.ride_avg_min.CA.mean)}분</b></div>
      <div class="row"><span>마지막 귀가 시간</span><b>${signed(s.stats.exit_home_max_min.CA.mean)}분</b></div></div>
    </div>
    <div class="panel"><div class="row"><h2>세부 지표</h2>
      <select id="metricMode" aria-label="지표 보기"><option value="policies">정책별 평균</option><option value="diff">정책 간 차이</option></select></div>
      <p>시드별 지표의 평균 ± 95% 신뢰구간 반폭 · 차이가 음수면 앞 정책의 값이 더 작습니다.</p>
      <div class="table-wrap" id="stats">${statsTable(s,policies)}</div>
      <details><summary>지표와 계산 방법</summary><ul class="notes">
      <li>귀가 시간은 공연 종료부터 하차까지, 탑승 대기는 호출부터 탑승까지입니다. 일행별 인원수를 반영합니다.</li>
      <li>각 시드에 동일한 인파와 기사 유입 난수열을 사용합니다. 차이는 같은 시드의 두 값을 뺀 뒤 집계합니다. A는 한 일행이 택시 한 대를 이용합니다.</li>
      <li>신뢰구간은 시드가 달라질 때의 변동을 나타냅니다. 모형의 가정에서 생기는 오차는 포함하지 않습니다.</li>
      <li>세 정책 중 하나라도 무효면 해당 시드는 비교에서 제외됩니다. 구역별 최대치는 ${p.timeline_s}초 간격으로 관측합니다.</li>
      <li>합승자가 없으면 우회 시간을 계산하지 않습니다. 모든 유효 시드에서 관측되지 않은 지표는 — 로 표시합니다.</li>
      </ul></details></div>`;
  chart=renderCurves($('#chart'),s.curves,p.people);
  $('#metricMode').onchange=e=>$('#stats').innerHTML=statsTable(s,e.target.value==='diff'?comparisons:policies);
}
function showSensitivity(){
  const rows=summary.map((s,i)=>{
    const avg=s.stats.exit_home_avg_min;
    return [esc(study.plan.scenarios[i].label), ...policies.map(k=>formatResult(avg[k])),formatResult(avg.CA),
      s.valid+' / '+study.plan.count,'<button data-show="'+i+'">상세 보기</button>'];
  });
  content.innerHTML=`<div class="panel"><h2>가정에 따른 평균 귀가 시간</h2>
    <p>기준 조건에서 한 항목씩 바꿨습니다. 같은 시드로 계산한 평균 ± 95% 신뢰구간 반폭입니다.</p>
    ${table(['조건','A (분)','B (분)','C (분)','C − A (분)','유효 시드','비교'],rows)}
    <p class="foot">C − A가 음수면 합승과 구역 배정으로 평균 귀가 시간이 줄어듭니다. 유효 시드가 30개 미만이면 — 로 표시합니다.</p></div>
    <div class="panel"><h2>합승과 승차 구역 배정의 효과</h2>
    ${table(['조건','합승 추가 B − A (분)','구역 배정 추가 C − B (분)'],summary.map((s,i)=>[esc(study.plan.scenarios[i].label),formatResult(s.stats.exit_home_avg_min.BA),formatResult(s.stats.exit_home_avg_min.CB)]))}
    <p class="foot">C에는 구역 분산과 탑승 준비 시각을 고려한 배차가 함께 들어갑니다.</p></div>`;
  content.querySelectorAll('[data-show]').forEach(b=>b.onclick=()=>{scenario=+b.dataset.show;selectTab('compare');});
}
function showRuns(s){
  const {start,count}=study.plan;
  const rows=study.rows[scenario].map(row=>{
    const valid=!policies.some(k=>row[k].error);
    const cells=policies.map(k=>row[k].error?'—':signed(row[k].exit_home_avg_min));
    const query=NmmControls.query(study.plan.scenarios[scenario].params,row.seed);
    const replay=valid?'<a href="../3d.html?'+query+'" target="_blank" rel="noopener">근사 3D ↗</a>':'—';
    return [row.seed,...cells,valid?signed(row.C.exit_home_avg_min-row.A.exit_home_avg_min):'—',valid?'유효':indicator('비교 제외','warn'),replay];
  });
  content.innerHTML=`<div class="panel"><h2>실행 검증</h2><p>시드 ${start}–${start+count-1} · ${count*3}회 실행 · 무효 ${s.invalid.length}건 · 비교에서 제외한 시드 ${count-s.valid}개</p>
    <div class="table-wrap">${invalidTable(s)}</div></div>
    <div class="panel"><h2>시드별 평균 귀가 시간</h2><p>단위는 분입니다. 정책별 입력과 지표는 JSON으로 내보낼 수 있습니다.</p>
    ${table(['시드','A','B','C','C − A','상태','재현'],rows)}</div>`;
}
function showTraffic(){
  if(!traffic){content.textContent='SUMO 집계 파일을 불러올 수 없습니다.';return;}
  context.innerHTML='<b>SUMO 저장 기록 · 시드 '+traffic.seed+'</b>'+indicator('단일 시드','warn');
  const time=v=>v==null?'—':signed(v);
  const statuses={partial:'일부 확인',invalid:'무효'};
  const rows=traffic.runs.map(r=>[esc(r.key),time(r.exit_home_avg_min),time(r.home_avg_min),time(r.exit_home_p95_min),time(r.wait_avg_min),indicator(statuses[r.status],r.status==='invalid'?'error':'warn')]);
  content.innerHTML=`<div class="panel"><div class="row"><h2>기존 기록별 이동 시간</h2><a href="../street/">새 2D 도로 재생과 혼잡 검증 ↗</a><a href="../sumo3d.html">기존 3D ↗</a></div>
    <p>모든 시간은 분 단위입니다. NYC는 뉴욕 실측 동의율, 60은 동의율 60% 가정을 뜻합니다.</p>
    ${table(['시나리오','종료 후 귀가','호출 후 귀가','종료 후 귀가 p95','평균 대기','검증'],rows)}
    <p class="foot">${esc(traffic.note)}</p></div>
    <div class="panel"><h2>교착 및 기록 점검</h2><p>값이 없는 항목은 — 로 표시합니다.</p>
    ${table(['시나리오','미탑승 (명)','운행 시간 / 계획','최대 위치 기록 간격 (초)','텔레포트 (회)'],traffic.runs.map(r=>[esc(r.key),r.unboarded??'—',r.ride_vs_plan??'—',r.max_keyframe_gap_s??'—',r.teleports??'—']))}
    <ul class="notes">${[...new Set(traffic.runs.map(r=>(r.status==='invalid'?r.key+' · ':'')+r.reason))].map(v=>'<li>'+esc(v)+'</li>').join('')}</ul></div>`;
}
function showParams(){
  context.innerHTML='<b>모형 기본값 · '+entries.length+'개 항목</b><a href="../params/registry.yaml" download>레지스트리 저장 ↓</a>';
  const status={measured:'실측',assumed:'가정',calibrated:'보정'}, confidence={low:'하',medium:'중',high:'상'};
  content.innerHTML=`<div class="panel sources"><h2>입력값과 근거</h2>
    <p>실험 설정에서 바꾼 항목은 가정으로 해석합니다. 개별 실험의 입력값은 결과 JSON에 저장됩니다.</p>
    ${table(['항목','기본값','분류','신뢰도','근거'],entries.map(e=>[esc(e.label),esc([e.value].flat().join(' / '))+' '+esc(e.unit),status[e.status],confidence[e.confidence],esc(e.source)]))}</div>`;
}

function fillForm(plan){
  const values={...plan.scenarios[0].params,start:plan.start,count:plan.count};
  for(const input of form.querySelectorAll('input')){
    const value=values[input.name];
    input.value=['return_p','optin'].includes(input.name)?percent(value):value;
  }
  estimate();
}
function estimate(){
  const count=form.elements.count.valueAsNumber;
  $('#estimate').textContent=form.elements.count.validity.valid?
    '3가지 조건 × 3개 정책 × '+count+'개 시드 = 총 '+number(count*9)+'회 실행':'시드 수는 30~200 사이의 정수로 입력하세요.';
}
const fetchFile=async url=>{
  const res=await fetch(url,{cache:'no-cache'}).catch(()=>{
    throw new Error('실험 파일을 읽지 못했습니다. 로컬 서버 연결을 확인하고 페이지를 다시 열어 주세요.');
  });
  if(!res.ok) throw new Error('파일을 읽지 못했습니다. '+res.status);
  return res;
};
const readHashes=()=>inputHashes(async path=>(await fetchFile(path)).arrayBuffer());
function pending(active){
  $('#running').hidden=!active;
  $('#setup').disabled=active;
  $('#export').disabled=active||!study;
}
form.oninput=estimate;
form.onsubmit=async event=>{
  event.preventDefault();
  const options=Object.fromEntries([...new FormData(form)].map(([k,v])=>[k,+v]));
  for(const k of ['optin','return_p']) options[k]=Math.round(options[k]*100)/10000;
  $('#settings').close();
  const control=new AbortController();
  controller=control;
  pending(true);
  announce();
  $('#bar').value=0;
  $('#progress').textContent='실험을 준비하고 있습니다.';
  try{
    const plan=planFor(defaults,options);
    const latest=await readHashes();
    if(hashes&&JSON.stringify(hashes)!==JSON.stringify(latest)) throw new Error('입력이 변경됐습니다. 페이지를 새로고침해 주세요.');
    const result=await execute(plan,latest,{
      workers:Math.max(1,Math.min(4,(navigator.hardwareConcurrency||3)-1)),
      createWorker:url=>new Worker(url,{type:'module'}), signal:control.signal,
      progress(n,total){
        const pct=Math.round(n/total*100);
        $('#bar').value=pct;
        $('#progress').textContent='새 실험 실행 중　'+n*3+' / '+total*3+'회 · '+pct+'%';
      }
    });
    showStudy(result);
    selectTab('compare');
    const invalid=summary.reduce((n,s)=>n+s.invalid.length,0);
    announce('총 '+number(plan.count*9)+'회 계산을 마쳤습니다. '+(invalid?'무효 '+invalid+'건은 실행 기록에서 확인하세요.':'모든 시드가 유효합니다.')+' 결과를 보관하려면 내보내기를 사용하세요.');
  }catch(e){
    announce(e.name==='AbortError'?'새 실험을 중단했습니다. 이전 결과는 그대로 유지됩니다.':e.message);
  }finally{
    controller=null;
    pending(false);
  }
};
$('#cancel').onclick=()=>controller?.abort();
$('#setup').onclick=()=>{fillForm(study?.plan||planFor(defaults));$('#settings').showModal();};
$('#reset').onclick=()=>fillForm(planFor(defaults));
$('#export').onclick=()=>$('#downloads').showModal();
document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>b.closest('dialog').close());
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>selectTab(b.dataset.tab));
document.querySelectorAll('[data-type]').forEach(b=>b.onclick=()=>{
  const format=b.dataset.type;
  const source={csv,html:report,json:JSON.stringify}[format](study);
  const mime={csv:'text/csv',html:'text/html',json:'application/json'}[format];
  const link=document.createElement('a');
  link.href=URL.createObjectURL(new Blob([source],{type:mime+';charset=utf-8'}));
  link.download='jamsil-'+study.plan.start+'-'+study.plan.count+'.'+format;
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  $('#downloads').close();
});
document.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.tab===tab)));
$('#setup').disabled=true;
try {
  const [sample,archived]=await Promise.all([
    fetchFile('baseline.json').then(r=>r.json()).catch(()=>null),
    fetchFile('../traffic/summary.json').then(r=>r.json()).catch(()=>null)
  ]);
  traffic=archived;
  hashes=await readHashes();
  if(sample&&Object.entries(hashes).every(([k,v])=>sample.hashes[k]===v)) showStudy(sample);
  else{
    render();
    announce('현재 입력과 일치하는 저장 결과가 없습니다. 실험 설정에서 계산을 실행하세요.');
  }
}catch(e){announce(e.message);render();}
finally{pending(false);}
