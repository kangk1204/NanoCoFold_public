import test from 'node:test';
import assert from 'node:assert/strict';
import '../nanocofold/templates/structure_assessment.js';
const S = globalThis.NanoCoFoldAssessment;
const atoms = ['N','CA','C','O','CB'], names = ['ALA','GLY','SER','THR','PRO','GLU'];
function pdb({turn=false, change=false, shift=0, missing=false, copies=false}={}) {
  let n=0, out=[];
  for (const chain of copies?['A','B','C']:['A','B']) names.forEach((name,i)=>{
    const target = chain!=='B';
    if(missing && chain==='B' && i===0) return;
    atoms.forEach((atom,j)=>{
      const x=3*i+(j-1)*0.3, y=i%2+(target?0:4+shift), z=(i%3)+j*0.02;
      const coords=(turn?[y+9,-x+4,z-40]:[x,y,z]).map(v=>v.toFixed(3).padStart(8)).join('');
      out.push('ATOM  '+String(++n).padStart(5)+' '+(' '+atom).padEnd(4)+' '+(i===0&&!target&&change?'TYR':!target&&i===2?'LEU':name)+' '+chain+String(i+1).padStart(4)+'    '+coords+'  1.00 20.00          '+atom[0].padStart(2));
    });
  });
  return out.join('\n')+'\nEND\n';
}
const data=(opts={})=>({candidate_id:'test',observation_id:'k',engine:'e',target_chain:'A',binder_chain:'B',content:pdb(opts),format:'pdb',hotspots:['A:2'],cdr:{ranges:{CDR1:{labels:['B:2']},CDR2:{labels:['B:3']},CDR3:{labels:['B:4']}}}});
const model=S.model(data()), ref=(opts={})=>S.parse(pdb(opts))[0];
test('rigid transforms preserve target, site, binder and DockQ',()=>{
  const a=S.compare(model,ref({turn:true}));
  assert.equal(a.scope,'complex'); assert.ok(a.targetRmsd<1e-6 && a.binderRmsd<1e-6);
  assert.ok(a.siteRmsd<1e-6 && a.dockQ>0.999999); assert.equal(a.fnat,1);
  assert.equal(a.recovered,a.nativePairs); assert.ok(a.nativePairs>0);
});
test('no binder fitting, no native metrics for a different or unverified VHH',()=>{
  assert.ok(Math.abs(S.compare(model,ref({shift:2})).binderRmsd-2)<1e-6);
  for(const opts of [{change:true},{missing:true}]){
    const a=S.compare(model,ref(opts)); assert.equal(a.scope,'target');
    for(const key of ['binderRmsd','fnat','dockQ'])assert.equal(a[key],null);
  }
});
test('ambiguous copies, malformed files, missing annotations and stale IDs fail closed',()=>{
  assert.throws(()=>S.compare(model,ref({copies:true})),/ambiguous/);
  assert.equal(S.compare(model,ref({copies:true}),{target:'A',binder:'B'}).fnat,1);
  assert.throws(()=>S.parse('data_fake\n#'),/coordinates/);
  assert.throws(()=>S.model({...data(),binder_chain:'A'}));
  assert.throws(()=>S.model({...data(),sequence:'AAAA'}));
  const m=S.model({...data(),cdr:{},hotspots:[]});assert.equal(m.diagnostics.cdrPairs,null);
  assert.equal(S.compare(m,ref()).siteRmsd,null);
});
test('NMR members stay separate and no exterior is inferred from an un-oriented frame',()=>{
  const ensemble=S.parse('MODEL        1\n'+pdb()+'ENDMDL\nMODEL        2\n'+pdb({shift:8})+'ENDMDL');
  assert.equal(ensemble.length,2); assert.equal(S.compare(model,ensemble[1]).fnat,null);
  const m=S.model(data(),{kind:'membrane',start:1,end:5,outside:'N'});
  assert.equal(S.compare(m,ref()).intrusion,null);
  assert.equal(S.compare(m,ref()).exteriorPairs,null);
  assert.throws(()=>S.model(data(),{kind:'membrane',start:4,end:8,outside:'C'}));
});
test('consistency across predictions is not a native accuracy score',()=>{
  const pose=S.pose(model,S.model(data({turn:true})));
  assert.ok(pose.binderRmsd<1e-6);assert.equal(pose.jaccard,1);assert.equal(pose.dockQ,undefined);
  assert.throws(()=>S.pose(model,S.model(data({change:true}))));
});

