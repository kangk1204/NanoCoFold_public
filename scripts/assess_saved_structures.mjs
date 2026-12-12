#!/usr/bin/env node
/** Offline CPU recheck of selected saved models. Never loads HTML as executable code. */
import {mkdir,readFile,writeFile,link,unlink} from 'node:fs/promises';
import {resolve,dirname,join} from 'node:path';
import {gunzipSync} from 'node:zlib';
import {randomUUID} from 'node:crypto';
import '../nanocofold/templates/structure_assessment.js';
const S=globalThis.NanoCoFoldAssessment;
const [html,candidate,settingsPath,dir,...other]=process.argv.slice(2);
if(!dir||other.length){
  console.error('Usage: node scripts/assess_saved_structures.mjs report.html CANDIDATE structure_settings.json|- output-directory');
  process.exit(2);
}
const text=await readFile(html,'utf8');
const inert=text.match(/<script id="result-data" type="application\/json">([\s\S]*?)<\/script>/);
if(!inert)throw Error('Missing embedded result data');
const payload=JSON.parse(inert[1]),rows=payload.candidates.rows;
const options=settingsPath==='-'?{version:S.version,settings:{},references:[]} : JSON.parse(await readFile(settingsPath,'utf8'));
if(options.version!==S.version)throw Error('Unsupported settings version');
const entries=payload.structures,selected=entries.find(e=>e.candidate_id===candidate);
if(!selected||!rows.some(r=>r.candidate_id===candidate))throw Error('No saved coordinates for that candidate');
async function load(entry){
  const ref=entry.structure_ref;
  let body=entry;
  if(ref){
    const record=payload.structure_assets[ref];
    if(record.encoding!=='gzip-base64-json'||record.sha256!==ref||!Number.isSafeInteger(record.bytes)||record.bytes<2||record.bytes>128*1024*1024)
      throw Error('Invalid structure binding');
    const bytes=gunzipSync(Buffer.from(record.data,'base64'),{maxOutputLength:record.bytes});
    if(record.bytes!==bytes.length||await S.sha(bytes.toString('utf8'))!==ref)throw Error('Invalid structure digest');
    body=JSON.parse(bytes);
    if(body.raw_content_ref==='content')body.raw_content=body.content;
  }
  return {...body,...entry,sequence:rows.find(r=>r.candidate_id===entry.candidate_id)?.sequence};
}
const inputs=[selected,...S.candidates(selected,rows,entries)].map(entry=>({entry,load:()=>load(entry)}));
const source=await S.sha(text);
const task=await S.sha(JSON.stringify([S.version,'seed-source-v2',source,candidate,options]));
const output=resolve(dir,'structure_assessment.json');
await mkdir(dirname(output),{recursive:true});
const digest=join(dirname(output),'structure_assessment.sha256');
const existing=await readFile(output,'utf8').catch(e=>{if(e.code!=='ENOENT')throw e;return null;});
if(existing!==null){
  const same=JSON.parse(existing).task===task;
  const recorded=(await readFile(digest,'utf8')).trim();
  if(!same||await S.sha(existing)!==recorded)throw Error('Different or changed result. Choose a fresh output directory.');
  console.log('Verified existing assessment',output);
  if(JSON.parse(existing).errors?.length)process.exitCode=1;
} else {
  const {checkpoint}=await S.run({inputs,observations:payload.observations?.rows||[],references:options.references,settings:options.settings,source});
  const data=JSON.stringify({...checkpoint,task},null,2)+'\n';
  // Never overwrite a previous result. Publish only a completely written file.
  const temp=output+'.'+randomUUID();
  await writeFile(temp,data,{flag:'wx',mode:0o600});
  try {
    const hash=await S.sha(data);
    await writeFile(digest,hash+'\n',{flag:'wx',mode:0o600}).catch(async e=>{
      if(e.code!=='EEXIST'||(await readFile(digest,'utf8')).trim()!==hash)throw e;
    });
    await link(temp,output);
  }finally{await unlink(temp);}
  console.log('Saved',output,checkpoint.models.length,'models',checkpoint.errors.length,'unassessed');
  if(checkpoint.errors.length)process.exitCode=1;
}
