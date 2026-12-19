/* Shared local comparison panel for installed, Sites and downloaded reports. */
(() => {
  'use strict';
  if(globalThis.NanoCoFoldComparison)return;
  const S=globalThis.NanoCoFoldAssessment;
  const t=(ko,en)=>document.documentElement.lang.startsWith('ko')?ko:en;
  const node=(name,value,cls)=>{
    const n=document.createElement(name);
    if(value!=null)n.textContent=value;
    if(cls)n.className=cls;return n;
  };
  const button=(text,fn)=>{
    const b=node('button',text,'secondary');b.type='button';b.onclick=fn;return b;
  };
  const label=(text,...elements)=>{const n=node('label',text);n.append(...elements);return n;};
  function select(options,value) {
    const n=node('select');
    for(const [key,text] of options){const op=node('option',text);op.value=key;n.append(op);}
    n.value=value;return n;
  }
  function input(type,value='',placeholder=''){
    const n=node('input');n.type=type;n.value=value;n.placeholder=placeholder;return n;
  }
  function row(...elements){const n=node('div',null,'ncf-line');n.append(...elements);return n;}
  function save(filename,body,type='application/json') {
    const a=node('a'),url=URL.createObjectURL(body instanceof Blob?body:new Blob([body],{type}));
    a.href=url;a.download=filename;a.click();setTimeout(()=>URL.revokeObjectURL(url),30000);
  }
  const style=String.raw`
.ncf-panel{min-width:0;max-width:100%;margin:12px 0;color:#153344;background:#fff;border:1px solid #c8d8df;border-radius:7px;font-size:15px;line-height:1.5;text-align:start;overflow-wrap:anywhere;box-sizing:border-box}
.ncf-panel>summary{padding:12px 14px;cursor:pointer;font-weight:700;color:#095f59}
.ncf-panel>.ncf-body{padding:0 14px 14px;min-width:0}
.ncf-panel .ncf-line{display:flex;flex-wrap:wrap;align-items:end;gap:8px 12px;margin:10px 0;max-width:100%}
.ncf-panel .ncf-line>*{min-width:0;max-width:100%;box-sizing:border-box}
.ncf-panel .ncf-line>label{display:flex;flex:1 1 135px;flex-direction:column;gap:5px;font-weight:600;margin:0}
.ncf-panel .ncf-line>label:has(input[type=checkbox]){flex:0 1 auto;flex-direction:row-reverse;align-items:center;justify-content:start;min-height:40px}
.ncf-panel .ncf-line>label>input:not([type=checkbox]),.ncf-panel .ncf-line>label>select{margin:0;width:100%;max-width:100%;min-width:0;box-sizing:border-box;min-height:42px;color:#163343;border:1px solid #abc4cc;border-radius:5px;padding:7px;background:white;font:inherit;font-weight:400}
.ncf-panel .ncf-line>label>input[type=checkbox]{flex:none;width:18px;height:18px;accent-color:#00675c}
.ncf-panel .ncf-line>button{margin:0;min-height:42px;line-height:1.3;font-weight:600;padding:8px 12px;border:1px solid #a9c3c8;border-radius:5px;background:white;color:#12514f;white-space:normal;cursor:pointer}
.ncf-panel .ncf-line>button:disabled{opacity:.55;cursor:default}
.ncf-panel .ncf-line>button.ncf-action{background:#09675e;color:white;border-color:#09675e}
.ncf-panel p{margin:6px 0;color:#436274;font-size:14px}
.ncf-panel h4{margin:16px 0 6px;color:#123341;font-size:16px}
.ncf-panel .ncf-line strong{align-self:center;flex:1 1 125px}
.ncf-panel .ncf-scroll{overflow:auto;max-width:100%;max-height:22rem;border:1px solid #d7e2e7;border-radius:5px}
.ncf-panel .ncf-scroll table{width:max-content;min-width:100%;margin:0;table-layout:auto;border-collapse:separate;border-spacing:0;font-size:14px}
.ncf-panel .ncf-scroll th,.ncf-panel .ncf-scroll td{width:auto;max-width:none;padding:9px;text-align:right;white-space:nowrap;vertical-align:middle;color:#183447;background:#fff;border:0;border-bottom:1px solid #dfebee;font-variant-numeric:tabular-nums}
.ncf-panel .ncf-scroll th{position:sticky;top:0;background:#edf5f7;z-index:2}
.ncf-panel .ncf-scroll tr>:first-child{position:sticky;left:0;text-align:left;min-width:120px;max-width:145px;white-space:normal;overflow-wrap:anywhere;z-index:1}
.ncf-panel .ncf-scroll thead tr>:first-child{z-index:3}
.ncf-panel .ncf-scroll td.ncf-best{background:#dff4ed;color:#004c43;font-weight:700}
.ncf-panel .ncf-slab{margin:12px 0;padding:10px 12px;background:#f0f7f7;border-inline-start:3px solid #087771;word-break:keep-all;overflow-wrap:anywhere}
.ncf-panel .ncf-slab p{margin:4px 0;line-height:1.5}
.ncf-panel .ncf-slab>div,.ncf-panel .ncf-slab details>div{border-top:1px solid #cedfe2;margin-top:8px;padding-top:8px}
.ncf-panel .ncf-slab summary{cursor:pointer;padding:9px 0;color:#095f59}
.ncf-panel .ncf-canvas{position:relative;overflow:hidden;width:100%;height:clamp(300px,50vh,620px);border:1px solid #d6e3eb;box-sizing:border-box}
.ncf-panel .ncf-error{color:#953717}
@media(max-width:480px){.ncf-panel>.ncf-body{padding:0 9px 10px}.ncf-panel .ncf-line>label{flex-basis:100%}.ncf-panel .ncf-scroll tr>:first-child{min-width:87px;max-width:98px}}
`;
  function reason(key){
    const messages={
      ambiguous:['표적이 여러 체인에 있습니다. 참조 체인을 선택하세요.','Multiple target chains. Select a reference chain.'],
      noTarget:['표적 서열이 일치하지 않습니다.','Target sequence mismatch.'],
      identity:['후보 또는 관측 ID가 다릅니다.','Candidate or observation ID mismatch.'],
      chainIdentity:['기록된 체인과 좌표가 다릅니다.','Chain record and coordinates differ.'],
      sequence:['같은 표적과 VHH만 비교할 수 있습니다.','Target and VHH must match.'],
      incomplete:['예측 좌표에서 서열을 모두 확인할 수 없습니다.','Incomplete prediction sequence.'],
      chains:['표적과 VHH 체인을 확인하세요.','Check the target and VHH chains.'],
      sites:['관심 잔기 번호를 확인하세요.','Check site positions.'],
      span:['막관통 구간의 시작과 끝을 확인하세요.','Check the transmembrane span.'],
      size:['파일 크기 또는 좌표 수가 한도를 넘습니다.','File size or coordinate limit exceeded.'],
      pdb:['PDB를 불러올 수 없습니다. 파일을 열어 주세요.','PDB unavailable. Open a local file.'],
      referenceHash:['저장된 참조 파일과 다릅니다.','Reference hash mismatch.'],
      conflict:['같은 모델 ID에 서로 다른 좌표가 있습니다.','Conflicting coordinates for the same model.'],
      state:['이 설정 파일은 현재 구조와 맞지 않습니다.','Settings do not match this structure.'],
      viewer:['3D를 열지 못했습니다. 비교표는 사용할 수 있습니다.','3D unavailable. The comparison table is ready.'],
      workbook:['Excel 저장 실패. 최신 브라우저를 사용하세요.','Excel export failed. Use a current browser.'],
    };
    return t(...(messages[key]||['좌표와 파일 형식을 확인하세요.','Check coordinates and file format.']));
  }
  const na=()=>t('미평가','Not assessed');
  const seedLabel=m=>m.configuredSeed!=null?t('설정값 ','Configured ')+m.configuredSeed:m.seed;
  const engineLabel=m=>({chai1:'Chai-1',boltz2:'Boltz-2',opendde:'OpenDDE',colabfold:'ColabFold'}[m.engine]||m.engine||'—');
  const modelLabel=m=>engineLabel(m)+' · '+(seedLabel(m)??'—');
  const display=v=>v==null?na():Array.isArray(v)?(v.join(', ')||t('없음','None')):typeof v==='number'&&!Number.isInteger(v)?v.toFixed(3):String(v);
  const metrics=()=>({
    siteRecovery:t('표적 접촉 위치 회복률','Target footprint recovery'),siteShared:t('공통 접촉 위치 수','Shared positions'),siteNative:t('참조 접촉 위치 수','Reference positions'),sitePartner:t('참조 상대 체인','Reference partner'),
    targetRmsd:t('표적 RMSD (Å)','Target RMSD (Å)'),siteRmsd:t('관심 부위 RMSD (Å)','Site RMSD (Å)'),
    binderRmsd:'VHH RMSD (Å)',fnat:t('접촉 회복률','Native contact fraction'),dockQ:'DockQ',
    iRmsd:'iRMSD (Å)',lRmsd:'LRMSD (Å)',recovered:t('회복 쌍','Recovered pairs'),nativePairs:t('참조 쌍','Native pairs'),
    targetCount:t('표적 대응 수','Target matched'),binderCount:t('VHH 대응 수','VHH matched'),siteCount:t('관심 부위 대응 수','Site matched'),
    contacts:t('접촉 쌍','Contact pairs'),cdrPairs:t('CDR 접촉 쌍','CDR pairs'),frameworkPairs:t('FR 접촉 쌍','Framework pairs'),
    cdrFraction:t('CDR 쌍 비율','CDR pair fraction'),cdrSites:t('CDR이 닿은 관심 잔기','Site residues touching CDRs'),
    alpha:t('나선 잔기 수','Helical residues'),referenceAlpha:t('참조 나선 잔기 수','Reference helical residues'),
    spanRmsd:t('막관통 RMSD (Å)','TM RMSD (Å)'),outsideSequencePairs:t('외측 구간 쌍','Exterior segment pairs'),
    insideSequencePairs:t('내측 구간 쌍','Interior segment pairs'),tmPairs:t('막관통 구간 쌍','TM segment pairs'),
    intrusion:t('막 내부 VHH Cα 수','VHH Cα in slab'),exteriorPairs:t('막 외측 쌍','Exterior pairs'),
    interiorPairs:t('막 내측 쌍','Interior pairs'),exteriorCdrSitePairs:t('막 외측 CDR·관심 부위 쌍','Exterior CDR–site pairs'),
    exteriorCdrSites:t('막 바깥에서 CDR이 닿은 관심 잔기','Exterior sites touched by CDRs'),
    jaccard:t('접촉 위치 일치도','Contact Jaccard')
  });
  const refKeys=['targetRmsd','siteRmsd','binderRmsd','fnat','dockQ','recovered','nativePairs','siteRecovery','siteShared','siteNative','sitePartner','targetCount','siteCount','binderCount','iRmsd','lRmsd'];
  const tmKeys=['spanRmsd','referenceAlpha','intrusion','exteriorPairs','interiorPairs','exteriorCdrSitePairs','exteriorCdrSites'];
  const modelKeys=['cdrSites','cdrPairs','frameworkPairs','cdrFraction','contacts'];
  const zoneKeys=['alpha','outsideSequencePairs','insideSequencePairs','tmPairs'];
  const poseKeys=['targetRmsd','binderRmsd','jaccard'];
  function table(host,headings,rows,best={}) {
    const region=node('div',null,'ncf-scroll'),tab=node('table'),head=node('thead'),h=node('tr'),body=node('tbody');
    region.tabIndex=0;region.setAttribute('role','region');region.setAttribute('aria-label',host.lastElementChild?.textContent||headings[0]);
    for(const key of headings){const th=node('th',key);th.scope='col';h.append(th);}
    head.append(h);
    for(const values of rows) {
      const tr=node('tr');
      values.forEach((v,i)=>{
        const win=best[i]!=null&&best[i]===v;
        tr.append(node('td',(win?'◆ ':'')+display(v),win?'ncf-best':''));
      });
      body.append(tr);
    }
    tab.append(head,body);region.append(tab);host.append(region);
  }
  const scope=r=>r.scope==='complex'?t('동일 복합체','Same complex'):t('표적만','Target only');
  function referenceLabel(d,r){return d.references[r.reference].name+' · '+r.model;}
  async function workbook(d) {
    const wb=new globalThis.NanoCoFoldWorkbook(),str=v=>v==null?na():Array.isArray(v)?display(v):v;
    const m=metrics(),k=[...refKeys,...tmKeys],j=[...modelKeys,...zoneKeys];
    const modelColumns=[t('후보','Candidate'),t('엔진','Engine'),'Seed',t('관측 ID','Observation ID')];
    const identity=x=>[x.candidate,x.engine,seedLabel(x),x.observation];
    const compare=wb.addSheet(t('참조 비교','Reference'),[...modelColumns,t('참조','Reference'),t('범위','Scope'),t('표적 체인','Target chain'),t('VHH 체인','VHH chain'),...k.map(x=>m[x]),'SHA-256',t('참조 SHA-256','Reference SHA-256')]);
    for(const r of d.comparisons){
      const x=d.models[r.prediction];
      compare.append([...identity(x),referenceLabel(d,r),scope(r),r.targetChain,r.binderChain,...k.map(key=>r[key]),x.sha256,d.references[r.reference].sha256].map(str));
    }
    const diag=wb.addSheet(t('모델과 자세','Models and poses'),[...modelColumns,...j.map(x=>m[x]),t('비교 모델','Compared to'),...poseKeys.map(x=>m[x]),'SHA-256',t('관심 위치','Site positions'),t('설정','Settings')]);
    for(const x of d.models)diag.append([...identity(x),...j.map(key=>x[key]),null,null,null,null,x.sha256,x.sitePositions,JSON.stringify(d.settings)].map(str));
    for(const r of d.poses)diag.append([...identity(d.models[r.left]),...j.map(()=>null),[...identity(d.models[r.right])].join(' · '),...poseKeys.map(key=>r[key]),d.models[r.left].sha256].map(str));
    for(const err of d.errors)diag.append([err.candidate??d.models[err.prediction]?.candidate,reason(err.reason),null,err.observation||err.model]);
    return wb.finish();
  }

  // A separate instance keeps all transformations out of the downloaded coordinates.
  function coordinates(a,b,transform) {
    const out=[];let id=0;
    for(const [rs,chain] of [[a,'A'],[b,'B']]) {
      rs.forEach((r,i)=>{
        for(const [name,p] of r.atoms) {
          if(!/^[A-Z0-9]{1,4}$/.test(name))continue;
          const xyz=transform(p).map(v=>v.toFixed(3).padStart(8)).join('');
          if(xyz.length!==24||++id>99999||i>=9999)throw Error('size');
          out.push('ATOM  '+String(id).padStart(5)+' '+(' '+name).slice(0,4).padEnd(4)+' '+r.name+' '+chain+String(i+1).padStart(4)+'    '+xyz+'  1.00 20.00          '+name.replace(/^\d+/,'')[0].padStart(2));
        }
      });
      if(rs.length)out.push('TER');
    }
    return out.join('\n')+'\nEND\n';
  }
  function overlay(host,result,signal) {
    const {checkpoint:d,models,refs}=result;
    const picker=node('div'),controls=node('div'),viewport=node('div',null,'ncf-canvas'),status=node('p');
    const options=[['',t('첫 예측에 정렬','Align to first prediction')]];
    d.comparisons.filter(r=>r.prediction===0).forEach(r=>options.push([r.reference+'|'+r.model,referenceLabel(d,r)]));
    const selector=select(options,options[1]?.[0]||''),choices=[],engines=new Set();
    d.models.forEach(x=>{
      const box=input('checkbox');box.checked=engines.size<4&&!engines.has(x.engine);engines.add(x.engine);
      choices.push(box);
    });
    picker.append(row(label(t('정렬 기준','Alignment reference'),selector)));
    if(choices.length>1)picker.append(row(...choices.map((box,i)=>label(modelLabel(d.models[i]),box))));
    let active=null,revision=0;
    const clear=()=>{revision++;active?.dispose();active=null;controls.replaceChildren();viewport.replaceChildren();viewport.hidden=true;};
    viewport.hidden=true;
    signal.addEventListener('abort',clear,{once:true});
    async function draw(){
      clear();const generation=revision;
      const picked=choices.map((c,i)=>c.checked?i:-1).filter(i=>i>=0);
      if(!picked.length||picked.length>4){status.textContent=t('예측을 1~4개 선택하세요.','Choose 1–4 predictions.');return;}
      status.textContent=t('3D를 준비합니다.','Loading 3D…');viewport.hidden=false;
      const stale=()=>signal.aborted||revision!==generation;
      let v;
      try {
        const mount=node('div');mount.style.cssText='position:absolute;inset:0';viewport.append(mount);
        const mol=await globalThis.molstar.Viewer.create(mount,{extensions:[],layoutIsExpanded:false,layoutShowControls:false,
          layoutShowRemoteState:false,layoutShowSequence:false,layoutShowLog:false,layoutShowLeftPanel:false,
          viewportShowExpand:false,viewportShowToggleFullscreen:false,volumeStreamingDisabled:true,viewportBackgroundColor:'#ffffff'});
        if(stale()){mol.dispose();return;}
        active=v=new globalThis.NanoCoFoldResultViewer(mol,{});v.observeResize(mount);
        const [idx,member]=selector.value.split('|'),ref=selector.value?refs[idx].find(r=>r.model===member):null;
        const visible={},items=[];
        function layer(key,text,color,checked=true) {
          const box=input('checkbox');box.checked=checked;visible[key]=checked;
          const item=label(text,box);item.style.borderBottom='3px solid #'+color.toString(16).padStart(6,'0');
          box.onchange=()=>{visible[key]=box.checked;};
          items.push(item);
        }
        const base=models[0];
        const comparison=ref?S.compare(base,ref,d.references[idx]):null;
        if(ref) {
          const a=ref.chains.get(comparison.targetChain).residues,b=ref.chains.get(comparison.binderChain)?.residues||[];
          const structure=await v.load(coordinates(a,b,p=>p),'pdb','Reference');
          if(stale())return;
          await v.component(structure,{},'native','Reference',0x5e6e80,'cartoon',0.5);
          layer('native',t('참조','Reference'),0x5e6e80);
        }
        const colors=[0x007e84,0xc66821,0x6456a8,0x386cbe];
        let cdr=false,site=false;
        for(const [k,i] of picked.entries()) {
          if(stale())return;
          const m=models[i],name=modelLabel(d.models[i]),color=colors[k];
          const aligned=ref?S.compare(m,ref,d.references[idx]):i===0?{transform:p=>p}:S.pose(m,base);
          const structure=await v.load(coordinates(m.A,m.B,aligned.planeTransform||aligned.transform),'pdb',name);
          if(stale())return;
          const each='model'+i;
          await v.component(structure,{auth_asym_id:'A'},each,name+' · target',color,'cartoon',0.58);
          if(m.B.length)await v.component(structure,{auth_asym_id:'B'},each,name+' · VHH',color,'cartoon');
          layer(each,name,color);
          if(m.cdr) {
            const items=m.B.flatMap((r,n)=>m.cdr.has(r.label)?[{auth_asym_id:'B',auth_seq_id:n+1}]:[]);
            await v.component(structure,{items},'cdr'+i,'CDR',0x933b86,'ball-and-stick');cdr=true;
          }
          if(m.sites.size) {
            const items=[...m.sites].map(n=>({auth_asym_id:'A',auth_seq_id:n+1}));
            await v.component(structure,{items},'site'+i,'Site',0xd5335f,'ball-and-stick');site=true;
          }
        }
        if(cdr)layer('loops','CDR',0x933b86);
        if(site)layer('sites',t('관심 부위','Site'),0xd5335f);
        if(comparison?.boundary) {
          // Sample both oriented DUM planes as translucent points, keeping
          // them separate from molecular chains and the metric calculations.
          const points=ref.boundary.map(p=>({name:'GLY',atoms:new Map([['CA',p]])}));
          const plane=await v.load(coordinates(points,[],p=>p),'pdb','Membrane');
          await v.component(plane,{},'slab','Membrane',0x5087a6,'spacefill',0.15,0.3);
          layer('slab',t('막 경계','Membrane planes'),0x699ec1);
        }
        if(stale())return;
        const apply=()=>{
          for(const i of picked){visible['cdr'+i]=!!visible.loops&&visible['model'+i];visible['site'+i]=!!visible.sites&&visible['model'+i];}
          return v.layers(visible);
        };
        for(const item of items){
          const box=item.querySelector('input'),old=box.onchange;
          box.onchange=()=>{old();apply().catch(()=>{status.textContent=reason('viewer');});};
        }
        await apply();if(stale())return;
        const actions=row(button(t('전체 보기','Fit all'),()=>v.fit()));
        if(comparison?.boundary){
          const sign=Math.sign(comparison.outerZ);
          const sideView=()=>{
            if(stale())return;
            mol.plugin.canvas3d.setProps({camera:{mode:'orthographic'}});
            mol.plugin.canvas3d.requestCameraReset({durationMs:0,snapshot:(scene,camera)=>{
              const {center,radius}=scene.boundingSphereVisible;
              return camera.getInvariantFocus(center,radius,[0,0,sign],[0,sign,0]);
            }});
          };
          actions.prepend(button(t('막 옆에서 보기','Membrane side view'),sideView));
          sideView();
        }else await v.fit();
        if(stale())return;
        const png=button(t('고해상도 PNG','High-resolution PNG'),async()=>{
          png.disabled=true;
          try {
            const helper=mol.plugin.helpers.viewportScreenshot;
            helper.behaviors.values.next({...helper.values,resolution:{name:'full-hd',params:{}},format:{name:'png',params:{}}});
            helper.behaviors.cropParams.next({...helper.behaviors.cropParams.value,auto:false});
            const url=await helper.getImageDataUri();if(stale())return;
            const link=node('a');link.download='structure_comparison.png';link.href=url;link.click();
          }catch{status.textContent=reason('viewer');}finally{png.disabled=false;}
        });
        actions.append(png);
        controls.append(row(...items),actions);
        status.textContent=comparison?.boundary?t('옆에서 보면 막 바깥이 위쪽입니다. 점은 막 경계입니다.','Side view places the exterior at the top. Dots mark the membrane boundaries.'):t('표적 Cα 정렬 · 흐린 색은 표적, 진한 색은 VHH입니다.','Target Cα fit · light target, solid VHH.');
      }catch{if(!stale()){clear();status.textContent=reason('viewer');}}
    }
    const drawButton=button(t('3D 겹쳐 보기','Overlay in 3D'),draw);
    picker.onchange=()=>{clear();status.textContent='';};
    picker.append(row(drawButton));status.setAttribute('role','status');
    host.append(picker,controls,status,viewport);
  }
  function membraneSummary(host,d){
    if(!d.comparisons.some(r=>r.boundary))return;
    const box=node('section',null,'ncf-slab'),more=node('details'),limit=4;
    box.append(node('strong',t('막과의 위치','Position relative to the membrane')),
      node('p',t('두 잔기의 Cα가 모두 막 바깥에 있는 접촉을 따로 표시합니다.','Exterior contacts have both Cα atoms outside the membrane.')));
    for(const [i,r] of d.comparisons.entries()){
      const m=d.models[r.prediction],item=node('div');
      const name=engineLabel(m)+' · Seed '+(seedLabel(m)??'—');
      item.append(node('strong',name+' · '+d.references[r.reference].name+
        (d.references[r.reference].frames>1?t(' 모델 ',' model ')+r.model:'')));
      const inside=r.intrusion==null?na():r.intrusion+' / '+m.binderLength;
      if(m.sitePositions?.length)item.append(node('p',t('CDR이 닿은 관심 잔기 ','Sites touched by CDRs ')+display(m.cdrSites)+
        t(' · 그중 막 바깥 ',' · Exterior sites ')+display(r.exteriorCdrSites)));
      item.append(node('p',t('막 안의 VHH 잔기 ','VHH residues in membrane ')+inside));
      (i<limit?box:more).append(item);
    }
    if(d.comparisons.length>limit){
      more.prepend(node('summary',t('나머지 비교 보기','Show remaining comparisons')+' ('+(d.comparisons.length-limit)+')'));
      box.append(more);
    }
    host.append(box);
  }
  function render(host,result,signal){
    const d=result.checkpoint,labels=metrics(),tm=d.settings.kind==='membrane';
    const heading=s=>host.append(node('h4',s)),p=s=>host.append(node('p',s));
    const eng=t('엔진 · Seed','Engine · Seed');
    if(d.models.some(x=>x.engine==null||seedLabel(x)==null))p(t('— 표시는 엔진 또는 Seed 기록이 없다는 의미입니다.','A dash marks unrecorded engine or Seed information.'));
    const dl=button(t('비교 Excel','Comparison Excel'),async()=>{
      dl.disabled=true;
      try{const blob=await workbook(d);if(!signal.aborted)save('structure_comparison.xlsx',blob);}
      catch{p(reason('workbook'));}finally{dl.disabled=false;}
    });
    host.append(row(dl,button(t('비교 JSON','Comparison JSON'),()=>save('structure_assessment.json',JSON.stringify(d,null,2)))));
    if(d.errors.length){
      const errors=node('details');
      errors.append(node('summary',t('미평가 기록','Not assessed')+' · '+d.errors.length));
      for(const e of d.errors)errors.append(node('p',[e.candidate||d.models[e.prediction]?.candidate,e.observation,d.references[e.reference]?.name,e.model,reason(e.reason)].filter(Boolean).join(' · ')));
      host.append(errors);
    }
    if(d.comparisons.length) {
      if(tm)membraneSummary(host,d);
      heading(t('참조 구조와 비교','Reference comparison'));
      p(t('RMSD가 작을수록 위치가 가깝습니다. 접촉 회복률과 DockQ는 높을수록 참조와 비슷합니다.','Lower RMSD means closer positions. Higher contact recovery and DockQ mean greater agreement.'));
      const keys=[...refKeys,...(tm?tmKeys:[])];
      const byRef=new Map();
      // Summarize each ensemble separately. A reference with more NMR
      // frames cannot outweigh a second independent reference.
      if(d.references.some(r=>r.frames>1)){
        const keys=['targetRmsd','siteRmsd',...(tm?['spanRmsd']:[]),'binderRmsd','dockQ'];
        const summary=[];
        for(const [j,ref] of d.references.entries()){
          for(const [i,model] of d.models.entries()){
            const records=d.comparisons.filter(x=>x.prediction===i&&x.reference===j);
            if(!records.length)continue;
            const spread=key=>{
              const vals=records.map(r=>r[key]).filter(Number.isFinite).sort((a,b)=>a-b);
              const n=vals.length;
              if(!n)return null;
              return display((vals[Math.floor(n/2)]+vals[Math.floor((n-1)/2)])/2)+' ('+display(vals[0])+'–'+display(vals[n-1])+') · '+n;
            };
            summary.push([modelLabel(model),ref.name,...keys.map(spread)]);
          }
        }
        p(t('참조별 중앙값 (최소–최대) · 평가한 모델 수','Median (min–max) · assessed models per reference'));
        table(host,[eng,t('참조','Reference'),...keys.map(k=>labels[k])],summary);
      }
      for(const r of d.comparisons){
        const id=JSON.stringify([r.reference,r.model]);
        if(!byRef.has(id))byRef.set(id,[]);byRef.get(id).push(r);
      }
      if(byRef.size>1)p(t('참조별로 모든 모델을 표시합니다.','All reference models are shown.'));
      let highlighted=false;
      for(const group of byRef.values()) {
        const label=referenceLabel(d,group[0]),best={};
        const head=[eng,t('비교 범위','Scope'),...keys.map(k=>labels[k])];
        if(byRef.size===1){
          keys.forEach((key,k)=>{
            if(!['targetRmsd','siteRmsd','binderRmsd','dockQ','fnat','spanRmsd'].includes(key))return;
            const values=group.map(r=>r[key]).filter(Number.isFinite);
            if(values.length<2||new Set(values).size===1)return;
            best[k+2]=['fnat','dockQ'].includes(key)?Math.max(...values):Math.min(...values);highlighted=true;
          });
          p(label);
          table(host,head,group.map(r=>[modelLabel(d.models[r.prediction]),scope(r),...keys.map(k=>r[k])]),best);
        }
      }
      if(byRef.size>1)table(host,[eng,t('참조 · 모델','Reference · model'),t('범위','Scope'),...keys.map(k=>labels[k])],
        [...byRef.values()].flatMap(g=>g.map(r=>[modelLabel(d.models[r.prediction]),referenceLabel(d,r),scope(r),...keys.map(k=>r[k])])));
      if(highlighted)p(t('◆ 같은 참조에서 지표별로 가장 가까운 값입니다.','◆ Closest agreement per metric for this reference.'));
      if(d.comparisons.some(x=>x.scope==='target'))p(t('VHH가 다르면 참조 VHH 체인을 직접 지정해 표적 접촉 위치만 비교하세요.','For a different VHH, select its reference chain to compare target footprints only.'));
    } else if(!d.references.length)p(t('참조가 없어 예측 간 차이와 접촉만 표시합니다.','Without a reference, only prediction differences and contacts are shown.'));
    if(d.poses.length) {
      heading(t('같은 서열의 예측 간 차이','Differences between predictions of the same sequence'));
      table(host,[eng,t('비교 모델','Compared to'),...poseKeys.map(k=>labels[k])],d.poses.map(r=>[modelLabel(d.models[r.left]),modelLabel(d.models[r.right]),...poseKeys.map(k=>r[k])]));
    }
    heading(t('모델별 접촉','Contacts by model'));
    const mk=[...modelKeys,...(tm?zoneKeys:[])];
    table(host,[eng,...mk.map(k=>labels[k])],d.models.map(m=>[modelLabel(m),...mk.map(k=>m[k])]));
    p(t('5 Å 이내의 잔기 쌍을 셉니다. CDR 비율은 전체 접촉 쌍 중 CDR이 차지하는 몫입니다.','Residue pairs within 5 Å. CDR fraction counts pairs, not surface area.'));
    if(tm)p(t('내·외측 구간은 서열 기준입니다. 막 경계와 외측 방향이 확인된 경우에만 3D 위치를 표시합니다.','Segments follow sequence topology. Spatial counts require verified membrane boundaries and orientation.'));
    overlay(host,result,signal);
  }

  const instances=new WeakMap(),preferences=new WeakMap();
  const initial=()=>({kind:'unspecified',start:'',end:'',outside:'',sites:'',refs:[],id:''});
  function positions(s){
    const result=new Set();
    for(const term of s.trim().replace(/[–—]/g,'-').split(/[\s,]+/).filter(Boolean)) {
      if(!/^[1-9]\d{0,5}(-[1-9]\d{0,5})?$/.test(term))throw Error('sites');
      const [a,b=a]=term.split('-').map(Number);
      if(a>b||b>50000)throw Error('sites');
      for(let i=a;i<=b;i++)result.add(i);
    }
    return [...result].sort((a,b)=>a-b);
  }
  function unmount(host){
    if(!host)return;
    instances.get(host)?.();instances.delete(host);host.replaceChildren();
  }
  function mount(host,config={}) {
    if(!host)return ()=>{};
    unmount(host);
    if(!document.querySelector('style[data-ncf-comparison]')){
      const sheet=node('style',style);sheet.dataset.ncfComparison='';document.head.append(sheet);
    }
    const setup=!config.data,scope=config.scope||'',prev=preferences.get(host);
    const form=prev?.scope===scope?prev.form:initial();
    preferences.set(host,{form,scope});
    const shell=node('details',null,'ncf-panel'),title=node('summary'),body=node('div',null,'ncf-body');
    shell.dataset.i18nIgnore='';shell.append(title,body);host.append(shell);
    let controller=null,output=null,displayController=null,alive=true,openBefore=false;
    const status=node('p'),results=node('div');status.setAttribute('role','status');
    function reset(){
      controller?.abort();displayController?.abort();controller=null;output=null;
      results.replaceChildren();status.textContent='';status.className='';
    }
    const showError=e=>{if(alive){status.className='ncf-error';status.textContent=reason(e.message);}};
    function displayResult(){
      displayController?.abort();displayController=new AbortController();
      results.replaceChildren();render(results,output,displayController.signal);
    }
    function settings() {
      const tm=form.kind==='membrane';
      const start=tm&&form.start?Number(form.start):null,end=tm&&form.end?Number(form.end):null;
      if(tm&&(start||end)&&!(Number.isInteger(start)&&Number.isInteger(end)&&start>=1&&end>start))throw Error('span');
      return {kind:form.kind,start,end,outside:tm?form.outside:'',sites:positions(form.sites)};
    }
    async function addReference(name,content,source='local',opts={}) {
      const frames=S.parse(content),sha256=await S.sha(content);
      if(!alive)return;
      if(opts.sha256&&sha256!==opts.sha256)throw Error('referenceHash');
      const ids=[...frames[0].chains.keys()];
      if(form.refs.length>=12||form.refs.reduce((n,r)=>n+r.content.length,0)+content.length>64*1024*1024)throw Error('size');
      form.refs.push({name:String(name),content,source,ids,sha256,frames:frames.length,hasBoundary:!!frames[0].boundary.length,
        target:ids.includes(opts.target)?opts.target:'',binder:ids.includes(opts.binder)?opts.binder:'',oriented:opts.oriented===true&&!!frames[0].boundary.length});
    }
    function draw(){
      if(!alive)return;
      const active=!!controller;const lang=document.documentElement.lang;
      title.textContent=setup?t('구조 비교 설정 (선택)','Structure comparison settings (optional)'):t('구조 비교','Compare structures')+' · '+config.data.candidate_id;
      body.replaceChildren();
      const note=node('p',setup?t('설정 파일을 저장한 뒤 결과에서 열어 주세요. 예측 입력과 별도로 사용합니다.','Save these settings and open them in Results. They stay separate from prediction inputs.'):t('같은 서열의 저장된 예측을 비교합니다. 참조 파일은 이 창에서만 읽습니다.','Compare saved predictions of the same sequence. Reference files stay in this window.'));
      body.append(note);
      const fields=node('div');
      function bind(control,key,refresh=false,obj=form) {
        control.addEventListener(control.tagName==='SELECT'||control.type==='checkbox'?'change':'input',()=>{
          reset();obj[key]=control.type==='checkbox'?control.checked:control.value;if(refresh)draw();
        });return control;
      }
      const kind=bind(select([['unspecified',t('미지정','Unspecified')],['general',t('일반 단백질','General protein')],['membrane',t('막단백질','Membrane protein')]],form.kind),'kind',true);
      const sites=bind(input('text',form.sites,t('비우면 저장된 결합 부위','Use saved sites if blank')),'sites');
      fields.append(row(label(t('표적 유형','Target type'),kind),label(t('관심 잔기 (예 25–29)','Site positions (e.g. 25–29)'),sites)));
      if(form.kind==='membrane') {
        const start=bind(input('number',form.start),'start'),end=bind(input('number',form.end),'end');
        start.min=end.min='1';
        const outside=bind(select([['',t('모름','Unknown')],['N',t('N 말단','N-terminus')],['C',t('C 말단','C-terminus')]],form.outside),'outside');
        fields.append(row(label(t('막관통 시작','TM start'),start),label(t('막관통 끝','TM end'),end),label(t('세포 밖 말단','Exterior terminus'),outside)));
      }
      fields.append(node('p',t('번호는 예측 표적의 첫 잔기부터 1로 셉니다.','Positions start at 1 in the predicted target.')));
      const local=input('file');local.multiple=true;local.accept='.pdb,.cif,.mmcif,.ent,.json';
      local.onchange=async()=>{
        const files=Array.from(local.files);reset();local.disabled=true;
        const previous={...form,refs:form.refs.slice()};
        try {
          for(const file of files){
            if(file.size>96*1024*1024)throw Error('size');
            const text=await file.text();if(!alive)return;
            if(file.name.toLowerCase().endsWith('.json')){
              const doc=JSON.parse(text);
              if(files.length!==1||doc.version!==S.version||!doc.settings||!Array.isArray(doc.references)||!doc.references.every(r=>typeof r.content==='string'))throw Error('state');
              const p=doc.settings;
              if(!['general','membrane','unspecified'].includes(p.kind)||!['N','C',''].includes(p.outside)||!Array.isArray(p.sites))throw Error('state');
              Object.assign(form,{kind:p.kind,start:p.start||'',end:p.end||'',outside:p.outside,sites:p.sites.join(','),refs:[]});
              settings();
              for(const r of doc.references)await addReference(r.name,r.content,r.source,r);
            }else await addReference(file.name,text);
          }
        }catch(e){Object.assign(form,previous);showError(e);}
        draw();
      };
      fields.append(row(label(t('참조 파일 또는 설정 열기','Open reference files or settings'),local)));
      if(config.fetchPdb){
        const id=bind(input('text',form.id,'4KRL'),'id');id.maxLength=4;
        const add=button(t('PDB 불러오기','Load PDB'),async()=>{
          const code=id.value.trim().toUpperCase();
          if(!/^[0-9][A-Z0-9]{3}$/.test(code)){showError(Error('pdb'));return;}
          reset();add.disabled=true;status.textContent=t('참조를 불러옵니다.','Loading reference…');
          try{
            const content=await config.fetchPdb(code);
            if(!alive)return;
            await addReference(code,content,'https://files.rcsb.org/download/'+code+'.cif');form.id='';reset();draw();
          }catch{showError(Error('pdb'));}finally{add.disabled=false;}
        });
        fields.append(row(label(t('PDB ID (RCSB 조회)','PDB ID (RCSB lookup)'),id),add));
      }
      for(const [i,r] of form.refs.entries()){
        const entries=[['',t('자동','Auto')],...r.ids.map(id=>[id,id])];
        const line=row(node('strong',r.name+' · '+r.frames+' '+t('모델',r.frames===1?'model':'models')),
          label(t('참조 표적 체인','Reference target'),bind(select(entries,r.target),'target',false,r)),
          label(t('참조 VHH 체인','Reference VHH'),bind(select(entries,r.binder),'binder',false,r)),
          button(t('제거','Remove'),()=>{reset();form.refs.splice(i,1);draw();}));
        fields.append(line);
        if(form.kind==='membrane'&&r.hasBoundary) {
          const box=input('checkbox');box.checked=r.oriented;
          fields.append(row(label(t('막 방향과 DUM 경계를 확인했습니다.','I verified membrane orientation and DUM boundaries.'),bind(box,'oriented',false,r))));
        }
      }
      const exportSettings=button(t('설정 저장','Save settings'),()=>{
        try{save('structure_settings.json',JSON.stringify({version:S.version,settings:settings(),references:form.refs}));}catch(e){showError(e);}
      });
      const clearBtn=button(t('초기화','Reset'),()=>{reset();Object.assign(form,initial());draw();});
      const actions=row(exportSettings,clearBtn);
      if(!setup){
        const run=button(t('저장 구조 비교','Compare saved structures'),async()=>{
          reset();const ac=new AbortController();controller=ac;draw();
          try{
            const first={...config.data,sequence:config.sequence};
            const entries=S.candidates(first,config.rows||[],config.entries||[]);
            const inputs=[first,...entries.map(entry=>({entry,load:async()=>{
              const data=await config.load(entry);
              return {...data,sequence:config.rows.find(r=>r.candidate_id===entry.candidate_id)?.sequence};
            }}))];
            const out=await S.run({inputs,observations:config.observations||[],references:form.refs,settings:settings(),source:config.source,signal:ac.signal,
              progress:(n,total)=>{if(!ac.signal.aborted)status.textContent=t('비교 중 ','Comparing ')+n+' / '+total;}});
            if(ac.signal.aborted||!alive)return;
            output=out;status.textContent='';
          }catch(e){if(!ac.signal.aborted)showError(e);}
          finally{if(controller===ac){controller=null;draw();}}
        });
        run.className='ncf-action';actions.prepend(run);
      }
      if(active){
        for(const n of [...fields.querySelectorAll('input,select,button'),...actions.querySelectorAll('button')])n.disabled=true;
        actions.append(button(t('비교 취소','Cancel comparison'),()=>{reset();draw();}));
      }
      body.append(fields,actions);
      if(form.refs.length)body.append(node('p',t('설정 파일에는 선택한 참조 좌표가 포함됩니다.','Saved settings include the selected reference coordinates.')));
      body.append(status,results);
      if(output)displayResult();
      shell.lang=lang;
    }
    const observer=new MutationObserver(()=>{if(shell.lang!==document.documentElement.lang)draw();});
    observer.observe(document.documentElement,{attributes:true,attributeFilter:['lang']});
    const cleanup=()=>{alive=false;reset();observer.disconnect();};
    instances.set(host,cleanup);
    shell.ontoggle=()=>{if(shell.open&&!openBefore){draw();openBefore=true;}};
    draw();
    return ()=>{if(instances.get(host)===cleanup)unmount(host);};
  }
  globalThis.NanoCoFoldComparison=Object.freeze({mount,unmount,workbook});
})();
