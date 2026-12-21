import {policies, names} from './study.mjs';

// Each plotted point is an observed 5-minute cumulative count averaged across valid seeds.
export function renderCurves(host,curves,people){
  const last=curves.A.length-1;
  host.innerHTML='<svg role="img" aria-label="공연 종료 후 5분 간격 누적 귀가 인원"></svg><div id="tip" hidden></div>';
  const svg=host.querySelector('svg'), tip=host.querySelector('#tip');
  function paint(){
    tip.hidden=true;
    const width=svg.clientWidth, height=svg.clientHeight;
    if(!width) return;
    const left=43,right=width-20,top=11,bottom=height-28;
    const x=i=>left+(right-left)*i/last;
    const y=n=>bottom-(bottom-top)*n/people;
    let marks='';
    for(let i=0;i<=4;i++){
      const n=Math.round(i*people/4);
      marks+='<path stroke="#e2e8f2" stroke-dasharray="4 4" d="M'+left+' '+y(n)+'H'+right+'"/>'+
        '<text x="'+(left-9)+'" y="'+(y(n)+4)+'" text-anchor="end">'+n.toLocaleString('ko-KR')+'</text>';
    }
    const step=Math.max(2,Math.ceil(last/Math.max(3,(width-left)/70)/2)*2);
    for(let i=0;i<=last;i+=step) marks+='<text x="'+x(i)+'" y="'+(height-5)+'" text-anchor="middle">'+i*5+'분</text>';
    const paths=policies.map(k=>curves[k].map((v,i)=>(i?'L':'M')+x(i)+' '+y(v)).join(''));
    const fill='<defs><linearGradient id="area" x2="0" y2="1"><stop stop-color="#1964e6" stop-opacity=".13"/><stop offset="1" stop-color="#1964e6" stop-opacity=".006"/></linearGradient></defs>'+
      '<path d="'+paths[2]+'V'+bottom+'H'+left+'Z" fill="url(#area)"/>';
    const lines=policies.map((k,i)=>'<path fill="none" stroke="var(--'+k+')" stroke-width="'+(i===2?3:2.3)+'" stroke-linejoin="round" stroke-linecap="round" '+
      (i===1?'stroke-dasharray="5 5" ':'')+'d="'+paths[i]+'"/>').join('');
    svg.innerHTML=marks+fill+lines+'<g id="cursor"></g>';
    const cursor=svg.querySelector('#cursor');
    svg.onpointermove=e=>{
      const position=e.clientX-svg.getBoundingClientRect().left;
      const i=Math.max(0,Math.min(last,Math.round(last*(position-left)/(right-left))));
      cursor.innerHTML='<path stroke="#8b9bb1" d="M'+x(i)+' '+top+'V'+bottom+'"/>'+
        policies.map(k=>'<circle cx="'+x(i)+'" cy="'+y(curves[k][i])+'" r="4" stroke="white" stroke-width="2" fill="var(--'+k+')"/>').join('');
      tip.innerHTML='<b>종료 후 '+i*5+'분</b><br>'+policies.map(k=>k+' '+names[k]+'　'+Math.round(curves[k][i]).toLocaleString('ko-KR')+'명').join('<br>');
      tip.hidden=false;
      tip.style.left=Math.max(0,Math.min(width-tip.offsetWidth,x(i)+tip.offsetWidth+14>width?x(i)-tip.offsetWidth-12:x(i)+12))+'px';
    };
    svg.onpointerleave=()=>{tip.hidden=true;cursor.replaceChildren();};
  }
  const observer=new ResizeObserver(paint);
  observer.observe(svg);
  return observer;
}
