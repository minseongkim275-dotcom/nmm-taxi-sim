import { readFile, writeFile } from "node:fs/promises";
import { deepStrictEqual, equal, ok } from "node:assert/strict";
import { auditStreet } from "./audit-street.mjs";

const root=new URL("../street/",import.meta.url);
const load=async name=>JSON.parse(await readFile(new URL(name+".json",root),"utf8"));
const results=await load("results");
const update=process.argv.includes("--write");
let poses=0, walkers=0, bad=0;
for(const policy of Object.keys(results.runs)) {
  const suffix=policy==="B"?"":"-"+policy;
  const clip=await load("replay"+suffix);
  equal(clip.policy,policy);
  equal(clip.people,results.people);
  equal(clip.step,results.assumptions.step_s);
  ok(results.runs[policy].some(row=>row.seed===clip.seed && row.valid));
  for(const vehicle of clip.vehicles) {
    const {track}=vehicle;
    for(let i=1;i<track.length;i++) {
      equal(track[i][0]-track[i-1][0],clip.step);
      const a=track[i-1][1], b=track[i][1];
      ok(a===b||clip.lanes[a].next.includes(b),"Disconnected lane jump for "+vehicle.id);
    }
  }
  const stats=auditStreet(clip);
  if(update) await writeFile(new URL("audit"+suffix+".json",root),JSON.stringify(stats,null,2)+"\n");
  else deepStrictEqual(stats,await load("audit"+suffix),"Outdated geometry check for "+policy);
  if(!stats.ok) bad++;
  poses+=stats.active_poses; walkers+=stats.pedestrian_poses;
  console.log(policy,stats.frames,"frames",stats.active_poses,"vehicle poses",
    "pedestrian pairs (raw/display)",stats.raw_pedestrian_overlap_pairs+"/"+stats.pedestrian_overlap_pairs,
    "vehicle-pedestrian (raw/display)",stats.vehicle_pedestrian_overlaps+"/"+stats.display_vehicle_pedestrian_overlaps,
    "max adjustment",stats.max_pedestrian_adjustment_m,"m",stats.ok?"ok":"FAIL");
}
console.log(poses,"vehicle poses,",walkers,"pedestrian poses");
if(bad) process.exitCode=1;
