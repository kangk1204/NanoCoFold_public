import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFileSync} from 'node:fs';
const source=readFileSync(new URL('../nanocofold/templates/platform.js',import.meta.url),'utf8');
const portion=(a,b)=>source.slice(source.indexOf(a),source.indexOf(b,source.indexOf(a)));
function fixture(){
  const nodes=new Map(), labels=[];
  const $=id=>{
    if(!nodes.has(id)) nodes.set(id,{value:'',checked:false,validity:{},dataset:{}});
    return nodes.get(id);
  };
  const copies={querySelectorAll:()=>labels.map(l=>l.input),replaceChildren(...items){labels.splice(0,labels.length,...items)}};
  const ctx=vm.createContext({$,copies,structuredClone,state:{presets:{standard:{}}},fasta:$('complex-fasta'),
    el:()=>({append(n){this.input=n;}}),I18N:{format:()=>''},document:{querySelector:()=>({})},
    syncAlternativeInputs(){}});
  vm.runInContext(portion('function merge(', '// MUTATION_SCOPE_START')+
    portion('function matureInputSettings(', '// QUANTITY_PLAN_START')+
    portion('function fields()', '// Alternative sources')+
    portion('function noviceFasta(', 'async function initNoviceFlow(')+
    portion('function copiesReview(', '  fasta.addEventListener("input"'),ctx);
  $('analysis-preset').value='standard';$('mode').value='screen';$('seed').value='71';
  $('screen-engine').value='boltz2';
  return {ctx,$,counts:()=>labels.map(l=>l.input.value)};
}
test('copy counts follow restored fields, record identities and tutorial defaults',()=>{
  const {ctx,counts}=fixture();
  ctx.fasta.value='>one\nACDE\n>two\nKLMN';
  ctx.copiesReview({'complex-copies-0':'3','complex-copies-1':'2'});
  assert.deepEqual(counts(),['3','2']);
  ctx.fasta.value='>two\nKLMN\n>one\nACDE';ctx.copiesReview();
  assert.deepEqual(counts(),['2','3']);
  ctx.fasta.value='>two\nACDE\n>one\nACDE';ctx.copiesReview();
  assert.deepEqual(counts(),['1','3']);
  ctx.copiesReview({});assert.deepEqual(counts(),['1','1']);
  assert.match(source,/copiesReview\(draft\.fields\|\|\{\}\)/);
});
test('browser does not expand non-ASCII characters into accepted residues',()=>{
  const {ctx}=fixture();
  assert.throws(()=>ctx.noviceFasta('>name\nACDßEF'));
  assert.equal(ctx.noviceFasta('>name\nacdef')[0].sequence,'ACDEF');
});
test('visible engine and legal seed override an imported single-engine setting',()=>{
  const {ctx,$}=fixture();
  $('advanced').value='{"screen":{"engine":"chai1"}}';
  $('seed').value='2147483647';
  assert.equal(ctx.inputSettings().screen.engine,'boltz2');
  $('mode').value='complex';
  assert.equal(ctx.noviceComplexSettings({complex:{engine:'chai1'}}).engine,'boltz2');
  $('seed').value='2147483648';assert.throws(()=>ctx.inputSettings(),/Seed/);
});
test('inactive selection controls are hidden for screening and complexes',()=>{
  const {ctx,$}=fixture();
  for (const mode of ['complex','screen','design','mature']){
    $('mode').value=mode;ctx.fields();
    assert.equal($('selection-limit').hidden,mode==='complex'||mode==='screen');
  }
});
