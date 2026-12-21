import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {cameraFor,toScreen} from "../street/scene.mjs";
import {drawBase, drawFrame} from "../street/draw.mjs";
import * as report from "../street/report.mjs";

test("a refresh changes cache keys for nested drawing modules as well as the entry script",()=>{
  const page=new URL("https://example.org/nmm-taxi-sim/street/?view=people");
  const html=readFileSync(new URL("../street/index.html",import.meta.url),"utf8");
  const entry=new URL(html.match(/<script type="module" src="([^"]+)"/)[1],page);
  const css=new URL(html.match(/<link rel="stylesheet" href="([^"]+)"/)[1],page);
  const {imports}=JSON.parse(html.match(/<script type="importmap">([^<]+)<\/script>/)[1]);
  const urls=new Map(Object.entries(imports).map(([key,val])=>[new URL(key,page).href,new URL(val,page)]));
  assert.ok(entry.searchParams.get("v"));
  assert.equal(css.search,entry.search);
  for(const name of ["scene","geometry","pedestrians","draw","report"]) {
    const original=new URL("./"+name+".mjs",entry);
    const resolved=urls.get(original.href)??original;
    assert.equal(resolved.pathname,original.pathname);
    assert.equal(resolved.search,entry.search);
  }
});

test("the pedestrian view frames the north queue at a readable scale on mobile and desktop",()=>{
  for (const [w,h] of [[340,400],[1024,505]]) {
    const c=cameraFor("people",w,h);
    assert.ok(c.k*0.5>=10);
    for (const [x,y] of [[-155.58,120.31],[-148.54,121.86],[-146.42,122.66]]) {
      const p=toScreen(c,x,y);
      assert.ok(p.x>8 && p.x<w-8 && p.y>52 && p.y<h-60);
    }
  }
});

test("close-up people have separate head and shoulder details within each existing footprint",()=>{
  const arcs=[];
  const g={save(){},restore(){},translate(){},scale(){},beginPath(){},fill(){},
    arc(x,y,r){ if(Math.abs(x-3)<0.3) arcs.push({x,y,r}); }};
  const frame={cars:[],overlaps:[],people:[{x:3,y:4,waiting:true}],signals:[{},{},{color:"G"}]};
  drawFrame(g,{w:340,h:400,x:3,y:4,k:24},null,null,frame);
  assert.ok(arcs.some(p=>p.y>4) && arcs.some(p=>p.y<4));
  assert.ok(arcs.every(p=>Math.hypot(p.x-3,p.y-4)+p.r<=0.25));
});

test("the downloadable and displayed spacing report follows the viewer revision on a subpath",()=>{
  const files=report.replayFiles("live", "?v=queue-2");
  const url=new URL(files.audit,"https://example.org/nmm-taxi-sim/street/?view=people");
  assert.equal(url.pathname,"/nmm-taxi-sim/street/audit-live.json");
  assert.equal(url.search,"?v=queue-2");
});

test("a stale report can still open the replay without claiming zero overlaps",()=>{
  assert.equal(report.spacingSummary({}),"");
  assert.match(report.spacingSummary({raw_pedestrian_overlap_pairs:1200,pedestrian_overlap_pairs:0}),/1,200.*0쌍/);
});

test("the boarding stripe stays on the taxi side of the curb",()=>{
  const stripes=[];
  const g={save(){},restore(){},translate(){},scale(){},rotate(){},fillRect(){},
    closePath(){},fill(){},setLineDash(){},beginPath(){this.points=[];},
    lineTo(x,y){this.points.push([x,y]);},
    stroke(){stripes.push({points:this.points,width:this.lineWidth});}};
  const data={lanes:[{type:"crossing",length:2},{type:"road",width:3.4,edge:"toW",index:1,
    points:[[0,0],[80,0]],length:80}],crossing:0,junction:[],stops:{N:[1,10,42]}};
  const geo={pose:(id,s)=>({x:s,y:0,angle:0})};
  const world={sports:[],woods:[],parks:[],fields:[],buildings:[],streets:[],paths:[]};
  drawBase(g,{x:1,y:0,k:1.21,w:1,h:1},data,geo,world);
  const edge=stripes.find(s=>s.points[0]?.[0]===10 && s.points[0][1]<0);
  assert.ok(edge && edge.points[0][1]-edge.width/2>=-1.7);
});
