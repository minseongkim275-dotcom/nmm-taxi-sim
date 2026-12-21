import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {sceneAt, signal, personAt, cameraFor, toWorld, toScreen} from "../street/scene.mjs";
import {createGeometry} from "../street/geometry.mjs";

const data = JSON.parse(readFileSync(new URL("../street/replay.json", import.meta.url)));
test("crossing releases after the clearance interval and reports time until actual change", () => {
  assert.deepEqual(signal(data.phases, 548, 10), {color:"G", left:18});
  assert.deepEqual(signal(data.phases, 553, 3), {color:"G", left:39});
  assert.deepEqual(signal(data.phases, 566, 10), {color:"r", left:102});
});
test("FCD stop slot assignment is not interpolated into an invented walk", () => {
  const walk = [[3,1,4,0],[3.5,1.5,4,1],[4,9,5,0]];
  assert.equal(personAt(walk, 3.25).x, 1.25);
  assert.equal(personAt(walk, 3.75).x, 1.5);
  assert.equal(personAt(walk, 4).x, 9);
  assert.equal(personAt(walk, 4.01), null);
});
test("geometry, vehicles, walks and crossing use the same SUMO clock", () => {
  const frame = sceneAt(data, createGeometry(data.lanes), 558);
  assert.ok(frame.cars.length > 50);
  const observed=data.persons.flatMap(p=>p.track.filter(sample=>sample[0]===558));
  assert.ok(observed.some(sample=>sample[3]));
  assert.equal(frame.people.length,observed.length);
  assert.equal(frame.crossing,observed.filter(sample=>sample[3]).length);
  assert.equal(frame.overlaps.length,0);
  assert.equal(frame.invalid,0);
  assert.ok(frame.cars.every(c=>Number.isFinite(c.speed)));
});
test("screen coordinates round trip across small and large camera views", () => {
  for(const [w,h] of [[340,420],[1120,590]]) for(const key of ["main","curb","signal","full"]) {
    const c=cameraFor(key,w,h);
    const {x,y}=toScreen(c,-27,131);
    const p=toWorld(c,x,y);
    assert.ok(Math.abs(p.x+27)<1e-6&&Math.abs(p.y-131)<1e-6);
  }
});

test("decision playback never shows a future booking and respects simultaneous groups",async()=>{
  const {decisionAt}=await import("../street/scene.mjs");
  const events=[{time:19,group:1},{time:21,group:2},{time:21,group:3},{time:23,group:4}];
  assert.equal(decisionAt(events,18),null);
  assert.equal(decisionAt(events,20.999).group,1);
  assert.equal(decisionAt(events,21).group,3);
  assert.equal(decisionAt(events,99).group,4);
  assert.equal(decisionAt(undefined,500),null);
});

test("both C+ clips expose replayable real sensor decisions and valid rankings",()=>{
  for(const name of ["live","liveStress"]){
    const replay=JSON.parse(readFileSync(new URL("../street/replay-"+name+".json",import.meta.url)));
    assert.ok(replay.decisions.length>1);
    assert.ok(replay.decisions.some(x=>x.N.waiters>0 && x.N.approach_s>0));
    assert.deepEqual(new Set(replay.decisions.map(x=>x.side)),new Set(["N","S"]));
    for(const [i,d] of replay.decisions.entries()){
      assert.ok(d.time<=replay.end && (!i || d.time>=replay.decisions[i-1].time));
      assert.equal(d[d.side].score_s,Math.min(d.N.score_s,d.S.score_s));
    }
  }
});
