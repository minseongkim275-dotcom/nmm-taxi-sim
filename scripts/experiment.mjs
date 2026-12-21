import {readFile,mkdir,writeFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import {availableParallelism} from 'node:os';
import {Worker} from 'node:worker_threads';
import {parseArgs} from 'node:util';
import '../params/registry.js';
import {planFor,summarize,formatResult,limits} from '../lab/study.mjs';
import {execute,inputHashes} from '../lab/pool.mjs';
import {csv,report} from '../lab/report.mjs';

const {values}=parseArgs({options:Object.fromEntries(
  [...Object.keys(limits),'out','workers'].map(name=>[name,{type:'string'}]))});
const {out='reports',workers=String(Math.max(1,Math.min(4,availableParallelism()-1))),...args}=values;
const concurrency=Number(workers);
if(!Number.isInteger(concurrency)||concurrency<1||concurrency>16) throw new Error('workers must be 1-16');
const plan=planFor(NmmParams.defaults, Object.fromEntries(Object.entries(args).map(([k,v])=>[k,Number(v)])));
const study=await execute(plan,await inputHashes(readFile),{
  workers:concurrency,createWorker:path=>new Worker(path),
  progress:(n,total)=>{if(n%10===0||n===total) console.log(n*3+'/'+total*3);}
});
await mkdir(out,{recursive:true});
for(const [name,data] of [['study.json',JSON.stringify(study)],['runs.csv',csv(study)],['report.html',report(study)]]){
  await writeFile(resolve(out,name),data);
}
for(const [i,rows] of study.rows.entries()){
  const s=summarize(rows);
  console.log(plan.scenarios[i].label, '유효 시드',s.valid,'무효 실행',s.invalid.length,'C − A',formatResult(s.stats.exit_home_avg_min.CA));
  if(s.valid<30) process.exitCode=1;
}
console.log(resolve(out,'report.html'));
