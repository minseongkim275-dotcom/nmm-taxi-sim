import {vehicle} from "../street/draw.mjs";
import {toScreen} from "../street/scene.mjs";
import {inView,lightState} from "./model.mjs";

const palette={water:"#14394f",park:"#163934",building:"#223544",pitch:"#23534b",stadium:"#305054"};
const gold="#ffd16b", mint="#54e2c5", blue="#86c9ff", violet="#c6b0ff";
const colors={r:"#ff6865",u:"#ffc862",y:"#ffc862",g:"#50e99d",s:"#50e99d"};
const routeColors={base:"#66c2ff",extra:"#b093ff",taxi:gold};

function world(g,c) {
  g.save(); g.translate(c.w/2,c.h/2); g.scale(c.k,-c.k); g.translate(-c.x,-c.y);
}
function path(g,points) {
  g.moveTo(...points[0]);
  for(let i=1;i<points.length;i++) g.lineTo(...points[i]);
}
function stroke(g,points,width,color) {
  g.beginPath(); path(g,points); g.lineWidth=width; g.strokeStyle=color; g.stroke();
}
function disk(g,x,y,r,color) {
  g.beginPath(); g.arc(x,y,r,0,2*Math.PI); g.fillStyle=color; g.fill();
}
function label(g,x,y,name,color,background=true) {
  g.font='600 12px -apple-system, "Apple SD Gothic Neo", sans-serif';
  g.textAlign="center"; g.textBaseline="middle";
  const w=g.measureText(name).width+16;
  if(background) {
    g.fillStyle="#081821ed"; g.beginPath(); g.roundRect(x-w/2,y-11,w,22,6); g.fill();
    g.lineWidth=1; g.strokeStyle=color+"55"; g.stroke();
  } else {
    g.lineWidth=3; g.strokeStyle="#13232e"; g.strokeText(name,x,y);
  }
  g.fillStyle=color; g.fillText(name,x,y);
  return w;
}
function onMap(c,x,y,d=0) {
  return Math.abs(c.x-x)*c.k<c.w/2+d && Math.abs(c.y-y)*c.k<c.h/2+d;
}
function offset(points,d) {
  return points.map(([x,y],i)=>{
    const a=points[i-1]??points[i],b=points[i+1]??points[i];
    const t=Math.atan2(b[1]-a[1],b[0]-a[0]);
    return [x-Math.sin(t)*d,y+Math.cos(t)*d];
  });
}
function surface(g,c,data,layers) {
  const k=c.k;
  g.fillStyle="#11232e"; g.fillRect(0,0,c.w,c.h);
  world(g,c);
  for(const shape of data.land) {
    if(!inView(shape,c)) continue;
    g.beginPath(); path(g,shape.points);
    for(const hole of shape.holes??[]) path(g,hole);
    g.fillStyle=palette[shape.kind]; g.fill("evenodd");
    if(k>.6) {
      g.strokeStyle=shape.kind==="building"?"#304454":"#38595e";
      g.lineWidth=.75/k; g.stroke();
    }
  }
  g.lineCap="round"; g.lineJoin="round";
  const visible=data.lanes.filter(l=>l.type!=="internal" && inView(l,c));
  const roads=visible.filter(l=>l.type==="road");
  const sidewalks=visible.filter(l=>l.type==="sidewalk");
  if(k>.3) for(const l of sidewalks) stroke(g,l.points,Math.max(l.width,1/k),"#45525a");
  for(const l of roads) stroke(g,l.points,Math.max(l.width+.7,1.35/k),"#556575");
  const asphalt="#344453";
  for(const j of data.junctions) if(inView(j,c)) {
    g.beginPath(); path(g,j.points); g.fillStyle=asphalt; g.fill();
  }
  for(const l of roads) stroke(g,l.points,Math.max(l.width+.06,.9/k),asphalt);
  if(layers.travel) {
    // Colour the whole directional segment, not individual lane changes.
    // Dim the tint up close so markings and live vehicle positions remain legible.
    const alpha=k<.3?"a0":k<.75?"7a":"49";
    for(const l of roads) {
      const stream=data.traversed.get(l.edge);
      if(stream) stroke(g,l.points,Math.max(l.width,1.45/k),routeColors[stream]+alpha);
    }
  }
  if(k>.65) {
    g.lineCap="butt"; g.setLineDash([3,4]);
    for(const l of roads) if(l.index) stroke(g,offset(l.points,-l.width/2),Math.max(.11,.62/k),"#a5b6bf88");
    g.setLineDash([]);
    for(const l of visible) if(l.type==="crossing") {
      g.setLineDash([.6,.55]); stroke(g,l.points,Math.min(5,l.width),"#bfcaca99"); g.setLineDash([]);
    }
  }
  if(layers.paths) {
    g.setLineDash([2.8,1.7]);
    for(const l of data.paths) if(inView(l,c)) {
      stroke(g,l.points,Math.max(1.1/k,.35),l.kind==="crossing"?"#aef8dd":"#54e2c58c");
    }
    g.setLineDash([]);
  }
  for(const [id,a,b] of Object.values(data.stops)) {
    const p=data.geometry.pose(id,a),q=data.geometry.pose(id,b);
    stroke(g,[[p.x,p.y],[q.x,q.y]],Math.max(3.2,3/k),"#ffc75869");
    g.setLineDash([1,.5]); stroke(g,offset([[p.x,p.y],[q.x,q.y]],-1.54),.26,gold); g.setLineDash([]);
  }
  g.restore();
  // Sparse street names use the projected centre-line, avoiding repeated text.
  const named=new Set();
  for(const l of roads.sort((a,b)=>b.length-a.length)) {
    if(!l.name || named.has(l.name) || l.length*k<125 || l.length<40 || k>9 || named.size>10) continue;
    const a=l.points[0],b=l.points.at(-1);
    const p=toScreen(c,(a[0]+b[0])/2,(a[1]+b[1])/2);
    if(p.x<45||p.y<28||p.x>c.w-45||p.y>c.h-28) continue;
    let angle=Math.atan2(a[1]-b[1],b[0]-a[0]);
    if(Math.abs(angle)>Math.PI/2) angle+=Math.PI;
    named.add(l.name);
    g.save(); g.translate(p.x,p.y); g.rotate(angle); label(g,0,0,l.name,"#9eb2bd",false); g.restore();
  }
}

