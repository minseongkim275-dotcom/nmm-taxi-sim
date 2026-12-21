import {toScreen} from "./scene.mjs";
import {PERSON_RADIUS} from "./pedestrians.mjs";

const palette={r:"#ff756c",G:"#4aefae",y:"#ffbf44"};
const gold="#ffca45";
const carPaint=["#a8c4de","#cad5e1","#869fbe","#709cc4","#dce6ee","#91a7be"];
function poly(g,points,color,width=0,dash=[]) {
  g.beginPath();
  for(const [x,y] of points) g.lineTo(x,y);
  if(width) {
    g.strokeStyle=color; g.lineWidth=width;
    g.setLineDash(dash); g.stroke(); g.setLineDash([]);
  } else {
    g.closePath(); g.fillStyle=color; g.fill();
  }
}
function local(g,p,draw) {
  g.save(); g.translate(p.x,p.y); g.rotate(p.angle); draw(); g.restore();
}
function box(g,x,y,w,h,r,color) {
  g.fillStyle=color; g.beginPath(); g.roundRect(x,y,w,h,r); g.fill();
}
function dot(g,x,y,r,color) {
  g.fillStyle=color; g.beginPath(); g.arc(x,y,r,0,Math.PI*2); g.fill();
}
function transform(g,c) {
  g.translate(c.w/2,c.h/2); g.scale(c.k,-c.k); g.translate(-c.x,-c.y);
}
function parallel(points,d) {
  return points.map(([x,y],i)=>{
    const [a,b]=points[Math.max(i-1,0)], [u,v]=points[Math.min(i+1,points.length-1)];
    const ratio=d/Math.hypot(u-a,v-b);
    return [x-(v-b)*ratio,y+(u-a)*ratio];
  });
}
// Reuse bounds when the camera follows a car. Most of the context buildings
// are outside the viewport and never need a Canvas path at street scale.
const bounds = new WeakMap();
function visible(shape,c) {
  let box=bounds.get(shape);
  if(!box) {
    let left=Infinity,right=-Infinity,top=-Infinity,bottom=Infinity;
    for(const [x,y] of shape) {
      left=Math.min(left,x); right=Math.max(right,x);
      bottom=Math.min(bottom,y); top=Math.max(top,y);
    }
    box={left,right,top,bottom};
    bounds.set(shape,box);
  }
  const w=c.w/(2*c.k)+3,h=c.h/(2*c.k)+3;
  return box.left<=c.x+w && box.right>=c.x-w && box.bottom<=c.y+h && box.top>=c.y-h;
}
function paintContext(g,map,c) {
  for (const [layer,color] of [["sports","#192f34"],["woods","#183a37"],["parks","#1c413c"],
    ["fields","#254d44"],["buildings","#283a4a"]]) {
    for(const shape of map[layer]) {
      if (!visible(shape,c)) continue;
      poly(g,shape,color);
      if (layer==="buildings" || layer==="fields") {
        poly(g,[...shape,shape[0]],layer==="buildings"?"#364a58":"#437065",0.45);
      }
    }
  }
  for(const path of map.streets) if(visible(path,c)) poly(g,path,"#2b3a49",4);
  if (c.k>1.2) for(const path of map.paths) if(visible(path,c)) poly(g,path,"#48615e66",0.85);
}
function roadMarks(g,lane,id,geometry,k) {
  const ew="EW".includes(lane.edge.at(-1));
  const inner=lane.index===(ew?3:2);
  if(inner) {
    poly(g,parallel(lane.points,1.52),"#d3a64c",0.15);
  } else {
    poly(g,parallel(lane.points,1.7),"#c3d3e28a",0.14,[3.0,4.35]);
  }
  if(lane.index===1) poly(g,parallel(lane.points,-1.63),"#d4dde4b0",0.17);
  if (lane.edge.startsWith("from")) {
    local(g,geometry.pose(id,lane.length-0.65),()=>{
      g.fillStyle="#e1e7ec"; g.fillRect(-0.44,-1.7,0.44,3.4);
    });
  }
  if(k<1.25) return;
  for(let s=lane.length-16;s>0;s-=69) {
    local(g,geometry.pose(id,s),()=>{
      poly(g,[[-2.2,-0.13],[0.55,-0.13],[0.32,-0.65],[2.1,0],[0.32,0.65],
              [0.55,0.13],[-2.2,0.13]],"#e4f0ff98");
    });
  }
}
function text(g,str,x,y,color,size=12,weight=600) {
  g.textAlign="center"; g.textBaseline="middle";
  g.font=weight+" "+size+'px -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo",sans-serif';
  g.fillStyle=color; g.fillText(str,x,y);
}
function marker(g,c,point,name,color,dy) {
  const {x,y}=toScreen(c,point.x,point.y);
  const y2=y+dy;
  if(y2<14 || y2>c.h-17 || x<41 || x>c.w-41) return;
  poly(g,[[x,y],[x,y2]], color,1.25);
  dot(g,x,y,2.6,color);
  box(g,x-41,y2-12,82,24,7,"#0a1424ef");
  text(g,name,x,y2+0.5,color,12);
}

