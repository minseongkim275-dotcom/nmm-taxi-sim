import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {createGeometry} from "../street/geometry.mjs";
import {personAt, pedestriansAt, countPedestrianOverlaps} from "../street/pedestrians.mjs";
import {drawFrame} from "../street/draw.mjs";

const replay = policy => JSON.parse(readFileSync(new URL(`../street/replay-${policy}.json`, import.meta.url)));
const live = replay("live"), geo = createGeometry(live.lanes);
const distance = (a,b) => Math.hypot(a.x-b.x, a.y-b.y);

function checkSpacing(people) {
  for (const [i,p] of people.entries()) for (let j=0; j<i; j++) {
    const q = people[j];
    const gap = distance(p,q);
    if (!(gap >= 0.50)) assert.fail(`${p.id} and ${q.id} are ${gap}m apart`);
  }
}

test("simultaneous releases remain distinct, deterministic and traceable to unmodified FCD", () => {
  const at = t => pedestriansAt(live, geo, t);
  const first = at(542);
  checkSpacing(first);
  for (const t of [542.001, 542.125, 542.375, 542.5, 553.125, 558, 566.125]) {
    const people = at(t);
    checkSpacing(people);
    const observed = live.persons.flatMap(({id,track}) => {
      const p = personAt(track,t);
      return p ? [[id,p.x,p.y,p.crossing]] : [];
    });
    assert.deepEqual(people.map(p=>[p.id,p.rawX,p.rawY,p.crossing]),observed);
  }
  assert.deepEqual(at(542),first);
  for (const id of ["p70_0","p71_0"]) {
    const p = first.find(p=>p.id===id);
    assert.deepEqual([p.rawX,p.rawY],[-316.21,85.82]);
    assert.ok(distance(p,at(542.001).find(q=>q.id===id))<0.02);
  }
});

test("a south-bound passenger keeps their crossing flag and joins the south queue only at the stop", () => {
  const passenger = t => pedestriansAt(live,geo,t).find(p=>p.id==="p35_0");
  const crossing = passenger(558);
  assert.equal(crossing.crossing,1);
  assert.equal(crossing.waiting,false);
  assert.equal(passenger(637).waiting,false);
  assert.equal(passenger(637.5).waiting,true);
  assert.deepEqual(passenger(637.5),passenger(688));
  assert.equal(passenger(688.01),undefined);
});

test("both rows at the north stop stay fixed while a walker passes on the sidewalk", () => {
  const clip = replay("C"), geometry = createGeometry(clip.lanes);
  const walk = geometry.pose(43,110);
  const lateral = p => (p.y-walk.y)*Math.cos(walk.angle)-(p.x-walk.x)*Math.sin(walk.angle);
  let previous;
  for (let t=696.5; t<=699.5; t+=0.125) {
    const people = pedestriansAt(clip,geometry,t);
    checkSpacing(people);
    const queue = ["p65_0","p48_2"].map(id=>people.find(p=>p.id===id));
    const moving = people.find(p=>p.id==="p70_2");
    assert.ok(queue.every(p=>p.waiting) && !moving.waiting);
    assert.ok(lateral(queue[0]) <= 2 && lateral(moving) >= -2);
    assert.ok(lateral(queue[1])-lateral(moving) >= 0.5);
    if (previous) assert.deepEqual(queue,previous);
    previous = queue;
  }
});

test("two opposite paths pass on different sides instead of swapping places at the midpoint", () => {
  const clip={persons:[
    {id:"a",track:[[0,-1,0,0],[1,1,0,0]]},
    {id:"b",track:[[0,1,0,0],[1,-1,0,0]]},
  ]};
  let previous;
  for (let i=0; i<=100; i++) {
    const people=pedestriansAt(clip,null,i/100);
    checkSpacing(people);
    if (previous) assert.ok(distance(people[0],previous)<0.1,"walker jumped through the other person");
    previous=people[0];
  }
});

test("the live counter includes each overlapping pair once and permits touching", () => {
  assert.equal(countPedestrianOverlaps([{x:0,y:0},{x:0,y:0.5},{x:0,y:0.3}]),2);
});

test("several parties sharing a stationary spawn spread locally instead of forming a long line", () => {
  const clip={persons:Array.from({length:12},(_,i)=>({id:"p"+i,track:[[0,0,0,0],[1,0,0,0]]}))};
  const people=pedestriansAt(clip,null,0);
  assert.equal(people.length,12);
  checkSpacing(people);
  assert.ok(people.every(p=>Math.hypot(p.x,p.y)<1.5));
  assert.deepEqual(pedestriansAt(clip,null,0.75),people);
});

test("the painted pedestrian outline fits inside the audited 0.5m diameter even when zoomed", () => {
  const radii = [];
  const g = {save(){},restore(){},translate(){},scale(){},beginPath(){},fill(){},
    arc(x,y,r){ if (x===3 && y===4) radii.push(r); }};
  const frame = {cars:[],overlaps:[],people:[{x:3,y:4}],signals:[{},{},{color:"G"}]};
  for (const k of [1,5,20]) {
    const start = radii.length;
    drawFrame(g,{k,w:100,h:100,x:3,y:4},null,null,frame);
    assert.ok(radii.length>start && Math.max(...radii)<=0.25);
  }
});