test('observation aliases do not inflate the engine or Seed counts',async()=>{
  const base={...data(),seed:1},inputs=[{...base,observation_id:null},base,{...base,observation_id:'k2',seed:2}];
  const snapshot=JSON.stringify(inputs);
  const {checkpoint:d}=await S.run({inputs,references:[{name:'native',content:pdb()}]});
  assert.equal(JSON.stringify(inputs),snapshot);assert.equal(d.models.length,2);assert.equal(d.poses.length,1);
  assert.deepEqual(d.models.map(m=>m.observation),['k','k2']);assert.equal(d.comparisons.length,2);
  assert.match(d.identity,/^[a-f0-9]{64}$/);assert.doesNotMatch(JSON.stringify(d),/ATOM  /);
  assert.equal((await S.run({inputs:[base,{...base,observation_id:null}]})).models.length,1);
  assert.equal((await S.run({inputs:[base,{...base,content:pdb({shift:1})}]})).checkpoint.errors[0].reason,'conflict');
});
test('wrong candidate, changed reference, or cancellation cannot publish silently',async()=>{
  const inputs=[{entry:data(),load:()=>({...data(),candidate_id:'other'})}];
  await assert.rejects(S.run({inputs}),/identity/);
  await assert.rejects(S.run({inputs:[data()],references:[{name:'x',content:pdb(),sha256:'changed'}]}),/referenceHash/);
  const c=new AbortController();c.abort();await assert.rejects(S.run({inputs,signal:c.signal}),/abort/i);
});
test('an ensemble compares every member and a partial site is never reported as complete',async()=>{
  const {checkpoint:d}=await S.run({inputs:[data()],references:[{name:'ensemble',content:'MODEL        1\n'+pdb()+'ENDMDL\nMODEL        2\n'+pdb({shift:2})+'ENDMDL'}]});
  assert.equal(d.comparisons.length,2);assert.deepEqual(d.comparisons.map(m=>m.model),['1','2']);
  assert.ok(d.comparisons[1].binderRmsd>1.99);assert.ok(d.comparisons[0].binderRmsd<1e-6);
  assert.throws(()=>S.model(data(),{sites:[0]}),/sites/);
});
test('oriented dummy planes require opt-in and explicit outside terminus',()=>{
  const m=S.model(data(),{kind:'membrane',start:1,end:6,outside:'N'});
  const r=ref();
  r.boundary=[-1,1].flatMap(z=>[[0,0,z],[0,2,z],[2,0,z]]);
  assert.equal(S.compare(m,r,{oriented:true}).boundary,null);
  for(const c of r.chains.values())for(const row of c.residues)for(const pos of row.atoms.values())pos[2]-=1;
  assert.equal(S.compare(m,r).boundary,null);
  const out=S.compare(m,r,{oriented:true});assert.deepEqual(out.boundary,[-1,1]);assert.ok(Number.isInteger(out.intrusion));
  assert.equal(S.compare(S.model(data(),{kind:'membrane',start:1,end:6}),r,{oriented:true}).boundary,null);
});

