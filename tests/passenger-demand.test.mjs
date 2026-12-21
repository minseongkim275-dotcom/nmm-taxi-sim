import test from "node:test";
import assert from "node:assert/strict";
import {gzipSync} from "node:zlib";
import {loadDemand, limits, adjust, accepts} from "../street/demand.mjs";

const saved = {presets:[250,500,750]};
const local = {...saved,max:1000};
const clip = (people,policy="live")=>({people,policy,seed:7,vehicles:[{}],persons:[]});

test("direct input accepts exact local counts, static controls select only saved values",()=>{
  assert.deepEqual(limits(local),{min:1,max:1000,step:1,increment:50});
  assert.deepEqual(limits(saved),{min:250,max:750,step:250,increment:250});
  for(const n of [1,13,333,999,1000]) assert.ok(accepts(local,n) && !accepts(saved,n));
  for(const n of [NaN,0,-20,1001,2.5,"500",Infinity]) assert.equal(accepts(local,n),false);
  assert.equal(adjust(local,975,1),1000);
  assert.equal(adjust(local,30,-1),1);
  assert.equal(adjust(saved,500,-1),250);
  assert.equal(adjust(saved,500,1),750);
});

test("500 restores the policy's published clip and matching report",async()=>{
  const load=async url=>Response.json(url==="replay.json"?clip(500,"B"):{vehicles:1,ok:true});
  const a=await loadDemand("B",500,local,"?v=1",load);
  assert.equal(a.audit.ok,true);
  assert.equal(a.auditFile,"audit.json?v=1");
  assert.equal(a.clip.people,500);
});

test("preset switching reads a real gzip payload with the chosen policy and no stale audit",async()=>{
  const fetchPreset=async url=>{
    assert.equal(url,"demand/liveStress-750.json.gz?v=1");
    return new Response(gzipSync(JSON.stringify(clip(750,"liveStress"))));
  };
  const a=await loadDemand("liveStress",750,saved,"?v=1",fetchPreset);
  assert.equal(a.clip.people,750);
  assert.equal(a.audit,null);
  assert.equal(a.auditFile,null);
  const b=await loadDemand("A",250,local,"",async()=>Response.json(clip(250,"A")));
  assert.equal(b.clip.policy,"A");
});

test("custom counts request SUMO with the exact applied policy, independent of visible walkers",async()=>{
  const a=await loadDemand("C",623,local,"",async(url,init)=>{
    assert.equal(url,"demand/replay");
    assert.equal(init.method,"POST");
    assert.deepEqual(JSON.parse(init.body),{policy:"C",people:623});
    return Response.json(clip(623,"C"));
  });
  assert.equal(a.clip.people,623);
  assert.equal(a.clip.persons.length,0);
  assert.equal(a.audit,null);
});

test("bad counts, busy server and mismatched runs cannot replace the applied replay",async()=>{
  await assert.rejects(loadDemand("C",600,saved,"",()=>assert.fail("unexpected fetch")),RangeError);
  await assert.rejects(loadDemand("live",333,local,"",async()=>new Response("",{status:409})),/계산 중/);
  for(const bad of [clip(500),clip(333,"B"),{...clip(333),seed:3}]) {
    await assert.rejects(loadDemand("live",333,local,"",async()=>Response.json(bad)),/일치/);
  }
});
