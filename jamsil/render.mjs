import {vehicle} from "../street/draw.mjs";
import {toScreen} from "../street/scene.mjs";
import {inView,lightState} from "./model.mjs";

const palette={water:"#14394f",park:"#163934",building:"#223544",pitch:"#23534b",stadium:"#305054"};
const gold="#ffd16b", mint="#54e2c5", blue="#86c9ff", violet="#c6b0ff";
const colors={r:"#ff6865",u:"#ffc862",y:"#ffc862",g:"#50e99d",s:"#50e99d"};
const rank={trunk:3,primary:3,secondary:2,tertiary:1,service:-1};
const roadStyle=[["#33434f",.4],["#4a5b6d",.55],["#5c7183",.9],["#71889b",1.3],["#879fb3",1.7]];
const footColor="#26363f", caseColor="#0c1820", stoppedColor="#ff9d85";
const grade=l=>rank[l.kind]??0;
const roadColor=(l,k)=>k<.75?roadStyle[grade(l)+1][0]:l.kind==="service"?"#3f505e":"#566b7e";
const roadWidth=(l,k)=>Math.max(l.width+.06,roadStyle[grade(l)+1][1]/k);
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
function strokes(g,lanes,width,color,line=l=>l.points) {
  const groups=new Map();
  for(const l of lanes) {
    const w=width(l),c=color(l),key=c+w;
    if(!groups.has(key)) groups.set(key,{w,c,lines:[]});
    groups.get(key).lines.push(line(l));
  }
  for(const {w,c,lines} of groups.values()) for(let i=0;i<lines.length;i+=400) {
    g.beginPath(); for(const p of lines.slice(i,i+400)) path(g,p);
    g.lineWidth=w; g.strokeStyle=c; g.stroke();
  }
}
const streets=new WeakMap();
function layout(data) {
  if(streets.has(data.lanes)) return streets.get(data.lanes);
  const first=new Map(), last=new Map();
  for(const l of data.lanes) if(l.type==="road") {
    if(!(first.get(l.edge)?.index<=l.index)) first.set(l.edge,l);
    if(!(last.get(l.edge)?.index>l.index)) last.set(l.edge,l);
  }
  const opposite=id=>id.startsWith("-")?id.slice(1):"-"+id;
  const centre=[...last.values()].filter(l=>grade(l)>0 && first.has(opposite(l.edge)));
  const signalled=new Set(Object.values(data.lights??{}).flatMap(c=>c.links.map(([i])=>data.lanes[i])));
  const stops=[...signalled].filter(l=>l.type==="road" && l.points.length>1).map(l=>{
    const [x,y]=l.points.at(-1),[ax,ay]=l.points.at(-2),t=Math.atan2(y-ay,x-ax),h=l.width/2;
    return {points:[[x-Math.sin(t)*h,y+Math.cos(t)*h],[x+Math.sin(t)*h,y-Math.cos(t)*h]]};
  });
  const above=data.lanes.filter(l=>l.level>0 && (l.type==="road" || l.type==="internal" && !l.foot));
  const result={first,centre,stops,above};
  streets.set(data.lanes,result);
  return result;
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
  const {first,centre,stops}=layout(data);
  const visible=data.lanes.filter(l=>inView(l,c) && (k>.3 || l.type==="road" || l.type==="service"));
  const roads=visible.filter(l=>l.type==="road" || l.type==="service").sort((a,b)=>grade(a)-grade(b));
  const turns=visible.filter(l=>l.type==="internal" && !l.foot);
  const near=data.junctions.filter(j=>inView(j,c));
  if(k>.6) strokes(g,visible.filter(l=>l.type==="sidewalk"),l=>Math.max(l.width,.8/k),()=>footColor);
  const levels=[...new Set([0,...roads.map(l=>l.level??0)])].sort((a,b)=>a-b);
  for(const level of levels) {
    const group=roads.filter(l=>(l.level??0)===level);
    g.lineCap="butt";
    strokes(g,group,l=>roadWidth(l,k)+(level>0?3:1.4)/k,()=>caseColor);
    g.lineCap="round";
    for(const j of near) if((j.level??0)===level && (!j.foot || k>.6)) {
      g.beginPath(); path(g,j.points); g.fillStyle=j.foot?footColor:roadStyle[k<.75?1:2][0]; g.fill();
    }
    const inner=turns.filter(l=>(l.level??0)===level);
    strokes(g,inner,l=>l.width+.7,l=>roadColor(l,k));
    strokes(g,group,l=>roadWidth(l,k),l=>roadColor(l,k));
    g.lineCap="butt";
    if(k>.65) {
      g.setLineDash([3,4]);
      strokes(g,group.filter(l=>l.type==="road" && first.get(l.edge)!==l),()=>Math.max(.11,.62/k),()=>"#d5e0e6b0",l=>offset(l.points,-l.width/2));
      g.setLineDash([]);
      strokes(g,centre.filter(l=>(l.level??0)===level && inView(l,c)),()=>Math.max(.16,.8/k),()=>"#d8ab3f",l=>offset(l.points,l.width/2));
    }
    if(layers.travel) strokes(g,group.filter(l=>first.get(l.edge)===l && data.traversed.has(l.edge)),
      ()=>Math.max(.5,.8/k),l=>routeColors[data.traversed.get(l.edge)]+(k<.3?"80":"b0"));
  }
  if(k>1.5) strokes(g,stops.filter(l=>inView(l,c)),()=>Math.max(.4,1/k),()=>"#dce6ec");
  if(k>.65) {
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
  return roads.filter(l=>l.type==="service" || first.get(l.edge)===l);
}

export function drawMap(g,c,data,layers) {
  const roads=surface(g,c,data,layers);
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
    if(item.name.includes("(연등)") || (c.k<.75 && item.id!=="126") || !onMap(c,item.x,item.y)) continue;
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
      if(c.k>5 && pos.x>50 && pos.x<c.w-170) label(g,pos.x+62,pos.y,"TOPIS 등록점",gold);
    }
  }
  drawNames(g,c,roads,used);
}

