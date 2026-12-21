import test from 'node:test';
import assert from 'node:assert/strict';
import {interval, planFor, summarize, extract, trials, formatResult} from '../lab/study.mjs';

const defaults = {people:3000, optin:0.1764, taxi_per_min_start:4, taxi_per_min_max:20, return_p:0.5};
test('a study changes one assumption at a time and always has at least 30 distinct seeds', () => {
  const plan = planFor(defaults,{start:7,count:30});
  assert.equal(plan.scenarios.length,3);
  assert.equal(plan.scenarios[0].params.optin,0.1764);
  assert.equal(plan.scenarios[1].params.optin,0.6);
  assert.equal(plan.scenarios[1].params.taxi_per_min_max,20);
  assert.equal(plan.scenarios[2].params.optin,0.1764);
  assert.equal(plan.scenarios[2].params.taxi_per_min_max,12);
  assert.equal(trials(plan).length,90);
  assert.equal(trials(plan).at(-1).seed,36);
  for(const cfg of [{count:29},{people:-1},{return_p:2},{optin:NaN},{taxi_per_min_max:1},{start:0},{count:34.5}])
    assert.throws(()=>planFor(defaults,cfg));
  const alternative=planFor(defaults,{optin:0.6,taxi_per_min_max:12});
  assert.notEqual(alternative.scenarios[1].params.optin,0.6);
  assert.notEqual(alternative.scenarios[2].params.taxi_per_min_max,12);
});
test('95% Student interval uses sample variance, df=29, no inference for insufficient data',()=>{
  const stats=interval(Array.from({length:30},(_,i)=>i+1));
  assert.equal(stats.mean,15.5);
  assert.ok(Math.abs(stats.ci - 2.045229642*Math.sqrt(77.5/30)) < 1e-6);
  assert.equal(interval(Array(29).fill(2)),null);
  assert.equal(interval(Array(30).fill(0)).ci,0);
  assert.throws(()=>interval(Array(30).fill(NaN)));
});
test('differences are paired. a failed policy excludes that seed from all comparisons',()=>{
  const rows = Array.from({length:31},(_,i)=>({seed:i+1,
    A:{exit_home_avg_min:20+i,arrivals:[0,2]},B:{exit_home_avg_min:19+i,arrivals:[1,1]},
    C:{exit_home_avg_min:15+i,arrivals:[2]}}));
  rows[30].B = {error:'미탑승 20명'};
  const {stats,valid,invalid,curves}=summarize(rows);
  assert.equal(valid,30);
  assert.deepEqual(invalid,[{seed:31,policy:'B',reason:'미탑승 20명'}]);
  assert.equal(stats.exit_home_avg_min.A.mean,34.5);
  assert.equal(stats.exit_home_avg_min.CA.mean,-5);
  assert.equal(stats.exit_home_avg_min.CA.ci,0);
  assert.deepEqual(curves.C,[2,2]);
  assert.deepEqual(curves.A,[0,2]);
  assert.throws(()=>summarize([...rows,rows[0]]));
  assert.equal(summarize(rows.slice(2)).stats.exit_home_avg_min.A,null);
});
test('arrival curve counts passengers, rounds arrivals up to the next 5-minute checkpoint',()=>{
  const r={metrics:{unboarded:0,party_missing_or_duplicated:0,taxi_double_assigned:0,people:3,exit_home_avg_min:5.1},
    groups:[{taxi:{t_depart:100},members:[{id:0,size:2},{id:1,size:1}],ride:{0:200,1:201}}]};
  assert.deepEqual(extract(r,3).arrivals,[0,2,1]);
  assert.match(extract(r,4).error,/인원/);
  r.metrics.unboarded=1;
  assert.match(extract(r,3).error,/미탑승/);
  r.metrics.taxi_double_assigned=1;
  assert.match(extract(r,3).error,/중복/);
});
test('presentation distinguishes absence of evidence from zero',()=>{
  assert.match(formatResult(null),/—/);
  assert.equal(formatResult({mean:-1.23,ci:0.1}), '−1.23 ± 0.10');
});
test('null departure and missing passengers fail, absence of pooling is not a zero detour observation',()=>{
  const r={metrics:{people:1,pooled_people_share:0,detour_avg_min:0,exit_home_avg_min:3},
    groups:[{taxi:{t_depart:null},members:[{id:0,size:1}],ride:{0:180}}]};
  assert.ok(extract(r,1).error);
  r.groups[0].taxi.t_depart=0;
  assert.equal(extract(r,1).detour_avg_min,null);
  r.groups[0].members[0].size=0;
  assert.ok(extract(r,1).error);
});
