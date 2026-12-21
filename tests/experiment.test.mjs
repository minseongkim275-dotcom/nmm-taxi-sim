import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync,readFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {resolve,join} from 'node:path';
import {execFileSync} from 'node:child_process';

test('CLI produces a deterministic paired study and independent report even with different worker counts',()=>{
  const dir=mkdtempSync(join(tmpdir(),'nmm-lab-'));
  const run = workers=>{
    execFileSync(process.execPath,[resolve('scripts/experiment.mjs'),'--people','100','--workers',String(workers),'--out',dir],{stdio:'pipe'});
    return readFileSync(join(dir,'study.json'),'utf8');
  };
  const first=run(1), {plan,rows,hashes}=JSON.parse(first);
  assert.equal(rows.length,3);
  assert.equal(plan.scenarios[0].params.people,100);
  assert.equal(rows[0].length,30);
  assert.equal(rows[0][29].seed,30);
  assert.ok(rows[0][0].A.exit_home_avg_min>0);
  assert.match(hashes['engine.js'],/^[0-9a-f]{64}$/);
  assert.equal(run(2),first);
  const report=readFileSync(join(dir,'report.html'),'utf8');
  assert.match(report,/95%/);
  assert.match(report,/귀가 평균/);
  assert.match(report,/C − A/);
  assert.equal(readFileSync(join(dir,'runs.csv'),'utf8').trim().split('\n').length,271);
});

test('worker pool completes without a progress listener and does not hang with zero workers',async()=>{
  const {Worker}=await import('node:worker_threads');
  const {execute}=await import('../lab/pool.mjs');
  const {planFor}=await import('../lab/study.mjs');
  await import('../params/registry.js');
  const plan=planFor(NmmParams.defaults,{people:100});
  const createWorker=url=>new Worker(url);
  const result=await execute(plan,{}, {createWorker,workers:1,signal:AbortSignal.timeout(15000)});
  assert.equal(result.rows.at(-1).at(-1).seed,30);
  await assert.rejects(execute(plan,{}, {createWorker,workers:0,signal:AbortSignal.timeout(500)}),RangeError);
});

test('input provenance reads one asset at a time on the local preview server',async()=>{
  const {inputHashes}=await import('../lab/pool.mjs');
  const {readFile}=await import('node:fs/promises');
  let active=0, peak=0;
  const hashes=await inputHashes(async url=>{
    active++;peak=Math.max(peak,active);
    const bytes=await readFile(url);
    active--;
    return bytes;
  });
  assert.equal(peak,1);
  assert.deepEqual(hashes, JSON.parse(readFileSync(resolve('lab/baseline.json'))).hashes);
});
