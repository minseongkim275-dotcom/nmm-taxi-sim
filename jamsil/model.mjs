import {createGeometry, sampleIndex} from "../street/geometry.mjs";
import {pedestriansAt} from "../street/pedestrians.mjs";

export function lightState(controller,t) {
  const period=controller.phases.reduce((n,[d])=>n+d,0);
  let left=((t-controller.offset)%period+period)%period;
  for(const [duration,state] of controller.phases) {
    if(left<duration) return state;
    left-=duration;
  }
}

const STROLL=1.4;
export function walkToSlot(track) {
  const result=[track[0]];
  for(let i=1;i<track.length;i++) {
    const a=result.at(-1),b=track[i],d=Math.hypot(b[1]-a[1],b[2]-a[2]);
    if(d<=2.5*(b[0]-a[0])) {result.push(b);continue;}
    let last=i;
    while(last+1<track.length && track[last+1][1]===b[1] && track[last+1][2]===b[2]) last++;
    const arrival=Math.min(track[last][0],a[0]+d/STROLL);
    result.push([arrival,...b.slice(1)]);
    if(track[last][0]>arrival) result.push(track[last]);
    i=last;
  }
  return result;
}

export function joinReplay(atlas,clip) {
  if(!clip.version || atlas.version!==clip.version) throw Error("도로망과 재생 파일의 버전이 다릅니다. 새로고침해 주세요.");
  const stops={};
  for(const [side,site] of Object.entries(clip.sites)) {
    const id=atlas.lanes.findIndex(l=>l.id===site.lane);
    if(id<0) throw Error("승차장에 연결된 차로를 찾을 수 없습니다.");
    stops[side]=[id,site.start,site.end];
  }
  const traversed=new Map(), priority={extra:1,base:2,taxi:3};
  for(const v of clip.vehicles) {
    const stream=v.kind==="taxi"?"taxi":v.id?.startsWith("d")?"extra":"base";
    let previous=-1;
    for(const sample of v.track) {
      const i=sample[1];
      if(i===previous) continue;
      previous=i;
      const {type,edge}=atlas.lanes[i];
      if(type==="road" && priority[stream]>(priority[traversed.get(edge)]??0)) {
        traversed.set(edge,stream);
      }
    }
  }
  const geometry=createGeometry(atlas.lanes.map(lane=>{
    const [a,b]=[lane.points[0],lane.points.at(-1)];
    const to=atlas.lanes[lane.next?.[0]]?.points;
    if(lane.points.some(p=>p[0]!==a[0] || p[1]!==a[1]) || !to) return lane;
    const angle=Math.atan2(to[1][1]-to[0][1],to[1][0]-to[0][0]);
    return {...lane,points:[[b[0]-.01*Math.cos(angle),b[1]-.01*Math.sin(angle)],b]};
  }),{glide:3});
  const persons=(clip.persons??[]).map(p=>({...p,track:walkToSlot(p.track)}));
  return {...atlas,...clip,persons,stops,geometry,traversed};
}

export function moving(scene,t) {
  const {geometry}=scene, cars=[];
  let taxis=0, stopped=0;
  for(const {id,kind,track} of scene.vehicles) {
    if(t<track[0][0] || t>track.at(-1)[0]) continue;
    const pose=geometry.vehicleAt(track,t);
    if(!pose) continue;
    const i=sampleIndex(track,t), a=track[i], b=track[i+1];
    const speed=b ? a[3]+(b[3]-a[3])*(t-a[0])/(b[0]-a[0]) : a[3];
    if(kind==="taxi") taxis++;
    if(speed<.1) stopped++;
    const born=track[0][0]>scene.start?t-track[0][0]:1, left=track.at(-1)[0]<scene.end?track.at(-1)[0]-t:1;
    cars.push({...pose,id,kind,speed,fade:Math.max(0,Math.min(1,born,left))});
  }
  const people=pedestriansAt(scene,geometry,t);
  return {cars,people,taxis,stopped,t};
}

export function viewport(w,h,x,y,width,height) {
  return {w,h,x,y,k:Math.min(w/width,h/height)};
}

export function viewAt(c,x,y,k) {
  const scale=Math.min(36,Math.max(.035,k));
  return {...c,k:scale,x:c.x+(x-c.w/2)*(1/c.k-1/scale),y:c.y-(y-c.h/2)*(1/c.k-1/scale)};
}

const bounds=new WeakMap();
export function inView(shape,c,margin=6) {
  if(!bounds.has(shape)) {
    let west=Infinity,east=-Infinity,north=-Infinity,south=Infinity;
    for(const [x,y] of shape.points) {
      west=Math.min(west,x); east=Math.max(east,x); north=Math.max(north,y); south=Math.min(south,y);
    }
    bounds.set(shape,[west,south,east,north]);
  }
  const [west,south,east,north]=bounds.get(shape);
  const w=c.w/(2*c.k)+margin,h=c.h/(2*c.k)+margin;
  return west<=c.x+w && east>=c.x-w && south<=c.y+h && north>=c.y-h;
}

// Show the largest absolute difference in vehicles, without treating missing counts as zero.
export function largestCountGap(rows) {
  let largest=null, delta=-1;
  for(const row of rows) {
    if(row.source!=="TOPIS" || !Number.isFinite(row.count) || !Number.isFinite(row.expected)) continue;
    const gap=Math.abs(row.count-row.expected);
    if(gap>delta) {delta=gap;largest=row;}
  }
  return largest;
}

// A new detector can be included in today's fit but has no prior replay.
// Only compare versions over the intersection of usable directions.
export function volumeSummary(rows) {
  const observed=rows.filter(r=>r.source==="TOPIS");
  const current=observed.filter(r=>Number.isFinite(r.expected) && Number.isFinite(r.count));
  const paired=current.filter(r=>Number.isFinite(r.baseline));
  const error=(data,field)=>data.length
    ? data.reduce((sum,r)=>sum+Math.abs(r[field]-r.expected),0)/data.length
    : null;
  return {
    stations:new Set(observed.map(r=>r.station)).size,directions:observed.length,
    valid:current.length,current:error(current,"count"),
    matched:paired.length,before:error(paired,"baseline"),after:error(paired,"count")
  };
}

export function gehSummary(rows) {
  const values=rows.filter(r=>r.source==="TOPIS" && Number.isFinite(r.expected) && Number.isFinite(r.count) && r.count+r.expected>0)
    .map(r=>Math.sqrt(24*(r.count-r.expected)**2/(r.count+r.expected)));
  return {valid:values.length,good:values.filter(v=>v<5).length,worst:values.length?Math.max(...values):null};
}

// Only the reference changes. Do not mix September observations into the replay.
export function septemberSummary(rows) {
  return volumeSummary(rows.filter(r=>Number.isFinite(r.holdout))
    .map(r=>({...r,expected:r.holdout/12})));
}

export function hourlySeries(row) {
  const series=[21,22,23].map(hour=>{
    const data=row?.source==="proxy"?null:row?.profile?.[hour];
    const values=data?.days>0 && Number.isFinite(data.mean)?data:null;
    return {hour,values};
  });
  const peak=Math.max(1,...series.map(r=>r.values?.mean??0));
  return series.map(r=>({...r,percent:100*(r.values?.mean??0)/peak}));
}
