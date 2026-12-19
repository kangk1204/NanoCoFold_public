/* CPU-only comparisons of saved coordinates. No predictor, network, or DOM dependencies. */
(() => {
  'use strict';
  const aa = Object.fromEntries('ALA ARG ASN ASP CYS GLN GLU GLY HIS ILE LEU LYS MET PHE PRO SER THR TRP TYR VAL'.split(' ').map((key,i)=>[key,'ARNDCQEGHILKMFPSTWYV'[i]]));
  aa.MSE = 'M';
  const check = (ok,message) => { if (!ok) throw Error(message); };
  const hasAtoms=rs=>rs.length>0&&rs.every(r=>r.atoms.has('N')&&r.atoms.has('C')&&r.atoms.has('O'));
  const seq = residues => residues.map(r=>aa[r.name] || '?').join('');
  const blank = v => v === '.' || v === '?' || v == null ? '' : v;
  // mmCIF loop values may wrap across lines or use quoted / multiline fields.
  function* tokens(lines) {
    for (let n=0;n<lines.length;n++) {
      const line=lines[n];
      if (line.startsWith(';')) {
        const start=n;
        while (++n<lines.length && !lines[n].startsWith(';')) {}
        check(n<lines.length,'invalidCif');
        yield {s:lines.slice(start,n).join('\n').slice(1),q:true}; continue;
      }
      let i=0;
      while(i<line.length) {
        if (/\s/.test(line[i])) { i++; continue; }
        if (line[i]==='#') break;
        const quote="'\"".includes(line[i]) ? line[i++] : '';
        const j=i;
        if(quote) {
          while(i<line.length && !(line[i]===quote && (i+1===line.length || /\s/.test(line[i+1])))) i++;
          check(i<line.length,'invalidCif');
        } else while(i<line.length && !/\s/.test(line[i])) i++;
        yield {s:line.slice(j,i),q:!!quote}; if(quote)i++;
      }
    }
  }
  function cifRows(lines,emit) {
    const it=tokens(lines), next=()=>it.next().value;
    const control=t=>t&&!t.q&&/^(_|loop_$|stop_$|save_|global_|data_)/i.test(t.s);
    let t=next(), blocks=0;
    while(t) {
      if(!t.q && /^data_/i.test(t.s)) check(++blocks===1,'multipleBlocks');
      if(t.q || t.s.toLowerCase()!=='loop_') {t=next();continue;}
      const keys=[];t=next();
      while(t&&!t.q&&t.s.startsWith('_')) {keys.push(t.s.toLowerCase());t=next();}
      check(keys.length>0 && keys.length<=512,'invalidCif');
      const group=keys[0].split('.')[0], wanted=['_atom_site','_entity_poly_seq'].includes(group);
      while(t&&!control(t)) {
        const row=Object.create(null);
        for(const k of keys) {
          check(t&&!control(t),'invalidCif');
          if(wanted)row[k.slice(group.length+1)]=blank(t.s);
          t=next();
        }
        if(wanted)emit(group,row);
      }
    }
  }
  function parse(content) {
    check(typeof content==='string' && content.length<=32*1024*1024,'size');
    const lines=content.replace(/^\uFEFF/,'').split(/\r?\n/), models=new Map(), polymer=new Map();
    let count=0;
    function atom(model,chain,num,ins,name,atomName,element,alt,x,y,z,entity,idx,het) {
      if(alt && alt!=='A' && alt!=='1') return;
      if(het && name!=='MSE' && name!=='DUM') return;
      if(/^(H|D)$/i.test(element) || (!element && /^\d*[HD]/.test(atomName))) return;
      const p=[x,y,z].map(Number);
      check([x,y,z].every(v=>v!=null&&String(v).trim()) && p.every(v=>Number.isFinite(v)&&Math.abs(v)<1e6),'invalidCoordinates');
      check(++count<=400000 && models.size<=200,'size');
      if(!models.has(model))models.set(model,{model,chains:new Map(),boundary:[]});
      const m=models.get(model);
      if(name==='DUM'){ if(['O','N'].includes(atomName))m.boundary.push(p); return; }
      if(!chain || !num || !atomName)return;
      if(!m.chains.has(chain))m.chains.set(chain,{id:chain,residues:new Map(),entity});
      const c=m.chains.get(chain), label=chain+':'+num+(ins||'');
      if(!c.residues.has(label))c.residues.set(label,{name,label,idx:Number(idx)||null,atoms:new Map()});
      const r=c.residues.get(label);
      check(r.name===name && !r.atoms.has(atomName),'ambiguousCoordinates');
      r.atoms.set(atomName,p);
    }
    if(lines.some(l=>/^_atom_site\./i.test(l.trim()))) {
      cifRows(lines,(group,r)=>{
        if(group==='_entity_poly_seq') {
          if(!polymer.has(r.entity_id))polymer.set(r.entity_id,[]);
          const a=polymer.get(r.entity_id), i=Number(r.num)-1;
          check(Number.isInteger(i)&&i>=0&&i<100000,'invalidCif');
          a[i]=a[i]?'?':aa[r.mon_id]||'?'; return;
        }
        atom(r.pdbx_pdb_model_num||'1',r.auth_asym_id||r.label_asym_id,r.auth_seq_id||r.label_seq_id,
          r.pdbx_pdb_ins_code,r.label_comp_id||r.auth_comp_id,r.label_atom_id||r.auth_atom_id,
          r.type_symbol,r.label_alt_id,r.cartn_x,r.cartn_y,r.cartn_z,r.label_entity_id,r.label_seq_id,r.group_pdb==='HETATM');
      });
    } else {
      let model='1';
      for(const l of lines) {
        const key=l.slice(0,6).trim();
        if(key==='MODEL')model=l.slice(6).trim();
        if(key==='SEQRES') {
          const id=l[11]; if(!polymer.has(id))polymer.set(id,[]);
          polymer.get(id).push(...l.slice(19,70).trim().split(/\s+/).map(x=>aa[x]||'?'));
        }
        if(key==='ATOM'||key==='HETATM')atom(model,l[21],l.slice(22,26).trim(),l[26].trim(),l.slice(17,20).trim(),
          l.slice(12,16).trim(),l.slice(76,78).trim(),l[16].trim(),l.slice(30,38),l.slice(38,46),l.slice(46,54),l[21],null,key==='HETATM');
      }
    }
    for(const m of models.values()) {
      for(const [id,c] of m.chains) {
        c.residues=[...c.residues.values()].filter(r=>r.atoms.has('CA'));
        if(!c.residues.length){m.chains.delete(id);continue;}
        c.sequence=seq(c.residues);
        c.full=polymer.get(c.entity)?.join('')||c.sequence;
        for(const r of c.residues)r.ca=r.atoms.get('CA');
      }
      check(m.chains.size,'coordinates');
    }
    check(models.size>0,'coordinates');return [...models.values()];
  }

  const sub=(a,b)=>a.map((v,i)=>v-b[i]), dot=(a,b)=>a.reduce((s,x,i)=>s+x*b[i],0);
  const cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];
  const mean=points=>[0,1,2].map(i=>points.reduce((s,p)=>s+p[i],0)/points.length);
  const dist2=(p,q)=>(p[0]-q[0])**2+(p[1]-q[1])**2+(p[2]-q[2])**2;
  const rms=(pairs,transform)=>pairs.length ? Math.sqrt(pairs.reduce((s,[p,q])=>s+dist2(transform(p),q),0)/pairs.length) : null;
  // Horn quaternion fit. Diagonalise the symmetric 4x4 matrix by Jacobi
  // rotations, retaining the largest algebraic eigenvalue (not magnitude).
  function fit(pairs) {
    check(pairs.length>=3,'alignment');
    const [p,q]=[0,1].map(k=>pairs.map(a=>a[k])),u=mean(p),v=mean(q);
    for(const points of [p,q]) {
      const delta=points.map(x=>sub(x,points[0])),axis=delta.find(x=>dot(x,x)>1e-9);
      check(axis&&delta.some(x=>Math.hypot(...cross(x,axis))>1e-6),'alignment');
    }
    const [[a,b,c],[d,e,f],[g,h,i]]=[0,1,2].map(j=>[0,1,2].map(k=>
      pairs.reduce((s,[x,y])=>s+(x[j]-u[j])*(y[k]-v[k]),0)));
    const A=[[a+e+i,f-h,g-c,b-d],[f-h,a-e-i,b+d,c+g],[g-c,b+d,e-a-i,f+h],[b-d,c+g,f+h,i-a-e]];
    const I=[0,1,2,3],V=I.map(j=>I.map(k=>+(j===k)));
    for(let iter=0;iter<80;iter++) {
      let m=0,n=1;
      for(const j of I)for(const k of I)if(j<k&&Math.abs(A[j][k])>Math.abs(A[m][n])){m=j;n=k;}
      if(Math.abs(A[m][n])<1e-12)break;
      const theta=Math.atan2(2*A[m][n],A[n][n]-A[m][m])/2,s=Math.sin(theta),t=Math.cos(theta);
      function rotate(row){const x=row[m],y=row[n]; row[m]=t*x-s*y;row[n]=s*x+t*y;}
      V.forEach(rotate);A.forEach(rotate);
      for(const j of I){const x=A[m][j],y=A[n][j];A[m][j]=t*x-s*y;A[n][j]=s*x+t*y;}
    }
    const k=I.reduce((best,j)=>A[j][j]>A[best][best]?j:best,0), [w,x,y,z]=V.map(row=>row[k]);
    const R=[[1-2*y*y-2*z*z,2*(x*y-z*w),2*(x*z+y*w)],[2*(x*y+z*w),1-2*x*x-2*z*z,2*(y*z-x*w)],
      [2*(x*z-y*w),2*(y*z+x*w),1-2*x*x-2*y*y]];
    return point=>R.map((r,j)=>dot(r,sub(point,u))+v[j]);
  }

  function pairs(a,b,cutoff=5) {
    const result=[], d=cutoff**2;
    const bounds=rs=>rs.map(r=>Math.sqrt(Math.max(...[...r.atoms.values()].map(p=>dist2(p,r.ca)))));
    const ra=bounds(a),rb=bounds(b);
    check(a.length*b.length<10000000,'size');
    for(let i=0;i<a.length;i++)for(let j=0;j<b.length;j++) {
      if(dist2(a[i].ca,b[j].ca)>(ra[i]+rb[j]+cutoff)**2)continue;
      search: for(const p of a[i].atoms.values())for(const q of b[j].atoms.values())
        if(dist2(p,q)<=d){result.push([i,j]);break search;}
    }
    return result;
  }

  function dihedral(a,b,c,d) {
    if(!a||!b||!c||!d||[dist2(a,b),dist2(b,c),dist2(c,d)].some(v=>v>4 || v<0.01))return null;
    const x=sub(b,a),y=sub(c,b),z=sub(d,c),n=cross(x,y),m=cross(y,z);
    if(Math.hypot(...n)*Math.hypot(...m)<1e-10)return null;
    return Math.atan2(dot(n,z)*Math.hypot(...y),dot(n,m))*180/Math.PI;
  }
  function helix(residues,start,end) {
    let alpha=0;
    for(let k=start-1;k<end;k++) {
      const r=residues[k]?.atoms;
      if(!r)return null;
      const phi=dihedral(residues[k-1]?.atoms.get('C'),r.get('N'),r.get('CA'),r.get('C'));
      const psi=dihedral(r.get('N'),r.get('CA'),r.get('C'),residues[k+1]?.atoms.get('N'));
      if(phi==null||psi==null)return null;
      if(phi>=-100&&phi<=-35&&psi>=-80&&psi<=-5)alpha++;
    }
    return alpha;
  }
  function model(data,settings={}) {
    const structures=parse(data.content);
    check(structures.length===1,'multiplePredictions');
    const {chains}=structures[0],target=chains.get(data.target_chain),binder=chains.get(data.binder_chain);
    check(target&&(!data.binder_chain||binder)&&binder!==target,'chains');
    for(const c of [target,binder].filter(Boolean)) {
      check(!c.sequence.includes('?')&&c.sequence===c.full,'incomplete');
      const recorded=data.chains?.find(r=>r.id===c.id)?.residues;
      if(recorded?.length)check(seq(recorded)===c.sequence && recorded.every((r,i)=>r.label===c.residues[i].label),'chainIdentity');
    }
    if(binder && data.sequence)check(data.sequence===binder.sequence,'sequence');
    const A=target.residues,B=binder?.residues||[];
    const {kind,start,end,outside}=settings,tm=kind==='membrane'&&(start||end);
    if(tm)check(Number.isInteger(start)&&Number.isInteger(end)&&start>=1&&start<end&&end<=A.length,'span');
    const indices=new Map(A.map((r,i)=>[r.label,i]));
    const sites=settings.sites?.length ? new Set(settings.sites.map(n=>n-1)) : new Set((data.hotspots||[]).map(k=>indices.get(k)));
    check([...sites].every(i=>Number.isInteger(i)&&i>=0&&i<A.length),'sites');
    const ranges=['CDR1','CDR2','CDR3'].map(name=>data.cdr?.ranges?.[name]?.labels);
    const valid=ranges.every(r=>Array.isArray(r)&&r.length&&r.every(label=>B.some(x=>x.label===label)));
    const cdr=valid ? new Set(ranges.flat()) : null;
    const available=binder&&hasAtoms(A)&&hasAtoms(B);
    const contacts=available?pairs(A,B):[];
    const cdrContacts=cdr&&available?contacts.filter(([,j])=>cdr.has(B[j].label)):null;
    const zone=i=>i+1<start?'N':i+1>end?'C':'TM';
    const classified=tm&&['N','C'].includes(outside)&&available;
    const diagnostics={
      targetLength:A.length,binderLength:B.length||null,contacts:available?contacts.length:null,
      cdrPairs:cdrContacts?.length??null,frameworkPairs:cdrContacts?contacts.length-cdrContacts.length:null,
      cdrFraction:cdr&&contacts.length?cdrContacts.length/contacts.length:null,
      sitePositions:[...sites].map(i=>i+1),
      cdrSites:cdrContacts&&sites.size?[...new Set(cdrContacts.filter(([i])=>sites.has(i)).map(([i])=>i+1))]:null,
      alpha:tm?helix(A,start,end):null,span:tm?end-start+1:null,
      outsideSequencePairs:classified?contacts.filter(([i])=>zone(i)===outside).length:null,
      insideSequencePairs:classified?contacts.filter(([i])=>zone(i)!==outside&&zone(i)!=='TM').length:null,
      tmPairs:tm&&available?contacts.filter(([i])=>zone(i)==='TM').length:null,
    };
    return {target,binder,A,B,cdr,sites,contacts,diagnostics,settings,tm};
  }

  function match(original,ref,fragment) {
    if(!original||!ref||ref.sequence.includes('?'))return null;
    const want=original.sequence, have=ref.sequence;
    const identical=ref.full===want;
    // Use polymer indices only if they agree with the complete declared sequence.
    if(identical && ref.residues.every(r=>r.idx&&aa[r.name]===want[r.idx-1])) {
      const rows=ref.residues.map(r=>[r.idx-1,r]);
      if(rows.every(([i],n)=>!n||i>rows[n-1][0]))return {identical,rows,chain:ref.id};
    }
    if(!identical&&!fragment)return null;
    // Fragment alignment is target-only. Allow short terminal expression tags,
    // never an internal substitution or a repeated/ambiguous sequence match.
    const found=[];
    for(let trim=0;trim<=(identical?0:4);trim++) {
      if(trim&&have.length-trim<12)break;
      for(let left=0;left<=trim;left++) {
        const peptide=have.slice(left,have.length-trim+left);
        const k=want.indexOf(peptide);
        if(k<0)continue;
        if(k!==want.lastIndexOf(peptide))return null;
        if(!identical&&peptide.length<Math.min(12,want.length))continue;
        found.push({identical,rows:ref.residues.slice(left,left+peptide.length).map((r,j)=>[j+k,r]),chain:ref.id});
      }
      if(found.length)return found.length===1?found[0]:null;
    }
    return null;
  }
  function backbone(pairs) {
    const out=[];
    for(const [a,b] of pairs)for(const key of ['N','CA','C','O']) {
      if(!a.atoms.has(key)||!b.atoms.has(key))return [];
      out.push([a.atoms.get(key),b.atoms.get(key)]);
    }
    return out;
  }
  function complexMetrics(out,predA,predB,refA,refB) {
    if(![predA,predB,refA,refB].every(hasAtoms))return;
    const native=pairs(refA,refB),pred=pairs(predA,predB);
    out.nativePairs=native.length;out.predictedPairs=pred.length;
    if(!native.length)return;
    const observed=new Set(pred.map(String));
    out.recovered=native.filter(pair=>observed.has(String(pair))).length;
    out.fnat=out.recovered/native.length;
    const near=pairs(refA,refB,10);
    const ai=new Set(near.map(p=>p[0])),bi=new Set(near.map(p=>p[1]));
    const a=refA.map((r,i)=>[predA[i],r]),b=refB.map((r,i)=>[predB[i],r]);
    const inter=backbone([...a.filter((_,i)=>ai.has(i)),...b.filter((_,i)=>bi.has(i))]);
    const [receptor,ligand]=a.length>=b.length?[backbone(a),backbone(b)]:[backbone(b),backbone(a)];
    if(!inter.length||!receptor.length||!ligand.length)return;
    try {
      out.iRmsd=rms(inter,fit(inter));out.lRmsd=rms(ligand,fit(receptor));
      // Basu & Wallner (2016) doi:10.1371/journal.pone.0161879
      out.dockQ=(out.fnat+1/(1+(out.iRmsd/1.5)**2)+1/(1+(out.lRmsd/8.5)**2))/3;
    } catch(e) {if(e.message!=='alignment')throw e;}
  }
  function membrane(out,m,byIndex,ref,oriented) {
    if(!m.tm)return;
    const {start,end,outside}=m.settings;
    out.referenceAlpha=helix(m.A.map((_,i)=>byIndex.get(i)),start,end);
    const mapped=[];
    for(let i=start-1;i<end;i++) {
      if(!byIndex.has(i))return;
      mapped.push([m.A[i].ca,byIndex.get(i).ca]);
    }
    const tmFit=fit(mapped);out.spanRmsd=rms(mapped,tmFit);
    if(!oriented||!['N','C'].includes(outside)||!m.binder)return;
    // Opt-in only for a reference already oriented in the membrane frame.
    // Refuse missing, tilted or inconsistent dummy planes.
    const zs=ref.boundary.map(p=>p[2]);
    const lo=zs.filter(x=>x<0),hi=zs.filter(x=>x>0);
    if(lo.length<3||hi.length<3||lo.length+hi.length!==zs.length)return;
    const limits=[lo,hi].map(l=>l.reduce((a,b)=>a+b,0)/l.length);
    if([lo,hi].some((g,i)=>g.some(z=>Math.abs(z-limits[i])>.25)))return;
    const [bottom,top]=limits,n=byIndex.get(start-1).ca[2],c=byIndex.get(end-1).ca[2];
    if(n*c>=0)return;
    const positive=(outside==='N'?n:c)>0;
    const side=z=>z>top?1:z<bottom?-1:0;
    out.boundary=[bottom,top];out.outerZ=positive?top:bottom;
    out.intrusion=m.B.filter(r=>side(tmFit(r.ca)[2])===0).length;
    // Cα traces still have a membrane frame even without heavy-atom contacts.
    Object.defineProperty(out,'planeTransform',{value:tmFit});
    const sideOf=([i])=>side(tmFit(m.A[i].ca)[2])*(positive?1:-1);
    if(m.diagnostics.contacts==null)return;
    out.exteriorPairs=m.contacts.filter(x=>sideOf(x)===1).length;
    out.interiorPairs=m.contacts.filter(x=>sideOf(x)===-1).length;
    if(m.cdr&&m.sites.size) {
      const pairs=m.contacts.filter(([i,j])=>m.sites.has(i)&&m.cdr.has(m.B[j].label)&&
        sideOf([i])===1&&side(tmFit(m.B[j].ca)[2])===(positive?1:-1));
      out.exteriorCdrSitePairs=pairs.length;
      out.exteriorCdrSites=[...new Set(pairs.map(([i])=>i+1))].sort((a,b)=>a-b);
    }
  }
  function compare(m,ref,options={}) {
    const chains=[...ref.chains.values()], possible=chains.filter(c=>!options.target||c.id===options.target)
      .map(c=>match(m.target,c,true)).filter(Boolean);
    check(possible.length===1,possible.length?'ambiguous':'noTarget');
    const t=possible[0], byIndex=new Map(t.rows);
    const matches=chains.filter(c=>c.id!==t.chain&&(!options.binder||c.id===options.binder)).map(c=>match(m.binder,c,false)).filter(Boolean);
    check(!options.binder||chains.some(c=>c.id===options.binder&&c.id!==t.chain),'chains');
    const b=t.identical&&matches.length===1?matches[0]:null;
    const ca=t.rows.map(([i,r])=>[m.A[i].ca,r.ca]),transform=fit(ca);
    const site=t.rows.filter(([i])=>m.sites.has(i)).map(([i,r])=>[m.A[i].ca,r.ca]);
    const out={model:ref.model,scope:b?'complex':'target',targetChain:t.chain,binderChain:b?.chain??null,
      targetCount:ca.length,binderCount:b?.rows.length??0,siteCount:site.length,targetRmsd:rms(ca,transform),
      targetMapping:t.rows.map(([i,r])=>[i+1,r.label]),binderMapping:b?.rows.map(([i,r])=>[i+1,r.label])??null,
      siteRmsd:site.length===m.sites.size?rms(site,transform):null,binderRmsd:null,
      siteShared:null,siteNative:null,siteRecovery:null,sitePartner:null,
      fnat:null,dockQ:null,iRmsd:null,lRmsd:null,nativePairs:null,recovered:null,predictedPairs:null,
      referenceAlpha:null,spanRmsd:null,boundary:null,intrusion:null,exteriorPairs:null,interiorPairs:null,exteriorCdrSitePairs:null,exteriorCdrSites:null};
    if(b) {
      out.binderRmsd=rms(b.rows.map(([i,r])=>[m.B[i].ca,r.ca]),transform);
      complexMetrics(out,t.rows.map(([i])=>m.A[i]),b.rows.map(([i])=>m.B[i]),t.rows.map(([,r])=>r),b.rows.map(([,r])=>r));
    }
    // A different partner may inform the antigen footprint only. Its chain
    // must be explicitly identified, never inferred from chain order.
    const partner=ref.chains.get(b?.chain||options.binder);
    const targetRows=t.rows.map(([,r])=>r);
    if(partner&&m.diagnostics.contacts!=null&&hasAtoms(targetRows)&&hasAtoms(partner.residues)) {
      const native=new Set(pairs(targetRows,partner.residues).map(([i])=>t.rows[i][0]));
      const observed=new Set(m.contacts.map(([i])=>i));
      out.sitePartner=partner.id;out.siteNative=native.size;
      if(native.size) {
        out.siteShared=[...native].filter(i=>observed.has(i)).length;
        out.siteRecovery=out.siteShared/native.size;
      }
    }
    membrane(out,m,byIndex,ref,options.oriented);
    Object.defineProperty(out,'transform',{value:transform});
    return out;
  }
  function pose(m,other) {
    check(m.binder&&other.binder&&m.target.sequence===other.target.sequence&&m.binder.sequence===other.binder.sequence,'sequence');
    const ca=m.A.map((r,i)=>[r.ca,other.A[i].ca]),transform=fit(ca);
    const sets=[m,other].map(x=>new Set(x.contacts.map(p=>p[0])));
    const den=new Set([...sets[0],...sets[1]]).size;
    const jaccard=den&&m.diagnostics.contacts!=null&&other.diagnostics.contacts!=null?[...sets[0]].filter(i=>sets[1].has(i)).length/den:null;
    const out={targetRmsd:rms(ca,transform),binderRmsd:rms(m.B.map((r,i)=>[r.ca,other.B[i].ca]),transform),jaccard};
    Object.defineProperty(out,'transform',{value:transform});return out;
  }
  const version='structure_assessment.v1';
  async function sha(text) {
    const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text));
    return Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,'0')).join('');
  }
  const keyOf=d=>JSON.stringify([d.candidate_id,d.observation_id??null,d.engine||d.predictor_engine||null,d.seed??null]);
  function candidates(selected,rows,entries) {
    const current=rows.find(x=>x.candidate_id===selected.candidate_id);
    const allowed=new Map(rows.filter(x=>x===current||(current?.sequence&&current.sequence===x.sequence)).map(r=>[r.candidate_id,r.sequence]));
    const keys=new Set();
    return entries.filter(entry=>{
      const key=JSON.stringify([entry.candidate_id,entry.observation_id||'']);
      if(keys.has(key)||!allowed.has(entry.candidate_id)||
         (entry.candidate_id===selected.candidate_id && (entry.observation_id||'')===(selected.observation_id||'')))return false;
      keys.add(key);return true;
    });
  }
  // Older exports copied the configured value into the structure, without
  // its source. Recover provenance only from the very same observation.
  function seedInfo(d,observations) {
    const same=observations.filter(r=>r.candidate_id===d.candidate_id);
    const engine=x=>x==='boltz'?'boltz2':x;
    const matches=d.observation_id?same.filter(r=>r.observation_id===d.observation_id)
      :same.filter(r=>engine(r.engine||r.predictor_engine)===engine(d.engine||d.predictor_engine)
        && r.seed!=null && String(r.seed)===String(d.seed));
    const record=matches.length===1?matches[0]:null;
    if(d.observation_id&&record) {
      const expected=engine(record.engine||record.predictor_engine),actual=engine(d.engine||d.predictor_engine);
      check(!expected||!actual||expected===actual,'identity');
      check(record.seed==null||record.seed===''||d.seed==null||d.seed===''||String(record.seed)===String(d.seed),'identity');
    }
    const source=record?.seed_source||d.seed_source||
      (matches.length&&matches.every(r=>r.seed_source==='config')?'config':null);
    const value=d.seed==null||d.seed===''?record?.seed:d.seed;
    const seed=value==null||value===''?null:value;
    return {seed:source==='config'?null:seed,configuredSeed:source==='config'?seed:null,seedSource:source};
  }
  async function run({inputs,observations=[],references=[],settings={},source=null,signal,progress=()=>{}}) {
    const models=[],refs=[],comparisons=[],poses=[],errors=[],seen=new Set();
    const pause=async()=>{signal?.throwIfAborted();await new Promise(resolve=>setTimeout(resolve,0));signal?.throwIfAborted();};
    const aliases=new Map();
    const checkpoint={version,source,settings,models:[],references:[],comparisons,poses,errors};
    const errorCode=e=>/^[a-zA-Z]{2,32}$/.test(e?.message)?e.message:'unavailable';
    for(const item of inputs) {
      await pause();
      const entry=item.entry||item;
      try {
        const d=typeof item.load==='function'?await item.load():item;
        check(d?.content&&d.candidate_id===entry.candidate_id&&(!entry.observation_id||d.observation_id===entry.observation_id),'identity');
        const hash=await sha(d.content),identity=keyOf(d);
        if(seen.has(identity+hash))continue;
        if(seen.has(identity))throw Error('conflict');
        const m=model(d,settings);
        if(models.length)check(models[0].target.sequence===m.target.sequence && models[0].binder?.sequence===m.binder?.sequence,'sequence');
        const info={candidate:d.candidate_id,observation:d.observation_id??null,engine:d.engine||d.predictor_engine||null,...seedInfo(d,observations),
          targetChain:m.target.id,binderChain:m.binder?.id??null,sha256:hash,rawSha256:d.raw_content?await sha(d.raw_content):null,
          frame:'display',targetSha256:await sha(m.target.sequence),binderSha256:m.binder?await sha(m.binder.sequence):null,
          cdrSource:d.cdr?.source||null,cdrLabels:m.cdr?[...m.cdr]:null,...m.diagnostics};
        seen.add(identity+hash);seen.add(identity);
        // A representative and a recorded observation may point at the
        // same stored asset. Keep each real observation and count it once.
        const aliasKey=JSON.stringify([info.candidate,info.engine,info.seed??info.configuredSeed,hash]);
        const slot=aliases.get(aliasKey);
        if(slot!=null) {
          const prev=checkpoint.models[slot];
          if(!info.observation)continue;
          if(!prev.observation){checkpoint.models[slot]=info;models[slot]=m;continue;}
        }
        aliases.set(aliasKey,models.length);
        models.push(m);checkpoint.models.push(info);
      }catch(e) {
        if(!models.length)throw e;
        errors.push({candidate:entry.candidate_id,observation:entry.observation_id??null,reason:errorCode(e)});
      }
      progress(models.length,inputs.length);
    }
    check(models.length,'coordinates');
    for(const r of references) {
      await pause();
      const hash=await sha(r.content);
      if(r.sha256)check(hash===r.sha256,'referenceHash');
      const frames=parse(r.content);
      const info={name:r.name,source:r.source||'local',sha256:hash,target:r.target||null,binder:r.binder||null,oriented:r.oriented===true,frames:frames.length};
      checkpoint.references.push(info);refs.push(frames);
    }
    let done=0;
    const total=models.length*refs.reduce((n,f)=>n+f.length,0);
    for(const [i,m] of models.entries()) {
      if(m.binder)for(let k=0;k<i;k++)poses.push({left:i,right:k,...pose(m,models[k])});
      for(const [j,frames] of refs.entries())for(const frame of frames) {
        if(done%8===0){await pause();progress(done,total);}
        try {
          const comparison=compare(m,frame,checkpoint.references[j]);
          comparisons.push({prediction:i,reference:j,...comparison});
        }catch(e) {
          errors.push({prediction:i,reference:j,model:frame.model,reason:errorCode(e)});
        }
        done++;
      }
    }
    signal?.throwIfAborted();
    // The checkpoint contains only results and identities, never structure text.
    checkpoint.identity=await sha(JSON.stringify([version,settings,checkpoint.models,checkpoint.references]));
    return {checkpoint,models,refs};
  }
  globalThis.NanoCoFoldAssessment=Object.freeze({version,parse,model,compare,pose,fit,helix,run,sha,candidates});
})();
