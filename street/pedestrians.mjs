import {sampleIndex} from "./geometry.mjs";

// World metres, including the outline. The extra gap leaves the dots legible
// without inflating them into the adjacent row at low zoom.
export const PERSON_RADIUS = 0.25;
const SPACING = 2 * PERSON_RADIUS + 0.08;
const TARGET = SPACING + 0.005; // small margin to keep resolved pairs apart
const LOOKAHEAD = 0.01;

export function personAt(track, t) {
  if (t<track[0][0] || t>track.at(-1)[0]) return null;
  const i=sampleIndex(track,t), [start,x,y,crossing]=track[i], b=track[i+1];
  // SUMO instantaneously assigns waiting positions within a bus stop.
  // Do not draw high-speed travel between these discrete assignments.
  const f=b && Math.hypot(x-b[1],y-b[2])<=2.5*(b[0]-start) ? (t-start)/(b[0]-start) : 0;
  return {x:f ? x+(b[1]-x)*f : x, y:f ? y+(b[2]-y)*f : y, crossing};
}

// These straight stops run parallel to the sidewalk on the same SUMO edge.
// Its left normal points towards the kerb on both sides of the street.
const cache = new WeakMap();
function stopLayout(data, geometry) {
  if (cache.has(data)) return cache.get(data);
  const stops = [], waitingSince = new Map();
  for (const [lane, start, end] of Object.values(data.stops ?? {})) {
    const index = data.lanes.findIndex(l=>l.type==="sidewalk" && l.edge===data.lanes[lane].edge);
    if (index<0) continue;
    const {x,y,angle} = geometry.pose(index,(start+end)/2);
    const nx=-Math.sin(angle), ny=Math.cos(angle);
    const half=(end-start)/2, halfWidth=data.lanes[index].width/2;
    const along = (px,py) => Math.abs((px-x)*ny-(py-y)*nx);
    const across = (px,py) => (px-x)*nx+(py-y)*ny;
    // A waiting slot is the stationary tail of a track inside this stop.
    // A pause at a traffic light is not a boarding queue. Reserve the same
    // passage for the whole clip so arrivals don't shift everyone sideways.
    let inner = Infinity;
    for (const {track} of data.persons) {
      let i=track.length-1;
      const [,px,py] = track[i], offset = across(px,py);
      if (along(px,py)>half || offset<0 || offset>halfWidth+0.1) continue;
      while (i>0 && track[i-1][1]===px && track[i-1][2]===py) i--;
      if (i===track.length-1) continue;
      waitingSince.set(track,track[i][0]);
      inner = Math.min(inner,offset);
    }
    if (Number.isFinite(inner)) stops.push({nx,ny,along,across,half,halfWidth,inner});
  }
  const layout = {stops,waitingSince};
  cache.set(data,layout);
  return layout;
}

function makePassage(p, stops) {
  for (const stop of stops) {
    const {nx,ny,half,halfWidth,inner} = stop;
    const outside = Math.max(0,stop.along(p.x,p.y)-half);
    const offset = stop.across(p.x,p.y);
    if (outside>=6 || Math.abs(offset)>halfWidth+0.1) continue;
    // Bring queue discs fully onto the sidewalk. Walkers move parallel to
    // the queue, easing out of the reserved strip over six metres per end.
    const inset = PERSON_RADIUS+0.08;
    const reserved = halfWidth-inner+SPACING+0.06;
    const shift = p.waiting ? inset :
      Math.min(reserved,Math.max(0,offset+halfWidth-inset))*(1-outside/6);
    p.x -= nx*shift;
    p.y -= ny*shift;
    break;
  }
}

// Opposing walkers slide around one another. Radial separation alone would
// flip direction abruptly as soon as the two recorded centres exchanged sides.
function passOnSide(a,b,trackA,trackB,t) {
  const nextA=personAt(trackA,t+LOOKAHEAD), nextB=personAt(trackB,t+LOOKAHEAD);
  if (!nextA || !nextB) return false;
  const ax=nextA.x-a.rawX, ay=nextA.y-a.rawY;
  const bx=nextB.x-b.rawX, by=nextB.y-b.rawY;
  if (ax*bx+ay*by>=0) return false;
  const speed=Math.hypot(ax-bx,ay-by);
  const nx=(by-ay)/speed, ny=(ax-bx)/speed;
  const lateral=(a.x-b.x)*nx+(a.y-b.y)*ny;
  const along=(a.x-b.x)*ny-(a.y-b.y)*nx;
  const side=lateral < -1e-6 ? -1 : 1;
  const shift=(side*Math.sqrt(TARGET**2-along**2)-lateral)/2;
  a.x+=nx*shift; a.y+=ny*shift;
  b.x-=nx*shift; b.y-=ny*shift;
  return true;
}

// Break symmetry for a whole stationary group at once. Tiny offsets around
// the common centre let the distance solver work in two dimensions.
function seedCluster(people, {x,y}) {
  let index=0;
  for (const p of people) if (p.x===x && p.y===y) {
    const angle=index++*Math.PI*(3-Math.sqrt(5));
    p.x+=0.01*Math.cos(angle);
    p.y+=0.01*Math.sin(angle);
  }
}

// Solve only the current frame. Seeking, pausing and changing playback rate
// cannot accumulate drift. A coincident spawn uses the departing direction.
function separate(people, tracks, t) {
  for (let pass=0; pass<16; pass++) {
    let moved=false;
    for (let i=0; i<people.length; i++) for (let j=0; j<i; j++) {
      const a=people[i], b=people[j];
      let dx=a.x-b.x, dy=a.y-b.y;
      const squared=dx*dx+dy*dy;
      if (squared>=SPACING*SPACING) continue;
      moved=true;
      if (!pass && !a.waiting && !b.waiting && passOnSide(a,b,tracks[i],tracks[j],t)) continue;
      const distance=Math.sqrt(squared);
      if (!distance) {
        const nextA=personAt(tracks[i],t+LOOKAHEAD), nextB=personAt(tracks[j],t+LOOKAHEAD);
        dx=(nextA?.x ?? a.rawX)-(nextB?.x ?? b.rawX);
        dy=(nextA?.y ?? a.rawY)-(nextB?.y ?? b.rawY);
        if (!dx && !dy) { seedCluster(people,a); continue; }
      }
      const scale=(TARGET-distance)/(distance || Math.hypot(dx,dy));
      const share=a.waiting===b.waiting ? 0.5 : a.waiting ? 0 : 1;
      a.x+=dx*scale*share; a.y+=dy*scale*share;
      b.x-=dx*scale*(1-share); b.y-=dy*scale*(1-share);
    }
    if (!moved) break;
  }
}

export function pedestriansAt(data, geometry, t) {
  const {stops,waitingSince}=stopLayout(data,geometry);
  const people=[], tracks=[];
  for (const {id,track} of data.persons) {
    const raw=personAt(track,t);
    if (!raw) continue;
    const p={id,...raw,rawX:raw.x,rawY:raw.y,waiting:t>=(waitingSince.get(track) ?? Infinity)};
    if (!p.crossing) makePassage(p,stops);
    people.push(p);
    tracks.push(track);
  }
  separate(people,tracks,t);
  return people;
}

export function countPedestrianOverlaps(people) {
  let count=0;
  for (let i=0; i<people.length; i++) for (let j=0; j<i; j++) {
    const a=people[i], b=people[j];
    if ((a.x-b.x)**2+(a.y-b.y)**2 < (2*PERSON_RADIUS)**2-1e-9) count++;
  }
  return count;
}
