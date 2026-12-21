import '../params/registry.js';
import '../engine.js';
import {runSeed} from './study.mjs';

const path=new URL('../data.js',import.meta.url);
const browser=typeof self!=='undefined';
async function loadGame(){
  let text;
  if(browser){
    const response=await fetch(path,{cache:'no-cache'});
    if(!response.ok) throw new Error('시뮬레이션 데이터를 불러오지 못했습니다.');
    text=await response.text();
  }else text=await (await import('node:fs/promises')).readFile(path,'utf8');
  return JSON.parse(text.trim().replace(/^window\.SIM=/,'').replace(/;$/,'')).game;
}
let game;
async function calculate({plan,job}){
  try{
    game??=await loadGame();
    return {scenario:job.scenario,row:runSeed(plan,job,game,globalThis.NmmSim)};
  }catch(error){return {error:error.message};}
}
if(browser) self.onmessage=async e=>self.postMessage(await calculate(e.data));
else {
  const {parentPort}=await import('node:worker_threads');
  parentPort.on('message',async data=>parentPort.postMessage(await calculate(data)));
}
