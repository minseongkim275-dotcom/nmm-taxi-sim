import {findOverlaps, sampleIndex} from "./geometry.mjs";
import {pedestriansAt, countPedestrianOverlaps} from "./pedestrians.mjs";
export {personAt} from "./pedestrians.mjs";

export function signal(phases, t, index) {
  const period = phases.reduce((total, [duration]) => total+duration, 0);
  let elapsed = t % period, i = 0;
  while (elapsed >= phases[i][0]) elapsed -= phases[i++][0];
  const color = phases[i][1][index];
  let left = phases[i][0]-elapsed;
  for (let j=1; j<phases.length; j++) {
    const [seconds, state] = phases[(i+j)%phases.length];
    if (state[index] !== color) break;
    left += seconds;
  }
  return {color, left:Math.ceil(left)};
}

export function sceneAt(data, geometry, t) {
  const cars=[], people=pedestriansAt(data,geometry,t);
  let invalid=0, halted=0, taxis=0, totalSpeed=0;
  for (const {id,track,kind} of data.vehicles) {
    if (t<track[0][0] || t>track.at(-1)[0]) continue;
    const p=geometry.vehicleAt(track,t);
    if (!p) { invalid++; continue; }
    const i=sampleIndex(track,t), a=track[i], b=track[i+1];
    const speed=b ? a[3]+(b[3]-a[3])*(t-a[0])/(b[0]-a[0]) : a[3];
    cars.push({...p,id,kind,speed});
    totalSpeed+=speed;
    if (speed<0.1) halted++;
    if (kind==="taxi") taxis++;
  }
  const crossing=people.reduce((sum,p)=>sum+p.crossing,0);
  return {cars,people,invalid,taxis,halted,crossing,overlaps:findOverlaps(cars),
          pedestrianOverlaps:countPedestrianOverlaps(people),
          speed:3.6*totalSpeed/(cars.length||1),t,
          signals:[0,3,10].map(index=>signal(data.phases,t,index))};
}

export function cameraFor(key,w,h) {
  if (key==="people") {
    // The north stop spans 32 m. Focus on the queue entrance on narrow screens.
    const narrow=w<760;
    return {x:narrow?-148:-141,y:narrow?122.5:124,w,h,
      k:Math.min(32, w/(narrow?16:38), h/16)};
  }
  const [x,y,width,height]={
    main:[-88,124,247,98], curb:[-114,117,143,72],
    signal:[-17,135,110,76], full:[-26,146,1250,950],
  }[key];
  return {x,y,w,h,k:Math.min(w/width,h/height)};
}
export function toScreen(c,x,y) { return {x:(x-c.x)*c.k+c.w/2,y:(c.y-y)*c.k+c.h/2}; }
export function toWorld(c,x,y) { return {x:c.x+(x-c.w/2)/c.k,y:c.y-(y-c.h/2)/c.k}; }

// Events are recorded at the first request for a group, in dispatch order.
export function decisionAt(events, t) {
  if (!events?.length) return null;
  let lo=0,hi=events.length;
  while(lo<hi) {
    const mid=(lo+hi)>>1;
    if(events[mid].time<=t) lo=mid+1;
    else hi=mid;
  }
  return events[lo-1]??null;
}
