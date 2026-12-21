// The query and the sliders use percentages. Engine probabilities stay in [0, 1].
(function(root){
  const percent=x=>Number((x*100).toFixed(2));
  const share=x=>Math.round(x*100)/10000;
  function query(p,seed){
    return new URLSearchParams({people:p.people,optin:percent(p.optin),taxi:p.taxi_per_min_max,ret:percent(p.return_p),seed}).toString();
  }
  function initial(p,search){
    const q=new URLSearchParams(search);
    function read(key,base,min,max,decimal=false){
      const x=Number(q.get(key));
      if(!q.get(key)?.trim() || x<min || x>max || !Number.isFinite(x) || (!decimal && !Number.isInteger(x))) return base;
      return decimal?Number(x.toFixed(2)):x;
    }
    return {people:read('people',p.people,100,8000),optin:read('optin',percent(p.optin),0,100,true),
      taxi:read('taxi',p.taxi_per_min_max,6,40),ret:read('ret',percent(p.return_p),0,100,true),
      gate:percent(p.gate_pref[0]),seed:read('seed',7,1,1000198)};
  }
  function params(p,ui){
    const g=share(ui.gate);
    let weights=p.gate_pref;
    if(g!==weights[0]){
      const rest=weights.slice(1), total=rest.reduce((s,w)=>s+w,0);
      weights=[g,...rest.map(w=>(1-g)*(total?w/total:1/rest.length))];
    }
    return {...p,people:ui.people,optin:share(ui.optin),taxi_per_min_max:ui.taxi,return_p:share(ui.ret),gate_pref:weights};
  }
  root.NmmControls={initial,params,query};
})(globalThis);