export function drawBase(g,c,data,geometry,map) {
  g.fillStyle="#172835"; g.fillRect(0,0,c.w,c.h);
  g.save();
  transform(g,c); g.lineJoin="round";
  paintContext(g,map,c);
  const lanes=data.lanes;
  for (const lane of lanes) {
    if (lane.type==="sidewalk") {
      poly(g,lane.points,"#172531",lane.width+0.8);
      poly(g,lane.points,"#516368",lane.width);
    }
    if (lane.type==="walkingarea") poly(g,lane.points,"#516368");
  }
  for(const lane of lanes) if (lane.type==="road") {
    poly(g,lane.points,"#394958",lane.width+0.48);
  }
  poly(g,data.junction,"#394958");
  for(const [i,lane] of lanes.entries()) {
    if (lane.type==="road") roadMarks(g,lane,i,geometry,c.k);
    if (lane.type==="internal" && lane.index>0 && c.k>1.6) {
      poly(g,parallel(lane.points,-1.7),"#e0eaf13a",0.15,[0.9,1.55]);
    }
  }
  const zebra=lanes[data.crossing];
  local(g,geometry.pose(data.crossing,0),()=>{
    g.fillStyle="#262f3d"; g.fillRect(0,-3,zebra.length,6);
    g.fillStyle="#d5e1e5";
    for(let s=0.3;s<zebra.length-0.5;s+=1.36) g.fillRect(s,-2.86,0.7,5.72);
  });
  for(const [lane,a,b] of Object.values(data.stops)) {
    const pts=Array.from({length:b-a+1},(_,i)=>{
      const {x,y}=geometry.pose(lane,a+i); return [x,y];
    });
    poly(g,pts,"#ffd25d28",3.26);
    const stripe=0.34;
    poly(g,parallel(pts,-(lanes[lane].width-stripe)/2),gold,stripe);
    poly(g,parallel(pts,1.56),gold,0.18,[1,0.8]);
  }
  g.restore();
  if(c.k>1.2) {
    for (const [side,[id,a,b]] of Object.entries(data.stops)) {
      const p=geometry.pose(id,(a+b)/2), dir=side==="N"?1:-1;
      marker(g,c,{x:p.x,y:p.y+dir*6.2},side==="N"?"N  북측 승차":"S  남측 승차",gold,-dir*29);
    }
    if (c.k>2.5) {
      const label=toScreen(c,-174,83);
      text(g,"올림픽로",label.x,label.y,"#9bb5bc",12,600);
      const road=toScreen(c,10,99);
      text(g,"백제고분로",road.x,road.y,"#9bb5bc",12,600);
    }
  }
  const probe=toScreen(c,0,0);
  if (probe.x>0 && probe.x<c.w && probe.y>0 && probe.y<c.h) {
    const dx=probe.x>c.w-101?-66:66;
    const edge=probe.x+dx-Math.sign(dx)*40;
    poly(g,[[probe.x,probe.y],[edge,probe.y]],"#b9d9ff",1.3);
    dot(g,probe.x,probe.y,3,"#b9d9ff");
    box(g,probe.x+dx-41,probe.y-12,82,24,7,"#0a1424ef");
    text(g,"D-44 검지기",probe.x+dx,probe.y,"#b9d9ff",12);
  }
  if(c.k<=1.2) {
    for(const [x,y,label] of [[-289,284,"잠실종합운동장"],[-297,-83,"아시아공원"],[257,175,"올림픽로"],[130,-166,"백제고분로"]]){
      const pt=toScreen(c,x,y);
      if(pt.x>44 && pt.y>20 && pt.x<c.w-44 && pt.y<c.h-20) text(g,label,pt.x,pt.y,"#91acae",12);
    }
  }
  if(c.k>1.95 && c.k<6) {
    const p=toScreen(c,-113,169);
    text(g,"잠실종합운동장",p.x,p.y,"#789e99",13,600);
  }
}

