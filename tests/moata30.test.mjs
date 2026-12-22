import test from "node:test";
import assert from "node:assert/strict";
import {gzipSync} from "node:zlib";
import {
  assertNetwork, assignment, clock, closestTrip, curbFields, distanceMeters,
  fit, indexRoads, rankLimit, readJSON, screen, statistics, zoomAt
} from "../moata30/view.mjs";

const camera={x:0,y:0,w:200,h:120,k:1};
const calls=[
  {id:"t0",zone:"A",requested:1800,pickup:2100,destination:[20,15]},
  {id:"t1",zone:"B",requested:1930,pickup:2410,destination:[44,5]},
  {id:"t2",zone:"A",requested:2200,pickup:2380,destination:[100,20]}
];

test("a plan must reference the exact network in the viewer",()=>{
  const roads={net_sha256:"a".repeat(64)};
  assert.doesNotThrow(()=>assertNetwork(roads,{...roads}));
  assert.throws(()=>assertNetwork(roads,{net_sha256:"b".repeat(64)}),/도로망/);
  assert.throws(()=>assertNetwork({},{}),/도로망/);
});

test("use the exported destination radius and identify each matched road",()=>{
  assert.equal(distanceMeters({...calls[0],distance_m:24.8},[0,0]),24.8);
  assert.equal(distanceMeters(calls[0],[0,0]),25);
  const curb={street:"올림픽로",offset_m:12.34,edge:"-123#1"};
  assert.deepEqual(curbFields(curb),["올림픽로","12.34 m","-123#1"]);
  assert.equal(curbFields({...curb,street:" "})[0],"이름 없는 도로");
});

test("SUMO north is up and fitting retains the full route including its bends",()=>{
  const path=[[-500,100],[0,2800],[2500,100]];
  const view=fit(360,240,path,25);
  for(const point of path) {
    const [x,y]=screen(view,point);
    assert.ok(x>=24.99 && x<=335.01 && y>=24.99 && y<=215.01);
  }
  assert.ok(screen(view,path[1])[1] < screen(view,path[0])[1]);
  const single=fit(700,300,[[100,200]],40,250);
  assert.deepEqual(screen(single,[100,200]),[350,150]);
  assert.ok(Number.isFinite(single.k) && single.k>0);
});

test("wheel zoom preserves the hovered point even at scale limits",()=>{
  for(const factor of [.000001,1.6,1e6]) {
    const zoomed=zoomAt(camera,50,45,factor);
    const [x,y]=screen(zoomed,[-50,15]);
    assert.ok(Math.abs(x-50)<1e-6 && Math.abs(y-45)<1e-6);
    assert.ok(zoomed.k>0 && zoomed.k<=5);
  }
});

test("roads spanning tiles are returned once, including those crossing from outside",()=>{
  const roads=[
    [1,-300,0,300,0],
    [2,200,200,10,10,250,250],
    [3,0,40,25,10],
    [1,-25,70,-5,100],
    [1,5000,2000,5200,2100],
  ];
  const visible=indexRoads(roads,50);
  const full=visible(camera);
  assert.deepEqual(full[1],[roads[0]]);
  assert.deepEqual(full[2],[roads[1]]);
  assert.deepEqual(full[3],[roads[2]]);
  assert.deepEqual(visible(camera),full);
  const pan=visible({...camera,x:5100,y:2050});
  assert.deepEqual(pan[1],[roads[4]]);
  assert.equal(pan[2].length+pan[3].length,0);
});

test("60km overview culls minor roads, zooming reveals both lower tiers",()=>{
  const roads=[1,2,3].map(r=>[r,0,0,30,50]);
  const query=indexRoads(roads);
  for(const [k,rank] of [[.01,1],[.07,2],[1,3]]) {
    const view={...camera,w:800,h:600,k};
    assert.equal(rankLimit(view),rank);
    assert.equal(query(view).flat().length,rank);
  }
  assert.throws(()=>indexRoads([[1,0,1,2]]),/도로/);
});

test("switch policies by assignment ID, not list position, and derive planned counts only",()=>{
  const changed=[{...calls[1],zone:"C",pickup:2290},calls[2],calls[0]];
  assert.equal(assignment(changed,"t1").zone,"C");
  assert.equal(assignment(changed,"absent"),changed[0]);
  assert.deepEqual(statistics(changed),{counts:{A:2,B:0,C:1},meanSeconds:280});
  assert.deepEqual(statistics([]),{counts:{A:0,B:0,C:0},meanSeconds:null});
  assert.equal(clock(1800),"00:30:00");
  assert.equal(clock(10800),"03:00:00");
});

test("destination picking uses a screen-space radius and returns the nearest plan",()=>{
  assert.equal(closestTrip(calls,camera,122,45),calls[0]);
  assert.equal(closestTrip(calls,{...camera,k:2},187,50),calls[1]);
  assert.equal(closestTrip(calls,camera,0,0),null);
});

test("reads gzip files and transparently decompressed HTTP responses",async()=>{
  const data={id:"A",name:"잠실"}, raw=JSON.stringify(data);
  assert.deepEqual(await readJSON(new Response(gzipSync(raw))),data);
  assert.deepEqual(await readJSON(new Response(raw)),data);
  await assert.rejects(readJSON(new Response("",{status:404})),/404/);
});