export function drawMap(g,c,data,layers) {
  surface(g,c,data,layers);
  const used=[];
  function pin(x,y,title,color,above=true,force=false,spacing=23) {
    if(!onMap(c,x,y,0)) return;
    const p=toScreen(c,x,y);
    g.font='600 12px -apple-system, "Apple SD Gothic Neo", sans-serif';
    const half=8+g.measureText(title).width/2;
    const cy=p.y+(above?-spacing:spacing);
    disk(g,p.x,p.y,4.7,"#0c1a24"); disk(g,p.x,p.y,3,color);
    if(p.x-half<4 || p.x+half>c.w-4 || cy<14 || cy>c.h-25) return;
    if(!force && used.some(([a,b,w])=>Math.abs(a-p.x)<half+w && Math.abs(cy-b)<26)) return;
    const w=label(g,p.x,cy,title,color);
    used.push([p.x,cy,w/2]);
  }
  if(c.k>.45) for(const [side,[id,a,b]] of Object.entries(data.stops)) {
    const p=data.geometry.pose(id,(a+b)/2);
    pin(p.x,p.y,side==="N"?"북측 · S-17":"남측 · S-50",gold,side==="N",true,Math.max(29,6*c.k));
  }
  if(layers.detectors) for(const row of data.detectors) {
    if(row.direction==="inbound" && (row.source!=="proxy" || c.k>.45)) {
      const name=row.name.split("(")[0];
      pin(row.x,row.y,row.source==="proxy"?"올림픽로 · 추정":row.station+" "+name,blue,!["D-44","D-39"].includes(row.station));
    }
  }
  if(layers.signals) for(const item of data.official) {
    if((c.k<.75 && item.id!=="126") || !onMap(c,item.x,item.y)) continue;
    pin(item.x,item.y,item.name,violet);
  }
  if(layers.access) for(const p of data.features) {
    if(p.kind==="crossing" || !onMap(c,p.x,p.y)) continue;
    if(p.kind==="gate" && c.k>.2) pin(p.x,p.y,p.name||"출입구",mint);
    if(p.kind==="entrance" && c.k>1.6) {
      const name=(p.name||"역 출입구").replace("아시아공원지하보도 (종합운동장역 연결) ","지하보도 ").replace("종합운동장역 ","");
      pin(p.x,p.y,name,"#c4dbe9",p.y>data.official.find(j=>j.id==="126").y);
    }
    if(p.kind==="taxi" && c.k>.65 && !["S-17","S-50"].includes(p.id)) pin(p.x,p.y,p.id+" 승차장",gold);
    if(p.kind==="taxi" && c.k>2.5 && ["S-17","S-50"].includes(p.id)) {
      const pos=toScreen(c,p.x,p.y);
      g.strokeStyle=gold; g.lineWidth=2; g.beginPath(); g.arc(pos.x,pos.y,5,0,2*Math.PI); g.stroke();
      if(c.k>5 && pos.x>50 && pos.x<c.w-50) label(g,pos.x,pos.y+(p.id==="S-17"?-20:20),"TOPIS 등록점",gold);
    }
  }

}