export function vehicle(g,p,k) {
  const taxi=p.kind==="taxi";
  const paint=taxi?gold:carPaint[(p.id.charCodeAt(1)+Number(p.id.slice(-1)))%carPaint.length];
  // All paint, including lights, stays inside the tested 4.6 × 1.8 m rectangle.
  local(g,p,()=>{
    if (k<1.2) {
      g.fillStyle=paint; g.fillRect(-2.3,-0.9,4.6,1.8); return;
    }
    box(g,-2.30,-0.90,4.6,1.8,0.39,"#101c27");
    box(g,-2.20,-0.82,4.40,1.64,0.34,paint);
    if (k<2.15) return;
    poly(g,[[-1.35,-0.57],[-1.34,0.57],[0.77,0.67],[1.35,0.53],[1.35,-0.53],[0.77,-0.67]],"#233644");
    box(g,-0.96,-0.54,1.55,1.08,0.1,paint);
    if(taxi) box(g,-0.38,-0.39,0.38,0.78,0.04,"#fff6d4");
    for(const y of [-0.67,0.33]) {
      g.fillStyle="#fafdfb"; g.fillRect(1.88,y,0.21,0.34);
      g.fillStyle=p.speed<0.1?"#ff504c":"#b64e56"; g.fillRect(-2.16,y,0.25,0.34);
    }
  });
}

export function drawFrame(g,c,data,geo,frame,follow) {
  g.save(); transform(g,c);
  const collided=new Set(frame.overlaps.flat());
  frame.cars.forEach((car,i)=>{
    if(Math.abs(car.x-c.x)>c.w/(2*c.k)+4 || Math.abs(car.y-c.y)>c.h/(2*c.k)+4) return;
    if(car.id===follow || collided.has(i)) {
      g.strokeStyle=collided.has(i)?"#ff443b":"#fff9dc";
      g.lineWidth=1.8/c.k; g.beginPath(); g.arc(car.x,car.y,3,0,2*Math.PI); g.stroke();
    }
    vehicle(g,car,c.k);
  });
  for(const p of frame.people) {
    if(Math.abs(p.x-c.x)>c.w/(2*c.k)+1 || Math.abs(p.y-c.y)>c.h/(2*c.k)+1) continue;
    const outlined=c.k>=5;
    if(outlined) dot(g,p.x,p.y,PERSON_RADIUS,"#0b2832");
    dot(g,p.x,p.y,PERSON_RADIUS*(outlined?0.84:1),p.waiting?"#ffc2f0":"#5dffd3");
    if(c.k>=18) {
      // Head and shoulders stay within the same audited half-metre disc.
      dot(g,p.x,p.y+0.084,0.067,"#102534");
      g.beginPath(); g.arc(p.x,p.y-0.105,0.115,0,Math.PI); g.fill();
    }
  }
  g.restore();
  if(c.k>=1.5) {
    for (const [idx,[x,y]] of [[0,[-39,112.9]],[0,[5,152]],[1,[-36,159]],[1,[1,112.7]]]) {
      const p=toScreen(c,x,y), color=palette[frame.signals[idx].color];
      dot(g,p.x,p.y,6.6,"#0d1a27"); dot(g,p.x,p.y,4.2,color);
    }
    const signal=frame.signals[2],walk=signal.color==="G";
    const p=toScreen(c,-42,152.5);
    if(p.x<35 || p.x>c.w-35 || p.y<13 || p.y>c.h-13) return;
    box(g,p.x-32,p.y-11,64,22,7,"#09111ef2");
    text(g,(walk?"보행 ":"대기 ")+signal.left+"초",p.x,p.y+0.5,palette[signal.color],11);
  }
}