function orientedRef() {
  const r=ref();
  r.boundary=[-0.5,0.5].flatMap(z=>[[0,0,z],[0,2,z],[2,0,z]]);
  for(const c of r.chains.values())for(const row of c.residues)for(const p of row.atoms.values())p[2]-=1;
  return r;
}
test('CA-only overlays use the TM fit even when contact sites cannot be assessed',()=>{
  const ca=pdb().split('\n').filter(l=>l.includes(' CA ')).join('\n');
  const m=S.model({...data(),content:ca},{kind:'membrane',start:1,end:6,outside:'N'});
  const out=S.compare(m,orientedRef(),{oriented:true});
  assert.equal(out.outerZ,-0.5);
  assert.equal(typeof out.planeTransform,'function');
  assert.equal(out.intrusion,2);
  assert.equal(m.B.filter(r=>Math.abs(out.planeTransform(r.ca)[2])<=0.5).length,out.intrusion);
  assert.equal(out.exteriorCdrSitePairs,null);
  assert.equal(out.exteriorCdrSites,null);
  assert.equal('planeTransform' in JSON.parse(JSON.stringify(out)),false);
});
test('exterior CDR positions depend on the declared side and require both residues outside',()=>{
  const settings={kind:'membrane',start:1,end:6,outside:'N',sites:[2,3,4]};
  const compare=(opts={},item=data(),oriented=true)=>S.compare(S.model(item,{...settings,...opts}),orientedRef(),{oriented});
  const n=compare();
  assert.deepEqual(n.exteriorCdrSites,[4]);assert.equal(n.exteriorCdrSitePairs,1);
  assert.deepEqual(compare({outside:'C'}).exteriorCdrSites,[3]);
  assert.deepEqual(compare({sites:[2]}).exteriorCdrSites,[]);
  assert.deepEqual(compare({},data({shift:10})).exteriorCdrSites,[]);
  assert.equal(compare({},{...data(),cdr:null}).exteriorCdrSites,null);
  assert.equal(compare({outside:''}).exteriorCdrSites,null);
  assert.equal(compare({},data(),false).exteriorCdrSites,null);
  assert.equal(compare({},data(),false).planeTransform,undefined);
});
test('a different partner has a footprint only when explicitly identified',()=>{
  const native=ref({change:true});
  assert.equal(S.compare(model,native).siteRecovery,null);
  const result=S.compare(model,native,{binder:'B'});
  assert.equal(result.siteRecovery,1);
  assert.equal(result.fnat,null);
  assert.equal(result.dockQ,null);
});
test('CA-only traces never imply absence of atom contacts',()=>{
  const ca=pdb().split('\n').filter(l=>l.includes(' CA ')).join('\n');
  const m=S.model({...data(),content:ca});
  assert.equal(m.diagnostics.contacts,null);
  assert.equal(m.diagnostics.cdrPairs,null);
  assert.equal(S.compare(m,ref()).fnat,null);
  assert.equal(S.pose(m,model).jaccard,null);
});

test('a settings-only Seed does not become a recorded model Seed on a saved structure',async()=>{
  const first={...data(),seed:42,observation_id:null}, obs={...first,observation_id:'original:7'};
  const rows=[{...obs,candidate_id:'other',seed_source:'raw_model'},{...obs,seed_source:'config'}];
  const {checkpoint:d}=await S.run({inputs:[first,obs],observations:rows});
  assert.equal(d.models.length,1);
  assert.equal(d.models[0].seed,null);
  assert.equal(d.models[0].configuredSeed,42);
  assert.equal(d.models[0].seedSource,'config');
  const actual=await S.run({inputs:[{...obs,seed:0}],observations:[{...obs,seed_source:'raw_model',seed:0}]});
  assert.equal(actual.checkpoint.models[0].seed,0);
  assert.equal(actual.checkpoint.models[0].seedSource,'raw_model');
  assert.equal(actual.checkpoint.models[0].configuredSeed,null);
  const different=await S.run({inputs:[obs],observations:[{...obs,seed_source:'config',observation_id:'different'}]});
  assert.equal(different.checkpoint.models[0].seed,42);
  await assert.rejects(S.run({inputs:[obs],observations:[{...obs,seed:43,seed_source:'manifest'}]}),/identity/);
});