function drawNames(g,c,roads,used) {
  const named=new Map();
  for(const l of roads) {
    if(!l.name) continue;
    if(!named.has(l.name)) named.set(l.name,{length:0,rank:-1,lanes:[]});
    const s=named.get(l.name);
    s.length+=l.length; s.rank=Math.max(s.rank,grade(l)); s.lanes.push(l);
  }
  let shown=0;
  for(const [name,s] of [...named].sort(([,a],[,b])=>b.rank-a.rank || b.length-a.length)) {
    if(shown>=20) break;
    if(s.length*c.k<[300,260,220,160,120][s.rank+1] || (c.k<.75 && s.rank<1)) continue;
    const pose=namePose(c,s.lanes,name,used);
    if(!pose) continue;
    g.save(); g.translate(pose.x,pose.y); g.rotate(pose.angle);
    label(g,0,0,name,s.rank>1?"#eef4f7":"#b9c8d1",false); g.restore();
    used.push(pose.box); shown++;
  }
}

function namePose(c,lanes,name,used) {
  for(const l of lanes.sort((a,b)=>b.length-a.length).slice(0,12)) for(const share of [.5,.3,.7,.15,.85]) {
    let left=share*l.points.slice(1).reduce((n,p,i)=>n+Math.hypot(p[0]-l.points[i][0],p[1]-l.points[i][1]),0), i=1;
    for(;i<l.points.length-1;i++) {
      const d=Math.hypot(l.points[i][0]-l.points[i-1][0],l.points[i][1]-l.points[i-1][1]);
      if(d>=left) break;
      left-=d;
    }
    const [ax,ay]=l.points[i-1],[bx,by]=l.points[i],f=Math.min(1,left/(Math.hypot(bx-ax,by-ay)||1));
    const p=toScreen(c,ax+f*(bx-ax),ay+f*(by-ay));
    if(p.x<45||p.y<28||p.x>c.w-45||p.y>c.h-28) continue;
    let angle=Math.atan2(ay-by,bx-ax);
    if(Math.abs(angle)>Math.PI/2) angle+=Math.PI;
    const half=name.length*6+4, w=Math.abs(Math.cos(angle))*half+8, h=Math.abs(Math.sin(angle))*half+9;
    if(used.some(([x,y,uw,uh=11])=>Math.abs(x-p.x)<uw+w && Math.abs(y-p.y)<uh+h)) continue;
    return {...p,angle,box:[p.x,p.y,w,h]};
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
      const [[ax,ay],[x,y]]=l.type==="crossing"?[l.points[1],l.points[0]]:l.points.slice(-2);
      if(!onMap(c,x,y)) continue;
      const angle=Math.atan2(y-ay,x-ax);
      const color=colors[state[index]?.toLowerCase()];
      if(!color) continue;
      const size=Math.max(.52,1.15/c.k);
      const pos=-(1+n*size*2.6);
      const px=x-pos*Math.cos(angle),py=y-pos*Math.sin(angle);
      disk(g,px,py,size*1.33,"#0b151d"); disk(g,px,py,size,color);
      if(state[index]==="g" && l.type==="road") disk(g,px,py,size*.5,"#0b151d");
      if(c.k>5 && l.type==="road" && l.length>10) {
        g.save(); g.translate(x-8*Math.cos(angle),y-8*Math.sin(angle)); g.rotate(angle);
        const turn=dir==="s"?0:"lLt".includes(dir)?1:-1;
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
  const {above}=layout(scene), covers=k>.3?[...new Set(above.map(l=>l.level))].sort((a,b)=>a-b):[];
  const cover=upTo=>{
    while(covers.length && covers[0]<=upTo) {
      const level=covers.shift();
      g.save(); g.globalCompositeOperation="destination-out"; g.globalAlpha=1;
      strokes(g,above.filter(l=>l.level===level && inView(l,c)),l=>roadWidth(l,k),()=>"#000");
      g.restore();
    }
  };
  for(const p of [...frame.cars].sort((a,b)=>(a.level??0)-(b.level??0))) {
    if(!onMap(c,p.x,p.y,k*3)) continue;
    cover(p.level??0);
    g.globalAlpha=(p.fade??1)*(p.level<0?.45:1);
    const stopped=p.speed<.1 && p.kind!=="taxi";
    if(k<.75) {
      const taxi=p.kind==="taxi",r=taxi?2.4:k<.3?.8:1.18;
      if(layers.travel) disk(g,p.x,p.y,(r+(k<.3 && !taxi?.35:.62))/k,"#0b1822cd");
      disk(g,p.x,p.y,r/k,taxi?gold:stopped?stoppedColor:layers.travel?"#f1f8ff":"#b4d2ecbb");
    } else if (layers.travel && k<2.15) {
      g.save(); g.translate(p.x,p.y); g.rotate(p.angle);
      g.fillStyle=p.kind==="taxi"?gold:stopped?stoppedColor:"#f1f8ff";
      g.fillRect(-2.3,-.9,4.6,1.8); g.restore();
    } else vehicle(g,p,k);
  }
  g.globalAlpha=1;
  if(layers.people) for(const p of frame.people) if(onMap(c,p.x,p.y)) {
    const radius=Math.max(.25,1.25/k);
    disk(g,p.x,p.y,radius,"#0f202b");
    disk(g,p.x,p.y,radius*.8,p.waiting?"#ff90b4":mint);
  }
  g.restore();
}