function drawSignals(g,c,scene,t) {
  if(c.k<.55) return;
  for(const controller of Object.values(scene.lights)) {
    const state=lightState(controller,t), offsets=new Map();
    for(const [i,index,dir] of controller.links) {
      const l=scene.lanes[i];
      if(l.type!=="road" && l.type!=="crossing") continue;
      const n=offsets.get(i)??0;
      offsets.set(i,n+1);
      const [x,y]=l.points.at(l.type==="crossing"?0:-1);
      if(!onMap(c,x,y)) continue;
      const [ax,ay]=l.points.at(-2);
      const angle=Math.atan2(y-ay,x-ax);
      const color=colors[state[index]?.toLowerCase()];
      if(!color) continue;
      const size=Math.max(.52,1.15/c.k);
      const pos=1+n*size*2.6;
      const px=x-pos*Math.cos(angle),py=y-pos*Math.sin(angle);
      disk(g,px,py,size*1.33,"#0b151d"); disk(g,px,py,size,color);
      if(c.k>5 && l.type==="road") {
        g.save(); g.translate(x-8*Math.cos(angle),y-8*Math.sin(angle)); g.rotate(angle);
        const turn=dir==="s"?0:dir==="l"||dir==="L"?1:-1;
        stroke(g,[[-2,0],[0,0],[1.6,turn*.85]],.19,"#becbd6");
        g.rotate(turn*.49); stroke(g,[[1.1,.5],[1.8,0],[1.1,-.5]],.19,"#becbd6"); g.restore();
      }
    }
  }
}

export function drawTraffic(g,c,scene,frame,layers) {
  g.clearRect(0,0,c.w,c.h); world(g,c);
  if(layers.signals) drawSignals(g,c,scene,frame.t);
  const k=c.k;
  for(const p of frame.cars) {
    if(!onMap(c,p.x,p.y,k*3)) continue;
    if(k<.75) {
      const taxi=p.kind==="taxi";
      if(layers.travel) disk(g,p.x,p.y,(taxi?3.1:1.8)/k,"#0b1822cd");
      disk(g,p.x,p.y,(taxi?2.4:1.18)/k,taxi?gold:layers.travel?"#f1f8ff":"#b4d2ecbb");
    } else if (layers.travel && k<2.15) {
      // Keep the physical footprint at street scale. Pale paint stays legible over the route tint.
      g.save(); g.translate(p.x,p.y); g.rotate(p.angle);
      g.fillStyle=p.kind==="taxi"?gold:"#f1f8ff";
      g.fillRect(-2.3,-.9,4.6,1.8); g.restore();
    } else vehicle(g,p,k);
  }
  if(layers.people) for(const p of frame.people) if(onMap(c,p.x,p.y)) {
    const radius=Math.max(.25,1.25/k);
    disk(g,p.x,p.y,radius,"#0f202b");
    disk(g,p.x,p.y,radius*.8,p.waiting?"#ff90b4":mint);
  }
  g.restore();
}
