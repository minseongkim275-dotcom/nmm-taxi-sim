import {inputs, trials} from './study.mjs';

export async function inputHashes(read) {
  const hashes={};
  for (const path of inputs){
    const bytes=await read(new URL('../'+path,import.meta.url));
    const hash=await crypto.subtle.digest('SHA-256', bytes);
    hashes[path]=Array.from(new Uint8Array(hash),v=>v.toString(16).padStart(2,'0')).join('');
  }
  return hashes;
}

// Keep arrival order out of the saved study. The same seed index always goes to the same slot.
export function execute(plan,hashes,{createWorker,workers,signal,progress}){
  if(!Number.isInteger(workers)||workers<1) return Promise.reject(new RangeError("작업자 수를 확인하세요."));
  const jobs=trials(plan);
  const rows=plan.scenarios.map(()=>Array(plan.count));
  let next=0,done=0;
  const pool=[];
  return new Promise((resolve,reject)=>{
    const cancel=()=>reject(new DOMException('실험을 중단했습니다.','AbortError'));
    signal?.addEventListener('abort',cancel,{once:true});
    if(signal?.aborted) return cancel();
    for(let i=0;i<Math.min(workers,jobs.length);i++){
      const worker=createWorker(new URL('./worker.mjs',import.meta.url));
      pool.push(worker);
      const dispatch=()=>{if(next<jobs.length) worker.postMessage({plan,job:jobs[next++]});};
      const receive=({scenario,row,error})=>{
        if(error) return reject(new Error(error));
        rows[scenario][row.seed-plan.start]=row;
        done++;
        progress?.(done,jobs.length);
        if(done===jobs.length){
          signal?.removeEventListener('abort',cancel);
          resolve({model:'fast-crn-v1',hashes,plan,rows});
        }else dispatch();
      };
      if(worker.on){
        worker.on('message',receive);
        worker.on('error',reject);
        worker.on('exit',code=>{if(done<jobs.length) reject(new Error('Worker exit '+code));});
      }else{
        worker.onmessage=e=>receive(e.data);
        worker.onerror=e=>reject(new Error(e.message||'실험 엔진을 불러올 수 없습니다.'));
      }
      dispatch();
    }
  }).finally(()=>pool.forEach(w=>w.terminate()));
}
