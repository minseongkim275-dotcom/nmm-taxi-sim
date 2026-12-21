// Shared by the browser worker and Node. All durations in the report are minutes.
export const policies = ['A','B','C'];
export const comparisons = ['BA','CA','CB'];
export const names = {A:'단독 탑승', B:'합승', C:'합승 + 구역 배정'};
export const measures = {
  exit_home_avg_min:'귀가 평균 (분)', exit_home_p50_min:'귀가 중앙값 (분)',
  exit_home_p95_min:'귀가 95백분위 (분)', exit_home_max_min:'마지막 귀가 (분)',
  wait_avg_min:'탑승 대기 평균 (분)', wait_p95_min:'탑승 대기 95백분위 (분)',
  ride_avg_min:'차내 시간 평균 (분)', pooled_pct:'합승자 비율 (%)', detour_avg_min:'합승 우회 평균 (분)',
  taxi_trips:'택시 운행 수 (회)', people_per_taxi:'운행당 승객 (명)',
  rider_saving_won:'요금 절감 합계 (원)', driver_fare_per_trip:'운행당 요금 (원)',
  ...Object.fromEntries(['A','B','C','D'].flatMap(z=>[
    ['peak_people_'+z,z+'구역 최대 대기 (명)'], ['peak_taxi_'+z,z+'구역 최대 택시 줄 (대)']
  ]))
};
export const inputs=['params/registry.js','engine.js','data.js','lab/study.mjs','lab/worker.mjs'];
export const limits={start:[1,999999], count:[30,200], people:[100,8000],
  taxi_per_min_max:[6,40], optin:[0,1], return_p:[0,1]};
export function planFor(defaults, options={}) {
  const config = {start:1, count:30, ...options};
  for(const [key, value] of Object.entries(config)){
    const range=limits[key];
    if(!Object.hasOwn(limits,key) || !Number.isFinite(value) || value<range[0] || value>range[1] ||
       (!['optin','return_p'].includes(key) && !Number.isInteger(value)))
      throw new RangeError('실험 입력값을 확인하세요. '+key);
  }
  const {start,count,...values}=config;
  const base={...defaults,...values};
  const optin = base.optin === 0.6 ? (defaults.optin===0.6 ? 0.3 : defaults.optin) : 0.6;
  const supply = base.taxi_per_min_max === 12 ? 20 : 12;
  return {start,count,scenarios:[
    {label:'기준 조건',params:base},
    {label:'합승 동의율 '+percent(optin)+'%', params:{...base,optin}},
    {label:'기사 유입 '+supply+'대/분',params:{...base,taxi_per_min_max:supply}}
  ]};
}
export function trials(plan) {
  return plan.scenarios.flatMap((_,scenario) => Array.from({length:plan.count},
    (_,i)=>({scenario,seed:i+plan.start})));
}
export function extract({metrics:m,groups},expectedPeople) {
  const errors=[];
  if(m.people!==expectedPeople) errors.push('수요 인원 불일치');
  if(m.unboarded) errors.push('종료 시 미탑승 '+m.unboarded+'명');
  if(m.party_missing_or_duplicated) errors.push('누락·중복 일행 '+m.party_missing_or_duplicated+'팀');
  if(m.taxi_double_assigned) errors.push('택시 중복 배정 '+m.taxi_double_assigned+'건');
  if(!Number.isFinite(m.exit_home_avg_min)) errors.push('귀가 시각 누락');
  if(errors.length) return {error:errors.join(' · ')};
  const arrivals=[0];
  let people=0;
  for(const group of groups) for(const p of group.members){
    if(!Number.isInteger(p.size)||p.size<=0) return {error:'일행 인원 오류'};
    const depart=group.taxi?.t_depart, duration=group.ride[p.id];
    if(![depart,duration].every(t=>Number.isFinite(t)&&t>=0)) return {error:'하차 시각 오류'};
    const time=depart+duration;
    if(!Number.isFinite(time) || time<0) return {error:'하차 시각 오류'};
    const bin=Math.ceil(time/300);
    while(arrivals.length<=bin) arrivals.push(0);
    arrivals[bin]+=p.size;
    people+=p.size;
  }
  if(people!==expectedPeople) return {error:'하차 인원 불일치'};
  const record={arrivals};
  for(const key of Object.keys(measures)){
    if(key==='detour_avg_min' && !m.pooled_people_share) record[key]=null;
    else if(key==='pooled_pct') record[key]=m.pooled_people_share*100;
    else if(key.startsWith('peak_')){
      const counts=key.startsWith('peak_people_')?m.max_zone_people:m.max_taxi_queue;
      record[key]=counts?.['ABCD'.indexOf(key.at(-1))];
    }else record[key]=m[key];
  }
  return record;
}
export function runSeed(plan,{scenario,seed},game,engine) {
  const params=plan.scenarios[scenario].params;
  const row={seed};
  for(const policy of policies){
    try {
      const r=engine.run(policy,params,game,seed,{paired:true});
      row[policy]=extract(r,params.people);
    } catch(error){
      row[policy]={error:error.message||'실행 오류'};
    }
  }
  return row;
}

// Inverse Student t at p=.975, expansion through df^-4. Used only for df >= 29.
export function interval(values) {
  if(values.length<30) return null;
  if(!values.every(Number.isFinite)) throw new Error('유한한 관측값이 필요합니다.');
  const n=values.length, df=n-1;
  const z=1.959963984540054;
  const t=z+(z**3+z)/(4*df)+(5*z**5+16*z**3+3*z)/(96*df**2)
    +(3*z**7+19*z**5+17*z**3-15*z)/(384*df**3)
    +(79*z**9+776*z**7+1482*z**5-1920*z**3-945*z)/(92160*df**4);
  const mean=values.reduce((a,x)=>a+x,0)/n;
  const variance=values.reduce((a,x)=>a+(x-mean)**2,0)/df;
  return {mean,ci:t*Math.sqrt(variance/n)};
}
export function summarize(rows) {
  const seen=new Set(),invalid=[], accepted=[];
  for(const row of rows){
    if(seen.has(row.seed)) throw new Error('시드 중복');
    seen.add(row.seed);
    let valid=true;
    for(const policy of policies){
      if(!row[policy] || row[policy].error){
        invalid.push({seed:row.seed,policy,reason:row[policy]?.error||'결과 누락'});
        valid=false;
      }
    }
    if(valid) accepted.push(row);
  }
  const stats={};
  for(const metric of Object.keys(measures)){
    stats[metric]={};
    for(const key of [...policies,...comparisons]){
      const values=accepted.map(row=>{
        const x=row[key[0]][metric], y=key.length===2 ? row[key[1]][metric] : 0;
        return Number.isFinite(x)&&Number.isFinite(y) ? x-y : null;
      });
      stats[metric][key]=values.every(Number.isFinite) ? interval(values) : null;
    }
  }
  const curves={};
  if(accepted.length>=30){
    const bins=Math.max(...accepted.flatMap(row=>policies.map(k=>row[k].arrivals.length)));
    for(const key of policies){
      let count=0;
      curves[key]=Array.from({length:bins},(_,i)=>{
        for(const row of accepted) count+=row[key].arrivals[i]||0;
        return count/accepted.length;
      });
    }
  }
  return {stats,curves,valid:accepted.length,invalid};
}
export const percent=x=>Number((100*x).toFixed(2));
export function signed(value) {
  return value.toLocaleString('ko-KR',{minimumFractionDigits:2,maximumFractionDigits:2}).replace('-','−');
}
export const formatResult=x=>x?signed(x.mean)+' ± '+signed(x.ci):'—';
