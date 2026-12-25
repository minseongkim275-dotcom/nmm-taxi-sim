import test from "node:test";
import assert from "node:assert/strict";
import {lightState, joinReplay, viewport, inView, moving, viewAt, walkToSlot} from "../jamsil/model.mjs";

test("phase offsets use the district clock and each movement's link index",()=>{
  const controller = {offset:5, phases:[[30,"rG"],[10,"Gr"]]};
  assert.equal(lightState(controller,0),"Gr");
  assert.equal(lightState(controller,5),"rG");
  assert.equal(lightState(controller,75)[1],"r");
});

test("lane indices and stop intervals require the exact network",()=>{
  const data={version:"1",sites:{N:{lane:"a",start:2,end:4}},vehicles:[],persons:[]};
  assert.throws(()=>joinReplay({version:"2"},data),/도로망/);
  const joined=joinReplay({version:"1",lanes:[{id:"a",points:[[0,0],[8,0]]}]},data);
  assert.deepEqual(joined.stops.N,[0,2,4]);
});

test("follow links through a bend and never interpolate a gap between roads",()=>{
  const lanes=[
    {id:"a",edge:"e1",type:"road",points:[[0,0],[10,0]],next:[1]},
    {id:"i",edge:"e2",type:"internal",points:[[10,0],[10,5]],next:[2]},
    {id:"b",edge:"e3",type:"road",points:[[10,5],[10,15]]},
    {id:"u",edge:"e4",type:"road",points:[[12,0],[12,10]]}
  ];
  const vehicle=lane=>({id:"c"+lane,kind:"car",track:[[1,0,9,5],[2,lane,1,5]]});
  const scene=joinReplay({version:"1",lanes},{version:"1",persons:[],vehicles:[vehicle(2),vehicle(3)],sites:{}});
  const frame=moving(scene,1.5);
  assert.equal(frame.cars.length,1);
  assert.equal(frame.cars[0].id,"c2");
  assert.equal(frame.cars[0].lane,1);
});

test("a crossing polyline stays visible when both endpoints are outside the viewport",()=>{
  const view = viewport(120,100,0,0,60,50);
  assert.equal(view.k,2);
  const shape={points:[[-100,0],[100,0]]};
  assert.ok(inView(shape,view));
  assert.ok(!inView(shape,{...view,y:200}));
  const fixed=viewAt(view,100,25,4);
  assert.equal(fixed.x+(100-60)/fixed.k,20);
  assert.equal(fixed.y+(50-25)/fixed.k,12.5);
});

test("a passenger walks to the assigned waiting slot instead of jumping",()=>{
  const track=[[0,0,0,0],[.5,.6,0,0],[1,14.6,0,0],[40,14.6,0,0]];
  const walked=walkToSlot(track);
  for(let i=1;i<walked.length;i++) {
    const [a,b]=[walked[i-1],walked[i]];
    assert.ok(b[0]>a[0] && Math.hypot(b[1]-a[1],b[2]-a[2])<=1.5*(b[0]-a[0]));
  }
  assert.deepEqual(walked.at(-1),track.at(-1));
  assert.deepEqual(walkToSlot(track.slice(0,2)),track.slice(0,2));
});

test("cars that start or finish inside the clip fade instead of popping",()=>{
  const lanes=[{id:"a",edge:"a",type:"road",index:0,points:[[0,0],[100,0]]}];
  const track=[[3,0,10,5],[6,0,25,5]];
  const scene=joinReplay({version:"1",lanes},{version:"1",start:0,end:10,persons:[],sites:{},vehicles:[{id:"c1",kind:"car",track}]});
  assert.deepEqual([3,3.5,4.5,5.75].map(t=>moving(scene,t).cars[0].fade),[0,.5,1,.25]);
});
