import test from "node:test";
import assert from "node:assert/strict";
import {joinReplay} from "../jamsil/model.mjs";
import {drawMap} from "../jamsil/render.mjs";

const lanes = ["main", "main", "-main", "side", "vacant", ":turn", "walk"].map((edge,i)=>({
  id:edge+"_"+i, edge, type:i===5?"internal":i===6?"sidewalk":"road",
  points:[[-15,i],[15,i]], width:3.2, index:0
}));
const car=(id,...indices)=>({
  id, kind:id.startsWith("t")?"taxi":"car", track:indices.map((lane,t)=>[t,lane,1,4])
});
const sample = [car("d1",0,0,1,5,2,3), car("c1",0,2), car("t1",1,5)];
const scene = vehicles=>joinReplay(
  {version:"1", lanes, land:[], junctions:[]}, {version:"1", sites:{}, vehicles}
);

test("passage is based on recorded roads and direction, regardless of lane count",()=>{
  const replay=scene([car("d1",0,1,1,5,3)]);
  assert.deepEqual(replay.traversed,new Map([["main","extra"],["side","extra"]]));
});

test("taxi and counter-based routes take precedence independently of the vehicle order",()=>{
  for(const vehicles of [sample,[...sample].reverse()]){
    assert.deepEqual(scene(vehicles).traversed,new Map([["main","taxi"],["-main","base"],["side","extra"]]));
  }
});

test("each clip has its own traversed roads even if the same atlas is reused",()=>{
  const first=scene(sample), second=scene([]);
  assert.equal(first.traversed?.size,3);
  assert.equal(second.traversed?.size,0);
});

// Collect line strokes in projected coordinates without a browser or a real map.
function strokes(replay,k,travel) {
  const drawn=[];
  const g={
    fillRect(){},save(){},restore(){},translate(){},scale(){},setLineDash(){},
    beginPath(){},moveTo(x,y){this.y=y;},lineTo(){},
    stroke(){drawn.push([this.y,this.strokeStyle]);}
  };
  drawMap(g,{x:0,y:0,k,w:640,h:480},replay,{travel});
  return drawn;
}

test("the optional 5-minute layer colors sampled directions at district and lane scale",()=>{
  const replay=scene(sample);
  for(const k of [.08,5]){
    const plain=strokes(replay,k,false);
    const extra=strokes(replay,k,true).filter(([y,color])=>!plain.some(([a,b])=>a===y && b===color));
    assert.deepEqual(extra.map(([y])=>y).sort(),[0,1,2,3]);
    assert.equal(new Set(extra.map(([,color])=>color)).size,3);
  }
});

test("road tint leaves a contrasting vehicle at the neighborhood scale without widening the body",async()=>{
  const {drawTraffic}=await import("../jamsil/render.mjs");
  const cars=[{id:"dlocal_9",x:1,y:2,angle:0,kind:"car"},{id:"t1",x:8,y:2,angle:0,kind:"taxi"}];
  const drawn=[];
  const g={clearRect(){},save(){},restore(){},translate(){},rotate(){},scale(){},beginPath(){},roundRect(){},fill(){},
    fillRect(x,y,w,h){drawn.push([this.fillStyle,w,h]);}};
  drawTraffic(g,{w:500,h:300,x:0,y:0,k:1.4},{},{cars},{travel:true});
  assert.deepEqual(drawn,[["#f1f8ff",4.6,1.8],["#ffd16b",4.6,1.8]]);
});

test("largest observed-site discrepancy excludes missing observations and the proxy",async()=>{
  const {largestCountGap}=await import("../jamsil/model.mjs");
  const sample=[
    {source:"TOPIS",count:null,expected:400},
    {source:"proxy",count:500,expected:null},
    {source:"TOPIS",count:90,expected:100},
    {source:"TOPIS",count:110,expected:188.01},
    {source:"TOPIS",count:18,expected:6}
  ];
  assert.equal(largestCountGap(sample),sample[3]);
  assert.equal(largestCountGap(sample.slice(0,2)),null);
});
