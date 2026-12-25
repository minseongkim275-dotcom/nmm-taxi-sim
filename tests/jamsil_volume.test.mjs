import test from "node:test";
import assert from "node:assert/strict";
import * as model from "../jamsil/model.mjs";

const counter=(station,expected,count,baseline)=>({source:"TOPIS",station,expected,count,baseline});

test("five-minute errors are absolute differences before rounding, with no proxy or holdout",()=>{
  const rows=[
    {...counter("A",11.25,10,13),holdout:2000},
    counter("A",9.25,10,6),
    {...counter("proxy",4000,0,2),source:"proxy"}
  ];
  assert.deepEqual(model.volumeSummary?.(rows),{
    stations:1,directions:2,valid:2,current:1,matched:2,before:2.5,after:1
  });
});

test("the old and current averages use exactly the same directions in a paired comparison",()=>{
  const rows=[counter("A",100,95,110),counter("B",70,0,null),counter("C",70,null,60)];
  assert.deepEqual(model.volumeSummary?.(rows),{
    stations:3,directions:3,valid:2,current:37.5,matched:1,before:10,after:5
  });
});

test("missing observations, counts or previous replays are never treated as zero",()=>{
  const rows=[counter("A",null,30,10),counter("A",60,NaN,0)];
  assert.deepEqual(model.volumeSummary?.(rows),{
    stations:1,directions:2,valid:0,current:null,matched:0,before:null,after:null
  });
  assert.deepEqual(model.volumeSummary?.([counter("A",15,15,null)]),{
    stations:1,directions:1,valid:1,current:0,matched:0,before:null,after:null
  });
});

test("hourly profile preserves the 21–23 sequence, sample sizes and hourly scale",()=>{
  const a={mean:360,p10:210,p50:350,p90:500,days:8};
  const b={mean:180,p10:110,p50:150,p90:240,days:5};
  const row={source:"TOPIS",profile:{21:a,22:b,23:{days:0,mean:88}},holdout:1200};
  assert.deepEqual(model.hourlySeries?.(row),[
    {hour:21,values:a,percent:100},
    {hour:22,values:b,percent:50},
    {hour:23,values:null,percent:0}
  ]);
});

test("no hourly observation is manufactured for a proxy or absent profile",()=>{
  for(const row of [{source:"proxy",profile:{22:{mean:50,days:8}}},{source:"TOPIS",target:42}]){
    const data=model.hourlySeries?.(row);
    assert.deepEqual(data?.map(item=>item.values),[null,null,null]);
  }
});

test("a direction without a 22:00 observation only shows available adjacent hours",()=>{
  const sample={mean:17,days:4};
  const missing={source:"missing",count:90,expected:null,profile:{21:sample,22:{mean:null,days:0}}};
  assert.deepEqual(model.hourlySeries(missing).map(r=>r.values),[sample,null,null]);
  assert.equal(model.volumeSummary([missing]).directions,0);
});

test("September is a separate hourly reference for the same five-minute replay",()=>{
  const first={...counter("A",99,12,8),holdout:120};
  const rows=[first,{...counter("B",10,16,30),holdout:null},
    {...counter("C",10,12,null),holdout:240},{...first,source:"proxy",count:900}];
  const september=model.septemberSummary(rows);
  assert.equal(september.valid,2);
  assert.equal(september.current,5);
  assert.equal(september.matched,1);
  assert.equal(september.before,2);
  assert.equal(september.after,2);
  assert.equal(first.expected,99);
});

test("GEH uses hourly volumes and skips proxies and missing counts",()=>{
  const rows=[counter("A",100,100,null),counter("B",150,120,null),counter("C",90,null,null),
    {...counter("D",10,500,null),source:"proxy"}];
  const {valid,good,worst}=model.gehSummary(rows);
  assert.deepEqual([valid,good],[2,1]);
  assert.ok(Math.abs(worst-Math.sqrt(2*(1440-1800)**2/(1440+1800)))<1e-9);
});
