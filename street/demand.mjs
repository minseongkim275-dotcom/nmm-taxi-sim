import {names, replayFiles} from "./report.mjs";

export const BASE_PEOPLE=500;

export function limits({max,presets}) {
  if (max) return {min:1,max,step:1,increment:50};
  const step=presets[1]-presets[0];
  return {min:presets[0],max:presets.at(-1),step,increment:step};
}

export function accepts(options,people) {
  return Number.isInteger(people) && (options.presets.includes(people) ||
    (people>=1 && people<=options.max));
}

export function adjust(options,people,direction) {
  const {min,max,increment}=limits(options);
  const from=accepts(options,people)?people:BASE_PEOPLE;
  return Math.max(min,Math.min(max,from+increment*direction));
}

async function unpack(response) {
  // Static hosts may already have decoded the gzip via Content-Encoding.
  const bytes=new Uint8Array(await response.arrayBuffer());
  if (bytes[0]!==0x1f || bytes[1]!==0x8b) return JSON.parse(new TextDecoder().decode(bytes));
  const stream=new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).json();
}

export async function loadDemand(policy,people,options,revision,request=fetch) {
  if (!Object.hasOwn(names,policy) || !accepts(options,people))
    throw new RangeError("선택할 수 있는 정책과 승객 수를 확인하세요.");
  async function get(url,init) {
    const response=await request(url,init);
    if (response.status===409) throw new Error("다른 조건을 계산 중입니다. 잠시 후 다시 적용해 주세요.");
    if (!response.ok) throw new Error("주행 기록을 준비하지 못했습니다. ("+response.status+")");
    return response;
  }

  let clip,audit=null,auditFile=null;
  if (people===BASE_PEOPLE) {
    const files=replayFiles(policy,revision);
    auditFile=files.audit;
    [clip,audit]=await Promise.all([files.replay,auditFile].map(async file=>(await get(file)).json()));
  } else if (options.presets.includes(people)) {
    clip=await unpack(await get(`demand/${policy}-${people}.json.gz${revision}`));
  } else {
    const response=await get("demand/replay",{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({policy,people}),
    });
    clip=await response.json();
  }
  if (clip.policy!==policy || clip.people!==people || clip.seed!==7 ||
      !clip.vehicles?.length || !Array.isArray(clip.persons) ||
      (people===BASE_PEOPLE && audit?.vehicles!==clip.vehicles.length))
    throw new Error("선택한 조건과 주행 기록이 일치하지 않습니다.");
  return {clip,audit,auditFile};
}
