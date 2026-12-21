import {policies,comparisons,names,measures,summarize,formatResult,percent} from './study.mjs';
export const escapeHtml=value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const fields=Object.keys(measures);
export function csv({plan,rows}){
  const grid=[['scenario','people','optin','taxi_per_min_max','return_p','seed','policy','paired_valid','invalid_reason',...fields]];
  rows.forEach((group,i)=>{
    const {params:p,label}=plan.scenarios[i];
    for(const row of group) for(const key of policies) {
      const m=row[key];
      grid.push([label,p.people,p.optin,p.taxi_per_min_max,p.return_p,row.seed,key,policies.every(k=>!row[k].error),m.error||'',...fields.map(k=>m[k])]);
    }
  });
  const cell=x=>typeof x==='string'?'"'+x.replace(/^[=+@-]/,"'$&").replace(/[\r\n]/g,' ').replaceAll('"','""')+'"':x;
  return '\ufeff'+grid.map(row=>row.map(cell).join(',')).join('\r\n')+'\r\n';
}
export function statsTable(summary,keys){
  const header=keys.map(k=>'<th scope="col">'+k.split('').join(' − ')+'</th>').join('');
  const body=fields.map(metric=>{
    const label=metric==='pooled_pct' && keys[0].length===2 ? '합승자 비율 차이 (%p)' : measures[metric];
    const cells=keys.map(k=>'<td>'+formatResult(summary.stats[metric][k])+'</td>').join('');
    return '<tr><th scope="row">'+label+'</th>'+cells+'</tr>';
  }).join('');
  return '<table><thead><tr><th scope="col">지표</th>'+header+'</tr></thead><tbody>'+body+'</tbody></table>';
}
export function invalidTable(summary) {
  if(!summary.invalid.length) return '<p>무효 실행이 없습니다.</p>';
  return '<table><thead><tr><th>시드</th><th>정책</th><th>제외 사유</th></tr></thead><tbody>'+
    summary.invalid.map(r=>'<tr><td>'+r.seed+'</td><td>'+r.policy+'</td><td>'+escapeHtml(r.reason)+'</td></tr>').join('')+'</tbody></table>';
}
export function report({plan,rows,hashes,model}){
  const parts=rows.map((group,i)=>{
    const {label,params:p}=plan.scenarios[i], s=summarize(group);
    return `<section><h2>${escapeHtml(label)}</h2>
      <p>관객 ${p.people}명 · 합승 동의율 ${percent(p.optin)}% · 기사 유입 최대 ${p.taxi_per_min_max}대/분 · 복귀율 ${percent(p.return_p)}%</p>
      <p>시드 ${plan.start}–${plan.start+plan.count-1} · 유효 시드 ${s.valid}/${plan.count}개 · 무효 ${s.invalid.length}건</p>
      ${s.valid<30?'<p>유효 시드 30개 미만으로 통계 산출을 보류했습니다.</p>':
      '<h3>정책별 평균과 95% 신뢰구간</h3>'+statsTable(s,policies)+'<h3>동일 시드의 정책 차이와 95% 신뢰구간</h3>'+statsTable(s,comparisons)}
      <h3>실행 검증</h3>${invalidTable(s)}</section>`;
  }).join('');
  return `<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>잠실 택시 정책 비교 보고서</title><style>
    body{max-width:920px;margin:40px auto;padding:0 3%;font:15px/1.6 system-ui,sans-serif;color:#163041}
    h2{margin-top:32px;color:#007467;border-top:2px solid;padding-top:12px}h3{margin:22px 0 5px}
    table{width:100%;border-collapse:collapse;font:13px/1.4 system-ui;font-variant-numeric:tabular-nums}
    th,td{text-align:right;border-bottom:1px solid #dce6ee;padding:6px}th:first-child,td:first-child{text-align:left}
    thead{background:#eef6f7}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:11px}
    @media print{body{margin:0;font-size:11px}table{font-size:10px}td,th{padding:3px}section+section,aside{break-before:page}h3,h2{break-after:avoid}tr{break-inside:avoid}}
    </style><h1>잠실 공연 퇴장 택시 정책 비교</h1>
    <p>${policies.map(k=>k+' '+names[k]).join('　·　')}</p>
    <p>빠른 계산 모형 · 도로 혼잡과 수단 이탈을 반영하지 않습니다. 귀가는 공연 종료부터 하차까지, 대기는 호출부터 탑승까지입니다.
    승객별 지표를 시드별로 집계하고 평균 ± 양측 95% Student t 신뢰구간 반폭을 표시합니다.
    차이는 같은 시드에서 앞 정책 값에서 뒤 정책 값을 뺀 결과입니다. 한 정책이라도 무효면 그 조건의 세 정책 모두에서 해당 시드를 제외합니다.
    구역별 대기 최대치는 기록 시점 기준입니다. 합승자가 없는 경우 우회 시간은 산출하지 않습니다. — 표시는 관측값이 부족한 경우입니다. 신뢰구간은 난수 변동만 나타냅니다.</p>
    ${parts}<aside><h2>계산에 사용한 입력</h2><pre>${escapeHtml(JSON.stringify({model,hashes,base:plan.scenarios[0].params},null,2))}</pre></aside></html>`;
}
