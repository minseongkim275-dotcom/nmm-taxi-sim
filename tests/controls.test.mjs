import test from 'node:test';
import assert from 'node:assert/strict';
import '../params/registry.js';
import '../params/controls.js';
const {defaults}=NmmParams;
test('3D controls keep exact NYC opt-in and restore the lab scenario for any selected seed',()=>{
  const ui=NmmControls.initial(defaults,'');
  assert.equal(ui.optin,17.64);
  assert.deepEqual(NmmControls.params(defaults,ui),defaults);
  const scenario={...defaults,people:713, optin:0.2134,return_p:0.6423,taxi_per_min_max:31};
  const replay=NmmControls.initial(defaults,NmmControls.query(scenario,53189));
  assert.equal(replay.seed,53189);
  assert.deepEqual(NmmControls.params(defaults,replay),scenario);
});
test('invalid preview query is ignored and gate weight stays normalized',()=>{
  const ui=NmmControls.initial(defaults,'?people=-1&optin=999&seed=NaN');
  assert.equal(ui.people,3000);
  assert.equal(ui.optin,17.64);
  assert.equal(ui.seed,7);
  const {gate_pref}=NmmControls.params(defaults,{...ui,gate:45});
  assert.equal(gate_pref[0],0.45);
  assert.equal(gate_pref.reduce((a,b)=>a+b),1);
});
