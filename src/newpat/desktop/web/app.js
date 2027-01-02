/* NewPat desktop UI. The local Python service submits analyses to the scientific engine. */
(() => {
'use strict';
const L=window.NewPatI18n,t=k=>L.t(k),$=id=>document.getElementById(id);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const clone=v=>JSON.parse(JSON.stringify(v));
const absent=v=>v===null||v===undefined||v===''||v==='NA'||v==='NaN';
const number=v=>absent(v)?null:Number.isFinite(Number(v))?Number(v):null;
const format=(v,d=5)=>number(v)===null?t('notAvailable'):new Intl.NumberFormat(L.language==='en'?'en-GB':'it-IT',{maximumFractionDigits:d}).format(Number(v));
const basename=p=>String(p||'').split(/[\\/]/).pop();
const moduleName=m=>({'dnp-call':t('genotypes')+' DNP','snp-call':t('genotypes')+' SNP',contamination:t('contamination'),cpi:t('cpi'),cpin:t('cpin'),'fetal-sex':t('fetalSex'),analysis:t('analysis')}[m]||m||'');
const icons={home:'<path d="m3 10 9-7 9 7v10H3Z"/><path d="M9 20v-7h6v7"/>',new:'<path d="M8 3v6l-4 9a2 2 0 0 0 2 3h12a2 2 0 0 0 2-3l-4-9V3M7 3h10M7 15h10"/>',archive:'<path d="M3 6h7l2 2h9v12H3ZM3 8V4h7l2 2h9v2"/>',activity:'<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',igv:'<path d="M3 5h18M3 19h18M5 9h4m2 0h6m2 0h2M3 12h6m2 0h3m2 0h3M6 15h5m2 0h8"/>',catalog:'<path d="M4 4h6a3 3 0 0 1 3 3v14a4 4 0 0 0-4-2H4ZM20 4h-4a3 3 0 0 0-3 3M20 4v15h-3a4 4 0 0 0-4 2"/>',settings:'<path d="M4 7h16M4 17h16"/><circle cx="8" cy="7" r="3"/><circle cx="16" cy="17" r="3"/>',environment:'<rect x="3" y="3" width="18" height="13" rx="2"/><path d="M9 21h6m-3-5v5M7 8l3 2-3 2m6 0h4"/>',arrow:'<path d="m9 5 7 7-7 7"/>',back:'<path d="m15 5-7 7 7 7"/>',plus:'<path d="M12 4v16M4 12h16"/>',close:'<path d="m6 6 12 12M18 6 6 18"/>',file:'<path d="M5 3h9l5 5v13H5ZM14 3v6h5M8 13h8m-8 4h5"/>',download:'<path d="M12 3v12m-5-5 5 5 5-5M4 17v4H16"/>',check:'<path d="m5 12 4 4L19 6"/>',info:'<circle cx="12" cy="12" r="9"/><path d="M12 10v7m0-10v.1"/>',stop:'<rect x="6" y="6" width="12" height="12" rx="1"/>',play:'<path d="m8 4 12 8-12 8Z"/>'};
const icon=n=>`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[n]||icons.file}</svg>`;
const nav=['home','new','activity','archive','igv','catalog','settings','environment'];
const state={view:'home',boot:null,settings:{},draft:null,step:0,source:'bam',sampleKind:'bam',preview:null,error:'',jobs:[],recentRuns:[],archiveListing:null,run:null,runId:null,runTab:'results',overview:null,files:[],module:null,entry:0,table:null,tableFile:null,tableOffset:0,tableSearch:'',allColumns:false,curves:[],curvePages:{},curveModes:{},archiveSearch:'',archivePage:0,archiveStatus:'all',archiveMarker:'all',catalogModule:'all',catalogType:'parameters',catalogSearch:'',catalogDefaults:false,preferences:null,baseline:null,environment:null,resourcePreview:null,igv:{reference:{fasta:'',index:''},tracks:[],locus:'',loaded:false},motion:true};
let igvNavigationUnsubscribe=null;
const resultCurves=window.NewPatResultCurves({
 t,esc,absent,number,format,notice,empty,button,tableView,
});
const {curveDefinition,curvePointDetails,combinedCurveScale,curveChart,showCurvePoint,curveKey}=resultCurves;
let startingDraft=null,planCheckVersion=0,demoRevision=null,cleanDraft=null;
const visibleLogs=new Map();
const pageTrail=[];
const resultSession=window.NewPatResultSession({
 state,rpc,render,rememberPage,humanError,
 dialogOpen:() => Boolean($('modal-root').innerHTML),
 selectionLost:() => toast(t('resultSelectionLost')),
});
const {currentGroup,currentEntry,runParams,loadRun,loadEntry,loadTable,refreshOpenedRun}=resultSession;

function pageLocation(){
 const page={view:state.view,scroll:window.scrollY||0};
 if(state.view==='catalog')page.catalogDefaults=state.catalogDefaults;
 if(state.view==='archive'&&!state.run){
  page.list={archivePage:state.archivePage,archiveSearch:state.archiveSearch,archiveStatus:state.archiveStatus,archiveMarker:state.archiveMarker};
 }
 if(state.view==='archive'&&state.run){
  Object.assign(page,{runId:state.runId,token:state.run.run_token,root:state.baseline?.runs_dir||state.boot.layout.runs_dir,
   tab:state.runTab,allColumns:state.allColumns,...resultSession.selection()});
  if(state.modalTable&&$('modal-root').innerHTML)page.tableDialog={id:state.modalTable.file.id,offset:state.modalTable.offset};
 }
 if(state.view==='igv'&&state.igv.loaded){
  page.viewer={...clone(state.igv.loadedSources),locus:state.igv.locus};
 }
 return page;
}
function rememberPage(){
 pageTrail.push(pageLocation());
 if(pageTrail.length>30)pageTrail.shift();
}
function forgetRunPages(id,root=state.baseline?.runs_dir||state.boot.layout.runs_dir){
 for(let index=pageTrail.length-1;index>=0;index--){
  const page=pageTrail[index];
  if(page.runId===id&&page.root===root)pageTrail.splice(index,1);
 }
}
async function restoreResultsPage(page){
 const version=resultSession.version,dialog=modalRevision;
 if(state.view!=='archive'||state.runId!==page.runId)return;
 state.runTab=page.tab;
 state.allColumns=page.allColumns;
 if(!resultSession.selectPrevious(page))return;
 if(page.module&&page.module!=='files'){
  if(!await loadEntry(page))return;
 }
 else render();
 if(version===resultSession.version&&dialog===modalRevision&&state.runTab===page.tab&&
    state.module===page.module&&page.tableDialog)
  await openFile(page.tableDialog.id,page.tableDialog.offset);
}
async function pageBack(){
 if(state.view==='new'&&state.step>0)return action('step',{index:state.step-1});
 if(state.view==='archive'&&state.run&&(state.runTab!=='results'||state.module)){
  state.runTab='results';return action('result-module',{module:''});
 }
 const page=pageTrail.pop()||{view:'home'};
 if(page.runId){
  if(page.root!==(state.baseline?.runs_dir||state.boot.layout.runs_dir))return navigate('archive',{remember:false});
  const cached=state.run?.id===page.runId&&state.run.run_token===page.token,version=resultSession.version+1;
  await navigate('archive',{remember:false,keepRun:cached});
  if(state.view!=='archive'||resultSession.version!==version)return;
  if(!cached){
   // History can refer to a different page or a run hidden by another window.
   if(!state.archiveListing?.runs?.some(run=>run.id===page.runId)){
    const match=await rpc('runs.list',{run_id:page.runId,offset:0,limit:1});
    if(resultSession.version!==version||!match.runs.some(run=>run.id===page.runId))return;
   }
   if(!await loadRun(page.runId,false,page.token))return;
  }
  await restoreResultsPage(page);
 }else{
  if(page.view==='catalog')state.catalogDefaults=page.catalogDefaults;
  if(page.list)Object.assign(state,page.list);
  if(page.viewer)await loadIgvViewer(page.viewer);
  else await navigate(page.view,{remember:false});
 }
 if(state.view===page.view)window.scrollTo?.(0,page.scroll||0);
}
let requestId=0,draftRevision=0,draftLoadVersion=0,igvLoadVersion=0,renderGeneration=0,toastTimer,pollTimer,previousFocus=null;
function experimentMessage(code,filename){
 if(typeof code!=='string')return '';
 const key='experimentError.'+code;
 const message=t(key);
 if(message===key)return '';
 if(!message.includes('{file}'))return message;
 return typeof filename==='string'&&filename?message.replace('{file}',()=>filename):'';
}
function responseError(payload,fallback){
 if(typeof payload==='string')return new Error(payload);
 const diagnostic=payload?.translations?.[L.language];
 if(payload?.code&&typeof diagnostic==='string')
  return Object.assign(new Error(diagnostic),{localized:true,code:payload.code,translations:payload.translations});
 if(payload?.filename){
  const message=experimentMessage(payload.code,payload.filename);
  if(message)return Object.assign(new Error(message),{localized:true,code:payload.code,filename:payload.filename});
 }
 const key='error.'+(payload?.code||'');
 const translated=resourceRangeError(payload?.code)||parameterError(payload?.code)||t(key);
 return Object.assign(new Error(translated!==key?translated:(payload?.message||fallback)),{code:payload?.code,localized:translated!==key});
}
function archiveChanged(params,version,method,code='archive_changed'){
 if(version!==resultSession.version)return;
 if(!params.run_token&&(method!=='runs.remove'||state.view!=='archive'||state.run))return;
 if(state.view==='archive'&&state.run&&state.run.run_token!==params.run_token)return;
 closeModal();
 resultSession.clearEntry();
 Object.assign(state,{run:null,runId:null,overview:null,files:[],module:null,archivePage:0});
 navigate('archive',{remember:false});
 toast(t('error.'+code));
}
async function rpc(method,params={}){
 const version=resultSession.version;
 if(method==='runs.table'&&!params.diagnostic&&state.runId===params.run_id){
  const file=state.files.find(f=>f.id===params.file_id);
  const expected=currentGroup()?.files?.find(f=>f.id===params.file_id)?.recorded_sha256||file?.recorded_sha256||file?.table_version;
  if(expected)params={...params,expected_version:expected};
 }
 const id=++requestId,controller=new AbortController(),timer=setTimeout(()=>controller.abort(),method==='updates.download'?7200000:method==='environment.check'?600000:['references.register','igv.prepare'].includes(method)?3600000:method.startsWith('dialog.')?600000:180000);
 try{
  const response=await fetch('../api',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({id,method,params}),signal:controller.signal,credentials:'same-origin'});
  let message;
  try{message=await response.json()}catch{throw new Error(t('connectionError'))}
  if(['archive_changed','table_changed'].includes(message.error?.code))archiveChanged(params,version,method,message.error.code);
  if(message.error)throw responseError(message.error,t('operationError'));
  if(!response.ok)throw new Error(t('connectionError'));
  return message.result??message;
 }catch(error){
  if(error.name==='AbortError'||error instanceof TypeError)throw new Error(t('connectionError'));
  throw error;
 }finally{clearTimeout(timer)}
}
window.newpatRpc=rpc;
function button(label,action,data={},kind='',ic=''){return `<button class="button ${kind}" data-action="${action}" ${Object.entries(data).map(([k,v])=>`data-${k}="${esc(v)}"`).join(' ')}>${ic?icon(ic):''}${esc(label)}</button>`}
function heading(title,subtitle='',actions='',eyebrow=''){return `<div class="page-heading"><div>${eyebrow?`<div class="eyebrow">${esc(eyebrow)}</div>`:''}<h1>${esc(title)}</h1>${subtitle?`<p>${esc(subtitle)}</p>`:''}</div>${actions?`<div class="actions">${actions}</div>`:''}</div>`}
function notice(message,type=''){return `<div class="notice ${type}" ${type==='error'?'role="alert"':''}>${esc(message)}</div>`}
function empty(title,copy='',action=''){return `<div class="empty-state"><div class="icon-box">${icon('info')}</div><h3>${esc(title)}</h3>${copy?`<p>${esc(copy)}</p>`:''}${action?`<div class="actions">${action}</div>`:''}</div>`}
function selectOptions(options,value){return options.map(([v,l])=>`<option value="${esc(v)}" ${v===value?'selected':''}>${esc(l)}</option>`).join('')}
function select(label,id,options,value,attrs=''){return `<div class="field"><label for="${id}">${esc(label)}</label><select id="${id}" class="input" ${attrs}>${selectOptions(options,value)}</select></div>`}
function input(label,id,value,attrs='',help=''){return `<div class="field"><label for="${id}">${esc(label)}</label><input id="${id}" class="input" value="${esc(value??'')}" ${attrs}>${help?`<p class="help">${esc(help)}</p>`:''}</div>`}
function fileField(label,key,value,filter='all'){return `<div class="field"><label>${esc(label)}</label><div class="file-field"><input class="input" value="${esc(value||'')}" readonly placeholder="${esc(t('chooseFile'))}" aria-label="${esc(label)}">${button(t('browse'),'choose-path',{key,filter},'small','archive')}${value?button(t('remove'),'clear-path',{key},'quiet small','close'):''}</div>${markerPanels.hint(key,value)}</div>`}
const referenceBuilds=[['file','directFasta'],['grch37','GRCh37 / hg19'],['grch38','GRCh38 / hg38'],['custom','savedCustomFasta']];
const assemblyLabel=build=>{const key=referenceBuilds.find(([id])=>id===build)?.[1];return key?.startsWith('GRCh')?key:t(key||'directFasta')};
const markerPanels=window.NewPatMarkerPanels({state,referenceForm,assemblyLabel,activeMarkers,callerRuns,basename,t,esc,select,button,notice});
const reviewFrequencies=window.NewPatFrequencyReview({state,rpc,submittedDraft,modal,t,esc,button,notice,humanError,assemblyLabel,
 currentModal:()=>modalRevision,currentDraft:()=>draftRevision});
function syncPanelPresets(){markerPanels.sync()}
const referenceForms=new WeakMap();
let referenceEntries=[],referenceListVersion=0;
const referenceDownloads=new Map(),referenceReceivers=new Map();
function referenceForm(scope){
 const owner=scope==='new'?state.draft:state.igv;
 if(!referenceForms.has(owner)){
  const saved=scope==='new'?(owner.reference_id?owner.reference_genome:null):owner.reference;
  referenceForms.set(owner,{build:saved?.build||(owner.reference_id?referenceEntries.find(e=>e.id===owner.reference_id)?.build:null)||'file',token:0});
 }
 return referenceForms.get(owner);
}
function referencePath(scope){return scope==='new'?state.draft.reference:state.igv.reference.fasta}
function setRegisteredReference(scope,entry){
 if(scope==='new'){
  state.draft.reference=entry?.fasta||null;
  delete state.draft.reference_genome;
  if(entry)state.draft.reference_id=entry.id;else delete state.draft.reference_id;
  syncPanelPresets();
  invalidate();
 }else{
  ++igvLoadVersion;
  const reference={fasta:entry?.fasta||'',index:entry?.index||''};
  if(entry?.build&&entry.build!=='custom')reference.build=entry.build;
  for(const key of ['fasta_sha256','index_sha256','gzi_sha256'])if(entry?.[key])reference[key]=entry[key];
  if(entry?.compressedIndex)reference.compressedIndex=entry.compressedIndex;
  state.igv.reference=reference;
 }
}
async function loadReferenceEntries(){
 const version=++referenceListVersion;
 const result=await rpc('references.list',{language:L.language});
 if(version===referenceListVersion)referenceEntries=result.entries||[];
}
function activeTransfer(transfer){return ['downloading','unpacking','indexing','registering'].includes(transfer?.status)}
function transferCaption(transfer){
 if(transfer?.status==='registering')return t('registeringFasta');
 if(transfer?.status!=='downloading')return t(transfer?.status==='indexing'?'indexingFasta':'unpackingFasta');
 const mib=bytes=>format(bytes/1048576,0);
 const progress=transfer.total_bytes>0?mib(transfer.received_bytes)+' / '+mib(transfer.total_bytes):mib(transfer.received_bytes);
 return t('downloadingFasta')+' · '+progress+' MiB';
}
function renderReferencePicker(scope){
 const form=referenceForm(scope),build=form.build,path=referencePath(scope);
 const options=referenceBuilds.map(([id])=>[id,assemblyLabel(id)]);
 const selector=select(t('referenceAssembly'),scope+'-reference-assembly',options,build,`data-reference-build="${scope}"`);
 let body;
 if(build==='file'){
  body=scope==='new'?fileField(t('reference'),'reference',path,'reference'):
   fileField(t('reference'),'igv-reference.fasta',path,'igv-reference')+fileField(t('fastaIndex'),'igv-reference.index',state.igv.reference.index,'fai');
 }else{
  const saved=referenceEntries.filter(e=>e.build===build),id=scope==='new'?state.draft.reference_id:null;
  const selected=saved.find(e=>e.fasta===path&&(!id||e.id===id));
  const notation={chr:'chr1',unprefixed:'1',accession:'NC_000001…'};
  const records=[['',t('selectReferenceFile')],...saved.map(e=>{
   const convention=notation[e.naming]?' ('+notation[e.naming]+')':'';
   return [e.id,e.label+convention+' · '+e.fasta+(e.available?'':' · '+t('referenceFileMissing'))];
  })];
  const original=path&&!selected;
  if(original)records.push(['original',basename(path)+' · '+path]);
  const local=saved.length||original?select(t('savedFasta'),scope+'-registered-fasta',records,selected?.id||(original?'original':''),`data-reference-entry="${scope}"`):'';
  const unavailable=original||selected&&!selected.available;
  const named=build!=='custom',ucsc=named?(build==='grch37'?'hg19':'hg38'):'';
  const transfer=referenceDownloads.get(build),active=activeTransfer(transfer);
  const downloadButton=named&&!active?button(t('downloadUCSC')+' '+ucsc,'reference-download',{scope,build},'small','download'):'';
  const details=named?`<p class="help">${esc(t('referenceCompatibility'))}</p>`:'';
  body=`<div class="reference-library">${local}
   ${unavailable?notice(t('savedReferenceUnavailable'),'warning'):''}
   <div class="actions">${button(t('registerFasta'),'reference-register',{scope,build},'small','archive')}${downloadButton}</div>
   ${details}${named&&!active?`<p class="help">${esc(t('ucscDownloadHelp'))}</p>`:''}
   ${active?`<div class="actions"><span role="status" id="${scope}-fasta-transfer">${esc(transferCaption(transfer))}</span>${transfer.status==='registering'?'':button(t('cancel'),'reference-cancel',{scope,build},'quiet small','stop')}</div>`:''}
   ${transfer?.status==='failed'?notice(transfer.error||t('referenceDownloadFailed'),'error'):''}</div>`;
 }
 return `<div class="reference-chooser section-gap" id="${scope}-reference-picker">${selector}<div class="${build==='file'?'form-row':'reference-files'}">${body}</div></div>`;
}
async function refreshReferencePicker(scope){
 const before=referenceEntries,page=resultSession.version;
 try{await loadReferenceEntries()}
 catch(error){
  if(state.view===scope&&page===resultSession.version)toast(humanError(error));
  return;
 }
 if(state.view!==scope||page!==resultSession.version)return;
 const picker=$(scope+'-reference-picker');
 if(!picker||referenceForm(scope).build==='file'||JSON.stringify(before)===JSON.stringify(referenceEntries))return;
 picker.outerHTML=renderReferencePicker(scope);
}
function activeReferenceSelection(scope,form,token){return state.view===scope&&referenceForm(scope)===form&&form.token===token}
async function selectReferenceEntry(scope,id,form=referenceForm(scope)){
 const token=++form.token;
 if(id==='original')return;
 setRegisteredReference(scope,null);refreshWizard();
 if(!id)return;
 const {entry}=await rpc('references.resolve',{id,language:L.language});
 if(activeReferenceSelection(scope,form,token)&&entry?.build===form.build){setRegisteredReference(scope,entry);refreshWizard()}
}
async function chooseReferenceBuild(scope,build){
 if(!referenceBuilds.some(([id])=>id===build))return;
 const form=referenceForm(scope);form.build=build;++form.token;
 setRegisteredReference(scope,null);refreshWizard();
 if(build==='file')return;
 const local=referenceEntries.filter(e=>e.build===build&&e.available);
 // A family with several FASTA variants always requires an explicit file choice.
 if(local.length===1)await selectReferenceEntry(scope,local[0].id,form);
 if(build==='custom'||state.view!==scope||referenceForm(scope)!==form||form.build!==build)return;
 const token=form.token;
 const transfer=await rpc('references.download_status',{build});
 if(!activeReferenceSelection(scope,form,token))return;
 if(activeTransfer(transfer)){referenceDownloads.set(build,transfer);refreshWizard()}
}
async function updateReferenceTransfer(build,result,scope){
 referenceDownloads.set(build,result);
 if(result.status==='ready'){
  await loadReferenceEntries();
 }
 if(state.view===scope)refreshWizard();
}
async function referenceAction(name,{scope,build}){
 if(!['igv','new'].includes(scope)||state.view!==scope)return;
 const form=referenceForm(scope);
 if(form.build!==build||build==='file')return;
 const token=++form.token;
 if(name==='reference-register'){
  const result=await rpc('references.register',{build,language:L.language});
  if(!result.entry)return;
  await loadReferenceEntries();
  if(activeReferenceSelection(scope,form,token)){setRegisteredReference(scope,result.entry);refreshWizard()}
  return;
 }
 if(build==='custom')return;
 const cancel=name==='reference-cancel';
 const previous=referenceReceivers.get(build);
 const result=await rpc(cancel?'references.download_cancel':'references.download',cancel?{build}:{build,language:L.language});
 const keepSelection=!cancel||(['registering','ready'].includes(result.status)&&previous?.scope===scope&&previous.form===form);
 if(keepSelection&&activeTransfer(result))referenceReceivers.set(build,{scope,form,token});
 else referenceReceivers.delete(build);
 await updateReferenceTransfer(build,result,scope);
 if(keepSelection&&result.status==='ready'&&result.entry&&activeReferenceSelection(scope,form,token)){setRegisteredReference(scope,result.entry);refreshWizard()}
}
async function pollReferenceDownloads(){
 for(const [build,last] of referenceDownloads){
  if(!activeTransfer(last))continue;
  const next=await rpc('references.download_status',{build});
  if(referenceDownloads.get(build)!==last)continue;
  referenceDownloads.set(build,next);
  if(!activeTransfer(next)){
   const receiver=referenceReceivers.get(build);referenceReceivers.delete(build);
   if(next.status==='ready'){
    await loadReferenceEntries();
    if(receiver&&next.entry&&activeReferenceSelection(receiver.scope,receiver.form,receiver.token))setRegisteredReference(receiver.scope,next.entry);
   }
  }
  if(!['new','igv'].includes(state.view)||referenceForm(state.view).build!==build)continue;
  if(next.status!==last.status)refreshWizard();
  else{const caption=$(state.view+'-fasta-transfer');if(caption)caption.textContent=transferCaption(next)}
 }
}

const statusPresentation = {
 running: ['in-progress','activity'], starting: ['in-progress','activity'], finalizing: ['in-progress','activity'],
 succeeded: ['success','check'], completed: ['success','check'],
 failed: ['error','close'], error: ['error','close'],
 cancel_requested: ['warning','stop'], cancelling: ['warning','stop'], cancelled: ['warning','stop'],
 canceled: ['warning','stop'], interrupted: ['warning','stop'], unknown: ['warning','info'],
 queued: ['neutral','activity'], pending: ['neutral','activity'], planned: ['neutral','activity']
};
function badge(status,label=status){
 const [kind, glyph]=Object.hasOwn(statusPresentation,status)?statusPresentation[status]:['neutral','info'];
 return `<span class="badge ${kind}">${icon(glyph)}${esc(t(label)||label)}</span>`;
}
function runBadge(run){
 if(run.status==='unknown'&&run.status_reason==='checking')return badge('pending','checkingRunStatus');
 if(run.status==='running'&&run.status_reason==='external_active')return badge('running','runningOutsideSession');
 return badge(run.status);
}
function date(value){if(!value)return '—';const d=new Date(value);return Number.isNaN(d.getTime())?esc(value):esc(d.toLocaleString(L.language==='en'?'en-GB':'it-IT',{dateStyle:'short',timeStyle:'short'}))}
function toast(text){$('toast').textContent=text;$('toast').classList.add('visible');clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('toast').classList.remove('visible'),5000)}
function defaults(){return Object.fromEntries(Object.entries(state.settings).map(([m,w])=>[m,Object.fromEntries(Object.entries(w.parameters||{}).map(([k,p])=>[k,p.default]))]))}
function profileSettings(name){
 const saved=state.baseline||state.preferences||{}, profiles=saved.parameter_profiles||{};
 const source=name&&Object.hasOwn(profiles,name)?profiles[name]:saved;
 const scientific=defaults();
 for(const [module,values] of Object.entries(source.scientific_settings||{})){
  if(scientific[module])Object.assign(scientific[module],values);
 }
 const execution={...state.boot.execution_defaults,...source.execution};
 return {scientific_settings:scientific,execution};
}
function blankDraft(profile=state.baseline?.default_profile||''){
 return {name:'',caller:'dnp',samples:[],branches:{DNP:[],SNP:[]},reference:null,resources:{DNP:{},SNP:{}},families:{cpi:[],cpin:[]},...profileSettings(profile)};
}

const archivePageSize=25;
function archiveRows(){
 const listing=state.archiveListing;
 if(!listing)return '<p class="panel-body" role="status">'+esc(t('loading'))+'</p>';
 if(listing.error)return notice(listing.error,'error')+button(t('retry'),'archive-page',{page:state.archivePage},'small');
 const {runs,total,archive_total,offset}=listing;
 if(!total)return empty(t(archive_total?'noFilteredRuns':'noRuns'),archive_total?'':t('noRunsCopy'));
 return runRows(runs)+`<div class="pager"><span>${format(offset+1,0)}–${format(offset+runs.length,0)} / ${format(total,0)}</span><div class="actions"><button class="button small" data-action="archive-page" data-page="${state.archivePage-1}" ${offset===0?'disabled':''}>${t('previous')}</button><button class="button small" data-action="archive-page" data-page="${state.archivePage+1}" ${offset+runs.length>=total?'disabled':''}>${t('next')}</button></div></div>`;
}
function updateArchiveRows(){
 const container=$('archive-results');
 if(container&&state.view==='archive'&&!state.run)container.innerHTML=archiveRows();
}
function normalizeDraft(value){const base=blankDraft(''),draft=clone(value.draft||value);
 delete draft.dnp_frequency_acknowledgement;
 // Older drafts stored the maternal paths in the analysis alone. Preserve which tables
 // were shared with other modules and which were used only for fetal sex.
 const fetal=draft.fetal_sex;
 // Keep historical runs readable. An incompatible X or Y panel must be
 // reselected before using its configuration for a new experiment.
 if(fetal?.panels)alignFetalPanels(fetal.panels,fetal.panels.autosomes);
 if(fetal&&!fetal.source){
  draft.samples??=[];
  for(const [role] of fetalRoles(fetal)){
   const path=fetal[role],kind=fetalTableKind(role);
   if(path&&!draft.samples.some(row=>row.path===path&&row.kind===kind)){
    draft.samples.push({id:fetal.id||'',path,kind,fetal_only:true});
   }
  }
  fetal.source='sample-tables';
 }
 return {...base,...draft,branches:{...base.branches,...draft.branches},resources:{DNP:{...base.resources.DNP,...draft.resources?.DNP},SNP:{...base.resources.SNP,...draft.resources?.SNP}},families:{...base.families,...draft.families},scientific_settings:Object.fromEntries(Object.entries(base.scientific_settings).map(([module,values])=>[module,{...values,...draft.scientific_settings?.[module]}])),execution:{...base.execution,...draft.execution}}}
function applyDraft(value){state.profileChoice='';++draftLoadVersion;state.draft=normalizeDraft(value);
 const fetal=state.draft.fetal_sex;
 if(fetal?.source==='bam')selectMaternalBam(fetal,fetal.id);
 reserveRegionalTables();
 markerPanels.rememberSource(state.draft);state.source=state.draft.caller==='tables'?'tables':state.draft.samples.some(sample=>sample.kind.endsWith('-table'))?'mixed':'bam';state.sampleKind=state.source==='tables'?(state.draft.samples.find(s=>s.kind.endsWith('-table'))?.kind||'dnp-table'):'bam';state.step=0;invalidate()}
function editedDraft(){
 if(!state.draft)return false;
 const current=JSON.stringify(state.draft);
 return current!==cleanDraft&&current!==JSON.stringify(blankDraft());
}
function resetDraft(){
 applyDraft(blankDraft());
 cleanDraft=JSON.stringify(state.draft);
 state.profileChoice=state.baseline?.default_profile||'';
}
function newExperiment(){
 resetDraft();closeModal();return navigate('new');
}
function submittedDraft(){
 const draft=clone({...state.draft,scientific_settings:draftSettings()}),markers=activeMarkers();
 // Submit only active controls. Keep the unfiltered edits in the draft so the
 // user can restore a branch without losing any unfinished input.
 if(!draft.fetal_sex)draft.samples=draft.samples.filter(row=>!row.fetal_only);
 const modules=selectedModules();
 for(const [module,settings] of Object.entries(draft.scientific_settings)){
  if(!modules.includes(module))delete draft.scientific_settings[module];
  else for(const key of Object.keys(settings))if(!parameterVisible(module,key))delete settings[key];
 }
 for(const key of Object.keys(draft.execution))if(!resourceVisible(key,modules))delete draft.execution[key];
 if(!canPauseCalling())delete draft.review_after_calling;
 if(!markerPanels.usesCustomAssembly())delete draft.custom_panel_assembly;
 for(const marker of ['DNP','SNP'])if(!markers.includes(marker))draft.branches[marker]=[];const selected=markers.flatMap(marker=>draft.branches[marker]||[]);if(!draft.samples.some(sample=>sample.kind==='bam')){draft.reference=null;delete draft.reference_id;delete draft.reference_genome}for(const module of ['cpi','cpin'])if(!selected.includes(module))draft.families[module]=[];for(const marker of ['DNP','SNP']){const branch=draft.branches[marker],resources=draft.resources[marker];if(!callerRuns(marker)&&!branch.includes('contamination'))delete resources.panel;if(!branch.some(module=>module==='cpi'||module==='cpin'))delete resources.popfreq;if(marker==='DNP'&&!resources.popfreq)delete draft.dnp_frequency_acknowledgement;if(!branch.includes('contamination'))delete resources.contamination_panel;if(!branch.includes('cpi'))delete resources.cpi_cutoffs;if(!branch.includes('cpin'))delete resources.cpin_panel;}return draft}
function sexChromosomeTable(row){
 const fetal=state.draft.fetal_sex;
 return Boolean(fetal?.regional&&row.id===fetal.id&&(row.path===fetal.x||row.path===fetal.y));
}
// A regional X or Y assignment is exclusive. Keep that restriction on the
// actual row when its role, sample ID or source changes. The operator can
// explicitly share an imported table again under Samples.
function reserveRegionalTables(){
 for(const row of state.draft.samples)if(sexChromosomeTable(row))row.fetal_only=true;
}
function activeMarkers(){
 const {caller,samples}=state.draft;
 const markers=new Set(caller==='both'?['DNP','SNP']:caller==='tables'?[]:[caller.toUpperCase()]);
 for(const row of samples){
  if(row.fetal_only||sexChromosomeTable(row))continue;
  if(row.kind==='dnp-table')markers.add('DNP');
  if(row.kind==='snp-table')markers.add('SNP');
 }
 return [...markers];
}
function callerRuns(marker){return state.draft.caller==='both'||state.draft.caller===marker.toLowerCase()}
function selectedModules(){return [...new Set([...(state.draft.caller==='tables'?[]:state.draft.caller==='both'?['dnp-call','snp-call']:[state.draft.caller+'-call']),...activeMarkers().flatMap(m=>state.draft.branches[m]||[]),...(state.draft.fetal_sex?['fetal-sex']:[]),...(state.draft.fetal_sex?.panels?['x','y'].map(role=>state.draft.fetal_sex.panels[role].marker.toLowerCase()+'-call'):[])])]}
function setPlan(preview){
 state.preview=preview;state.error='';state.errorSource=null;
}
function invalidate(){++draftRevision;setPlan(null)}
function setPath(key,value){const [root,a,b]=key.split('.');if(root==='bam-index'){state.draft.samples[Number(a)].bam_index.path=value||''}else if(root==='reference'){state.draft.reference=value;delete state.draft.reference_id;delete state.draft.reference_genome}else if(root==='resource')markerPanels.chooseFile(state.draft.resources[a],b,value);else if(root==='fetal-panel')markerPanels.chooseFile(state.draft.fetal_sex.panels[a],'path',value);else if(root==='preference')state.preferences[a]=value;else if(root==='igv-reference'){++igvLoadVersion;state.igv.reference[a]=value;for(const field of ['index_sha256','fasta_sha256','gzi_sha256','historical_identity_incomplete','build'])delete state.igv.reference[field];referenceForm('igv').build='file';if(a==='fasta'){state.igv.reference.index='';delete state.igv.reference.compressedIndex}}else if(root==='igv-track'){const track=state.igv.tracks[Number(a)];track[b]=value;if(b==='path'){track.index='';delete track.index_mode;delete track.format;if(track.archive_input){delete track.archive_input;track.name=''}}}else if(root==='cutoff')markerPanels.replaceCutoff(a,Number(b),value);
 if(root==='resource'&&b==='panel')syncPanelPresets();
 if(root==='resource'&&b==='popfreq'&&a==='DNP')delete state.draft.dnp_frequency_acknowledgement;
 invalidate()}
async function choosePath(key,filter='all',multiple=false){
 const extensions={bam:['bam','cram'],pileup:['txt','tsv','pileup'],table:['txt','tsv','csv'],fai:['fai'],bai:['bai'],crai:['crai'],tabix:['tbi','csi'],index:['fai','bai','crai','csi','tbi'],alignment:['bam','cram','vcf','bed','gff','gff3','gtf','bw','bigwig','bb','bigbed','wig','bedgraph','seg','gz','bgz'],all:['*']}[filter]||['*'];
 const draft=state.draft,revision=draftRevision,draftField=!!key&&/^(reference$|resource\.|fetal-panel\.|cutoff\.|bam-index\.)/.test(key);
 const scope=key==='reference'?'new':key?.startsWith('igv-reference.')?'igv':null;
 const trackIndex=key?.startsWith('igv-track.')?Number(key.split('.')[1]):null;
 const track=trackIndex!==null&&state.igv.tracks[trackIndex],viewerVersion=igvLoadVersion;
 const form=scope?referenceForm(scope):null,token=form?++form.token:null;
 const current=()=>(!draftField||draft===state.draft&&revision===draftRevision)&&(!scope||activeReferenceSelection(scope,form,token))&&
  (trackIndex===null||viewerVersion===igvLoadVersion&&track&&track===state.igv.tracks[trackIndex]);
 try{
  const referencePicker=filter==='reference'||filter==='igv-reference';
  const result=referencePicker?await rpc('references.register',{direct:true,build:'custom',language:L.language}):
   await rpc('dialog.open',{kind:filter==='directory'?'directory':'files',directory:filter==='directory',multiple,title:t('browse'),filters:[{name:t('selectedFile'),extensions}]});
  if(referencePicker&&result.entry){
   await loadReferenceEntries();
   if(!current())return [];
   form.build='custom';
   setRegisteredReference(scope,result.entry);
   return [result.entry.fasta];
  }
  if(!current())return[];const paths=Array.isArray(result)?result:result?.paths||[];if(!paths.length)return[];if(key)setPath(key,paths[0]);return paths;
 }catch(error){if(current())throw error;return[]}
}
let archiveListVersion=0,archiveSearchTimer,loadingListVersion=null,nextRunListCheck=0;
const runStatusRefreshMs=30000;
function runListNeedsRefresh(jobsChanged){
 const home=state.view==='home';
 if(!home&&(state.view!=='archive'||state.run))return false;
 if(jobsChanged)return true;
 if(loadingListVersion===archiveListVersion||(!home&&!state.archiveListing))return false;
 const rows=home?state.recentRuns:(state.archiveListing.runs||[]);
 if((!home&&state.archiveListing.checking_status)||rows.some(run=>run.status_reason==='checking'))return true;
 // A different session may finish a run or make it enter the current status filter.
 return performance.now()>=nextRunListCheck&&((!home&&state.archiveStatus!=='all')||
  rows.some(run=>['running','preparing'].includes(run.status)||run.status_reason==='unavailable'));
}
async function loadRuns(){
 const view=state.view;
 if(view!=='home'&&(view!=='archive'||state.run))return false;
 const version=++archiveListVersion;
 loadingListVersion=version;
 nextRunListCheck=performance.now()+runStatusRefreshMs;
 const current=()=>version===archiveListVersion&&state.view===view&&(view==='home'||!state.run);
 const params=view==='home'?{offset:0,limit:5}:{offset:state.archivePage*archivePageSize,limit:archivePageSize};
 if(view==='archive'){
  if(state.archiveSearch)params.query=state.archiveSearch;
  if(state.archiveStatus!=='all')params.status=state.archiveStatus;
  if(state.archiveMarker!=='all')params.marker=state.archiveMarker;
 }
 try{
  while(current()){
   const result=await rpc('runs.list',params);
   if(!current())return false;
   if(view==='home'){
    const changed=JSON.stringify(state.recentRuns)!==JSON.stringify(result.runs);
    state.recentRuns=result.runs;
    return changed;
   }
   // Removing records can make the last page disappear between requests.
   const lastOffset=Math.max(0,Math.ceil(result.total/archivePageSize)-1)*archivePageSize;
   if(params.offset>lastOffset){params.offset=lastOffset;continue}
   const changed=JSON.stringify(state.archiveListing)!==JSON.stringify(result);
   state.archivePage=params.offset/archivePageSize;
   state.archiveListing=result;
   return changed;
  }
 }catch(error){
  if(!current())return false;
  if(view==='archive'){state.archiveListing={error:humanError(error)};updateArchiveRows()}
  throw error;
 }finally{
  if(loadingListVersion===version)loadingListVersion=null;
 }
 return false;
}
async function refreshVisibleRuns(){
 if(await loadRuns()){
  if(state.view==='home')render();
  else updateArchiveRows();
 }
}
function requestArchivePage(page,debounce=false){
 clearTimeout(archiveSearchTimer);
 ++archiveListVersion;
 state.archivePage=page;
 state.archiveListing=null;
 updateArchiveRows();
 const refresh=()=>state.view==='archive'&&!state.run?refreshVisibleRuns():Promise.resolve();
 if(debounce){archiveSearchTimer=setTimeout(()=>refresh().catch(showError),200);return}
 return refresh();
}
const runSampleCount=run=>run.sample_count??run.samples?.length??0;
function runRowActions(run){
 const data={id:run.id,token:run.run_token||''};
 // Without a token the service may only forget an import that is still missing.
 const open=run.status==='unreadable'&&!run.run_token?notice(run.warning||t('unreadable'),'warning'):
  button(t('openResults'),'open-run',data,'small result-link','arrow')+
  button(t('rerun'),'reuse-run',data,'quiet small','play');
 return open+(run.can_remove===true?button(t('removeFromList'),'remove-run',data,'quiet small','close'):'');
}
function runRows(runs){if(!runs.length)return empty(t('noRuns'),t('noRunsCopy'),button(t('openFolder'),'import-run',{},'','archive'));return `<div class="table-scroll" tabindex="0"><table class="table"><thead><tr><th>${t('name')}</th><th>${t('date')}</th><th>${t('analysis')}</th><th>${t('status')}</th><th><span class="screen-reader-only">${t('open')}</span></th></tr></thead><tbody>${runs.map(r=>`<tr><td><b>${esc(r.name||r.id)}</b><small>${runSampleCount(r)} ${t(runSampleCount(r)===1?'sample':'samples').toLowerCase()} · ${esc((r.markers||[]).join(' / '))}</small></td><td>${date(r.started_at)}</td><td>${esc((r.modules||[r.workflow]).map(m=>moduleName(typeof m==='string'?m:m.module)).join(' · '))}</td><td>${runBadge(r)}</td><td><div class="actions">${runRowActions(r)}</div></td></tr>`).join('')}</tbody></table></div>`}
function renderHome(){
 const parameterCount=Object.values(state.settings).reduce((n,group)=>n+Object.keys(group.parameters||{}).length,0);
 const constantCount=Object.values(state.settings).reduce((n,group)=>n+Object.keys(group.constants||{}).length,0);
 const tools=[['igv',t('igvHelp')],['catalog',`${parameterCount} ${t('parameters').toLowerCase()} · ${constantCount} ${t('constants').toLowerCase()}`]];
 const resume=editedDraft()?button(t('resumeDraft'),'resume-draft',{},'','arrow'):'';
 return heading(t('welcome'),t('welcomeCopy'),resume+button(t('new'),'navigate',{view:'new'},'primary','plus'))+`
  <section class="panel"><div class="panel-header"><h2>${t('recent')}</h2>${button(t('allExperiments'),'navigate',{view:'archive'},'quiet','arrow')}</div>${runRows(state.recentRuns)}</section>
  <div class="grid two-columns section-gap">${tools.map(([view,description])=>`<button class="home-card" data-action="navigate" data-view="${view}"><span class="icon-box">${icon(view)}</span><span><strong>${t(view)}</strong><small>${esc(description)}</small></span>${icon('arrow')}</button>`).join('')}</div>`;
}
function fetalRoles(sample){
 if(sample.regional)return [['autosomes','regionAutosomes'],['x','regionX'],['y','regionY']];
 return Object.hasOwn(sample,'dnp')?[['dnp','combinedDnp'],['y','ySnp']]:[['autosomes','autosomalDnp'],['x','xDnp'],['y','ySnp']];
}
function fetalTableKind(role){return role==='y'?'snp-table':'dnp-table'}
function maternalTableIds(){return [...new Set(state.draft.samples.filter(row=>row.kind.endsWith('-table')&&row.id).map(row=>row.id))]}
function emptyFetalSample(){
 const ids=maternalTableIds();
 return {source:'sample-tables',id:ids.length===1?ids[0]:'',dnp:'',y:''};
}
function fetalRoleAllows(row,role){
 const fetal=state.draft.fetal_sex;
 if(!fetal?.regional||role==='y')return row.kind===fetalTableKind(role);
 if(role==='autosomes')return row.kind.endsWith('-table');
 const auto=state.draft.samples.find(r=>r.path===fetal.autosomes&&r.id===fetal.id);
 return row.kind===auto?.kind;
}
function fetalTableRow(role,path){
 return state.draft.samples.find(row=>fetalRoleAllows(row,role)&&row.id===state.draft.fetal_sex.id&&row.path===path);
}
function needsDownstreamDnp(fetal){
 return Boolean(fetal&&!fetal.regional&&Object.hasOwn(fetal,'autosomes')&&state.draft.branches.DNP.length&&
  ['autosomes','x'].every(role=>{const row=fetalTableRow(role,fetal[role]);return row&&!row.fetal_only}));
}
function fetalTables(){
 const sample=state.draft.fetal_sex;
 const roles=fetalRoles(sample).map(([role,label])=>{
  const otherPaths=fetalRoles(sample).filter(([r])=>r!==role).map(([r])=>sample[r]);
  const tables=state.draft.samples.filter(row=>sample.id&&row.id===sample.id&&fetalRoleAllows(row,role));
  const options=tables.filter(row=>!otherPaths.includes(row.path)).map(row=>{
   const name=basename(row.path);
   const ambiguous=tables.some(candidate=>candidate.path!==row.path&&basename(candidate.path)===name);
   return [row.path,row.id+' · '+(sample.regional?row.kind.slice(0,3).toUpperCase()+' · ':'')+(ambiguous?row.path:name)];
  });
  return select(t(label),'fetal-table-'+role,[['',t('chooseLoadedTable')],...options],sample[role],`data-fetal-role="${role}"`);
 });
 const downstream=needsDownstreamDnp(sample)?select(t('fetalDownstreamDnp'),'fetal-downstream-dnp',[
  ['',t('chooseLoadedTable')],['autosomes',t('autosomalDnp')+' · '+basename(sample.autosomes)],['x',t('xDnp')+' · '+basename(sample.x)]],
  sample.downstream_dnp||'','data-fetal-downstream="true"'):'';
 return `<fieldset class="choice-fieldset"><legend>${t('maternalTables')}</legend><p class="help">${t('fetalTablesHelp')}</p>
  ${select(t('maternalSampleId'),'fetal-sample-id',[['',t('assign')],...maternalTableIds().map(id=>[id,id])],sample.id,'data-fetal-id="true"')}
  ${select(t('dnpTableLayout'),'fetal-table-layout',[['combined',t('oneDnpTable')],['separate',t('twoDnpTables')],['regional',t('regionalTables')]],sample.regional?'regional':Object.hasOwn(sample,'dnp')?'combined':'separate','data-fetal-layout="true"')}
  <div class="form-row">${roles.join('')}</div>${downstream}</fieldset>`;
}
// Keep UI identity out of the serialized analysis draft. A name can be blank
// or temporarily equal to a different sample's name while the user is typing.
const maternalRows=new WeakMap();
function selectMaternalBam(fetal,id){
 const matches=maternalBams().filter(row=>id&&row.id===id);
 const selected=matches.length===1?matches[0]:null;
 maternalRows.set(fetal,selected);
 fetal.id=selected?.id||'';
}
function clearMissingFetalInputs(){
 const fetal=state.draft.fetal_sex;
 if(!fetal)return;
 if(fetal.source==='bam'){
  const selected=maternalRows.get(fetal);
  if(!selected||!maternalBams().includes(selected))selectMaternalBam(fetal,'');
  else fetal.id=selected.id;
 }else{
  if(!maternalTableIds().includes(fetal.id))fetal.id='';
  for(const [role] of fetalRoles(fetal))if(!fetalTableRow(role,fetal[role]))fetal[role]='';
  if(!needsDownstreamDnp(fetal))delete fetal.downstream_dnp;
 }
}
function maternalBams(){return state.draft.samples.filter(sample=>sample.kind==='bam')}
function alignFetalPanels(panels,marker){
 panels.autosomes=marker;
 if(panels.x.marker!==marker)panels.x={marker,path:''};
 if(panels.y.marker!=='SNP')panels.y={marker:'SNP',path:''};
}
function useFetalBam(){
 const bams=maternalBams(),marker=state.draft.caller==='snp'?'SNP':'DNP';
 state.draft.fetal_sex={source:'bam',id:bams.length===1?bams[0].id:'',
  panels:{autosomes:marker,x:{marker,path:''},y:{marker:'SNP',path:''}}};
 selectMaternalBam(state.draft.fetal_sex,state.draft.fetal_sex.id);
 syncPanelPresets();
}
function fetalInputFields(){
 const fetal=state.draft.fetal_sex,bams=maternalBams(),generated=fetal.source==='bam';
 const hasTables=state.draft.samples.some(row=>row.kind.endsWith('-table'));
 const source=(generated?hasTables:bams.length)?select(t('fetalInputSource'),'fetal-input-source',[['bam',t('fromMaternalBam')],['tables',t('callingTables')]],generated?'bam':'tables','data-fetal-source="true"'):'';
 if(!generated)return source+fetalTables();
 const panels=fetal.panels;
 const markerOptions=['DNP','SNP'].map(marker=>[marker,marker]);
 const regional=panels?[
  state.draft.caller==='both'?select(t('autosomalMarker'),'fetal-marker-autosomes',markerOptions,panels.autosomes,'data-fetal-marker="autosomes"'):'',
  fileField(t('regionAutosomes')+' · '+panels.autosomes,'resource.'+panels.autosomes+'.panel',state.draft.resources[panels.autosomes].panel,'table'),
  ...['x','y'].map(role=>fileField(t(role==='x'?'regionX':'regionY')+' · '+panels[role].marker,'fetal-panel.'+role+'.path',panels[role].path,'table')),
 ].join(''):`<div class="form-row">${['DNP','SNP'].map(m=>fileField(t('panel')+' '+m,'resource.'+m+'.panel',state.draft.resources[m].panel,'table')).join('')}</div>`;
 return source+`<p class="help">${t(panels?'fetalRegionalHelp':'fetalBamHelp')}</p>`+
  select(t('maternalBam'),'fetal-maternal-bam',[['',t('assign')],...bams.map(sample=>[sample.id,sample.id])],fetal.id,'data-fetal-id="true"')+
  regional;
}
function canSkipFetal(){
 const d=state.draft;
 return d.caller!=='tables'||activeMarkers().some(m=>d.branches[m]?.length);
}
function missingFetalRoles(fetal){
 if(fetal.source==='bam'&&!fetal.panels)return ['DNP','SNP'].filter(marker=>!state.draft.resources[marker].panel);
 if(fetal.panels){
  const panels=fetal.panels,roles=[];
  if(!state.draft.resources[panels.autosomes].panel)roles.push(t('regionAutosomes')+' '+panels.autosomes);
  if(!panels.x.path)roles.push(t('regionX')+' '+panels.x.marker);
  if(!panels.y.path)roles.push(t('regionY')+' SNP');
  return roles;
 }
 return fetal.source==='sample-tables'?fetalRoles(fetal)
  .filter(([role])=>!fetalTableRow(role,fetal[role])).map(([,label])=>t(label)):[];
}
function removeFetalAnalysis(){
 const d=state.draft,fetal=d.fetal_sex;
 if(!fetal)return;
 reserveRegionalTables();
 if(fetal.downstream_dnp){
  const unused=fetal[fetal.downstream_dnp==='x'?'autosomes':'x'];
  for(const row of d.samples)if(row.id===fetal.id&&row.path===unused)row.fetal_only=true;
 }
 if(d.locus_reviews){
  delete d.locus_reviews.fetal_sex;
  if(!Object.keys(d.locus_reviews).length)delete d.locus_reviews;
 }
 delete d.fetal_sex;
}
function skipFetalStep(){
 if(!state.draft.fetal_sex||!canSkipFetal())return;
 removeFetalAnalysis();
 closeModal();invalidate();showWizardStep(1);
}
function fetalOption(){
 const {samples,fetal_sex:fetal}=state.draft;
 const hasBam=samples.some(row=>row.kind==='bam');
 const hasTables=samples.some(row=>row.kind.endsWith('-table'));
 if(!fetal&&!hasBam&&!hasTables)return '';
 const usesBam=fetal?fetal.source==='bam':hasBam;
 const skip=fetal&&state.error&&missingFetalRoles(fetal).length&&canSkipFetal()?button(t('skipFetal'),'skip-fetal'):'';
 const help=t(usesBam?'fetalOptionBam':'fetalOptionTables')+(usesBam&&hasTables?' '+t('fetalOptionMixed'):'');
 return `<div class="branch fetal-analysis${fetal?' selected':''}">
  <label class="fetal-choice">
   <input id="fetal-option" type="checkbox" data-fetal-option="true" aria-labelledby="fetal-option-title" aria-describedby="fetal-option-help" ${fetal?'checked':''}>
   <span class="fetal-choice-text"><b id="fetal-option-title">${t('fetalSex')}</b><span id="fetal-option-help">${esc(help)}</span></span>

  </label>
  ${fetal?`<div class="fetal-fields">${fetalInputFields()}<p class="help">${t('fetalOutcomeHelp')}</p>${skip}</div>`:''}
 </div>`;
}
function fetalRegionMarkers(){
 const fetal=state.draft.fetal_sex;
 if(!fetal)return {};
 if(fetal.panels){
  const {autosomes,x,y}=fetal.panels;
  return {autosomes,x:x.marker,y:y.marker};
 }
 // Historical combined and split inputs have fixed roles.
 if(!fetal.regional)return {autosomes:'DNP',x:'DNP',y:'SNP'};
 const markers={};
 for(const [role] of fetalRoles(fetal)){
  const row=fetal[role]&&fetalTableRow(role,fetal[role]);
  if(row)markers[role]=row.kind.slice(0,3).toUpperCase();
 }
 return markers;
}
function displayMarkers(){
 return [...new Set([...activeMarkers(),...Object.values(fetalRegionMarkers())])];
}
function fetalClassificationAvailable(markers){
 return state.boot.fetal_classification.combinations.some(option=>Object.keys(option).every(role=>markers[role]===option[role]));
}
function fetalReview(){
 const fetal=state.draft.fetal_sex;
 if(!fetal)return '';
 const markers=fetalRegionMarkers();
 const regions=[['autosomes','regionAutosomes'],['x','regionX'],['y','regionY']]
  .map(([role,label])=>`${t(label)} ${esc(markers[role]||'—')}`).join(' · ');
 const skip=state.error&&canSkipFetal()?button(t('skipFetal'),'skip-fetal'):'';
 const outcome=(fetalClassificationAvailable(markers)?'':'<br>'+t('fetalCountsOnly'))+skip;
 const path=maternalRows.get(fetal)?.path;
 return `<p><b>${t('fetalSex')}</b> · ${esc(fetal.id)}<br>${regions}${outcome}</p>${path?`<p class="path">${esc(path)}</p>`:''}`;
}
function thresholdInactive(module,key,scope){
 if(module!=='fetal-sex'||scope!=='draft'||!state.draft.fetal_sex)return false;
 return state.boot.fetal_classification.thresholds.includes(key)&&!fetalClassificationAvailable(fetalRegionMarkers());
}
// Keep edits bound to the active combination. A new draft or profile supplies
// a new settings object, so it cannot inherit edits from another experiment.
const originalThresholds=new WeakMap();
function setParameter(module,key,scope,value){
 if(thresholdInactive(module,key,scope))return;
 const dest=scope==='defaults'?(state.preferences.scientific_settings[module]??={}):state.draft.scientific_settings[module];
 if(scope==='draft'&&module==='fetal-sex'&&state.boot.fetal_classification.thresholds.includes(key)){
  if(!originalThresholds.has(dest))originalThresholds.set(dest,{});
  const original=originalThresholds.get(dest);
  if(!Object.hasOwn(original,key))original[key]=dest[key];
 }
 dest[key]=value;
 if(key==='excluded_flags'){
  const valid=validFlagMask(module,value);
  for(const box of document.querySelectorAll(`[data-flag^="${module}|"][data-flag$="|${scope}"]`)){
   box.disabled=!valid;
   box.checked=valid&&Boolean(value&Number(box.dataset.flag.split('|')[1]));
  }
 }
 invalidate();
}
function draftSettings(){
 const settings=state.draft.scientific_settings;
 const original=originalThresholds.get(settings?.['fetal-sex']);
 if(!original||fetalClassificationAvailable(fetalRegionMarkers()))return settings;
 // Do not validate an inactive threshold when submitting this analysis.
 return {...settings,'fetal-sex':{...settings['fetal-sex'],...original}};
}
function draftSampleNames(editing,value){
 const samples=state.draft.samples.filter(row=>!row.fetal_only).map(row=>row===editing?value:row.id);
 const fetal=state.draft.fetal_sex;
 const maternal=editing&&maternalRows.get(fetal)===editing?value:fetal?.id;
 return [...new Set([...samples,maternal].map(id=>id?.trim()).filter(Boolean))];
}
function canShareFetalTable(row){
 if(!Object.hasOwn(row,'fetal_only')||sexChromosomeTable(row))return false;
 const {calling_source,calling_run,fetal_sex}=state.draft;
 return (!calling_source&&!calling_run)||(row.id===fetal_sex?.id&&row.path===fetal_sex?.autosomes);
}
function bamIndexFields(samples){
 const rows=samples.map((sample,i)=>{
  if(sample.kind!=='bam'||/\.cram$/i.test(sample.path||''))return '';
  const choice=sample.bam_index,external=choice?.mode==='external';
  const label=sample.id+' · '+basename(sample.path);
  const mode=select(label,'bam-mode-'+i,[['generate',t('indexGenerate')],['external',t('indexExternal')]],
   external?'external':'generate',`data-index-mode="${i}"`);
  const save=external?'':`<label class="check-row"><input type="checkbox" data-index-save="${i}" ${choice?'checked':''}><span>${t('indexSave')}</span></label>`;
  const picker=choice?fileField(t(external?'indexBai':'indexFolder')+' · '+sample.id,'bam-index.'+i,choice.path,external?'bai':'directory'):'';
  return `<div class="bam-index-row">${mode}<div>${save}${picker}</div></div>`;
 }).join('');
 if(!rows)return '';
 return `<fieldset class="choice-fieldset bam-index-options"><legend>${t('bamIndexes')}</legend><p class="help">${t('indexNewHelp')}</p><p class="help">${t('indexRisk')}</p>${rows}</fieldset>`;
}
function bamIndexSummary(rows,archive=false){
 if(!Array.isArray(rows)||!rows.length)return '';
 const items=rows.map(row=>{
  const external=row.requested==='external',labels=[t(external?'indexExternal':'indexGenerate')];
  if(archive)labels.push(t(row.effective==='generated'?'indexGenerated':row.effective==='external'?'indexVerified':'indexUnconfirmed'));
  if(row.folder)labels.push(t(!archive?'indexSave':row.export==='saved'?'indexSaved':row.export==='failed'?'indexFailed':'indexNotSaved'));
  const detail=row.bai||row.saved_path||row.folder;
  return `<div><b>${esc(row.sample_id)} · ${esc(basename(row.bam))}</b><p>${esc(labels.join(' · '))}</p>${detail?`<p class="path">${esc(detail)}</p>`:''}
   ${row.export==='failed'?notice(t('indexFailureHelp'),'warning'):''}${row.cleanup_failed?notice(t('indexCleanup'),'warning'):''}</div>`;
 }).join('');
 return `<section class="review-block bam-index-summary"><h3>${t('bamIndexes')}</h3>${items}</section>`;
}
function draftIndexRows(draft){
 return draft.samples.filter(s=>s.kind==='bam'&&!/\.cram$/i.test(s.path||'')).map(s=>({
  sample_id:s.id,bam:s.path,requested:s.bam_index?.mode==='external'?'external':'generate',
  bai:s.bam_index?.mode==='external'?s.bam_index.path:null,folder:s.bam_index?.mode==='export'?s.bam_index.path:null
 }));
}
function renderInputs(){const d=state.draft;const header= `<div class="section-title"><h2>${t('addSamples')}</h2></div><div class="form-row">${input(t('experimentName'),'experiment-name',d.name,'data-draft="name" maxlength="120" placeholder="'+esc(t('experimentPlaceholder'))+'"')}${select(t('inputFiles'),'source',[['bam',t('rawInputs')],['tables',t('callingTables')],['mixed',t('mixedInputs')]],state.source,'data-field="source"')}</div>`;
 return header+`${state.source!=='tables'?`<fieldset class="choice-fieldset"><legend>${t('whichMarkers')}</legend><div class="choices">${[['dnp','onlyDnp','dnpDescription'],['snp','onlySnp','snpDescription'],['both','both','bothDescription']].map(([v,key,help])=>`<label class="choice ${d.caller===v?'selected':''}"><input type="radio" name="caller" value="${v}" data-draft="caller" ${d.fetal_sex?.source==='bam'&&!d.fetal_sex.panels&&v!=='both'?'disabled':''} ${d.caller===v?'checked':''}><span><b>${t(key)}</b><small>${t(help)}</small></span></label>`).join('')}</div></fieldset>`:''}<div class="toolbar">${select(t('sampleKind'),'sample-kind',(state.source==='tables'?[['dnp-table',t('dnpTable')],['snp-table',t('snpTable')]]:state.source==='bam'?[['bam',t('bam')],['snp-pileup',t('snpPileup')]]:[['bam',t('bam')],['snp-pileup',t('snpPileup')],['dnp-table',t('dnpTable')],['snp-table',t('snpTable')]]),state.sampleKind,'data-field="sampleKind"')}${button(t('addSamples'),'add-samples',{},'primary','plus')}</div><div class="table-scroll"><table class="table"><thead><tr><th>${t('sampleName')}</th><th>${t('sampleFile')}</th><th>${t('fileType')}</th><th></th></tr></thead><tbody>${d.samples.map((s,i)=>`<tr><td class="sample-name"><input class="input" value="${esc(s.id)}" data-sample="${i}" maxlength="48" aria-label="${t('sampleName')} ${i+1}"></td><td><b>${esc(basename(s.path))}</b><details class="file-name"><summary>${t('details')}</summary>${esc(s.path)}</details>${canShareFetalTable(s)?`<label class="check-row"><input type="checkbox" data-share-fetal-table="${i}" ${s.fetal_only?'':'checked'}><span>${t('shareFetalTable')}</span></label>`:''}</td><td>${esc({bam:t('bam'),'snp-pileup':t('snpPileup'),'dnp-table':t('dnpTable'),'snp-table':t('snpTable')}[s.kind])}</td><td>${button(t('remove'),'remove-sample',{index:i},'quiet small','close')}</td></tr>`).join('')}</tbody></table>${!d.samples.length?empty(t('noSamples')):''}</div><p class="help section-gap">${t('sampleIdHelp')}${state.source==='bam'?'':' '+t('maternalTableIdsHelp')}</p>${bamIndexFields(d.samples)}${d.samples.some(s=>s.kind==='bam')||state.source!=='tables'&&state.sampleKind==='bam'?`${renderReferencePicker('new')}<p class="help">${t('referenceHelp')}</p>`:''}${markerPanels.picker()}${markerPanels.customAssembly()}${d.caller!=='tables'?`<div class="form-row">${(d.caller==='both'?['DNP','SNP']:[d.caller.toUpperCase()]).map(m=>fileField(t('panel')+' '+m,'resource.'+m+'.panel',d.resources[m].panel,'table')).join('')}</div>`:''}`}
const familyRoles={cpi:['mother','father'],cpin:['mother','father','child']};
function familySamples(){
 return state.draft.samples.filter(s=>s.id&&!s.fetal_only&&!sexChromosomeTable(s));
}
function familyLabel(module,role){return t(module==='cpi'&&role==='mother'?'maternalCfdna':role)}
// A biological ID can cover several inputs (e.g. DNP and SNP). If that
// set changes, require explicit reassignment even when an ID is reused.
function unassignFamilySamples(ids){
 const changed=new Set(ids.filter(Boolean));
 for(const [module,roles] of Object.entries(familyRoles)){
  for(const family of state.draft.families[module]){
   for(const role of roles)if(changed.has(family[role]))family[role]='';
  }
 }
}
async function addSamples(){
 const {sampleKind:kind,draft}=state,revision=draftRevision;
 const current=()=>draft===state.draft&&revision===draftRevision&&kind===state.sampleKind;
 let paths;
 try{paths=await choosePath(null,kind==='bam'?'bam':kind==='snp-pileup'?'pileup':'table',true)}
 catch(error){if(current())throw error;return}
 if(!current())return;
 const initialCount=draft.samples.length;
 for(const path of paths){
  if(draft.samples.some(sample=>sample.path===path))continue;
  const id=safeSampleId(path,kind);
  unassignFamilySamples([id]);
  draft.samples.push({id,path,kind});
 }
 if(draft.samples.length===initialCount)return;
 // Choosing a file type alone must never change a verified analysis.
 if(kind==='snp-pileup'&&draft.caller==='dnp'){
  // Calling alone is a valid DNP analysis. An added pileup requires SNP,
  // but does not replace the DNP caller selected for existing alignments.
  draft.caller=maternalBams().length?'both':'snp';
  syncPanelPresets();
 }
 invalidate();
 refreshWizard();
}
function acceptsSample(source,sample){
 return source==='mixed'||(source==='tables')===sample.kind.endsWith('-table');
}
function dropsFetalSelection(source){
 const fetal=state.draft.fetal_sex;
 return fetal&&(source==='bam'&&fetal.source!=='bam'||source==='tables'&&fetal.source==='bam');
}
function sourceRemovals(source){
 const draft=state.draft,removed=draft.samples.filter(sample=>!acceptsSample(source,sample));
 const items=removed.map(row=>[row.id,row.path].filter(Boolean).join(' · '));
 const ids=new Set(removed.filter(row=>!row.fetal_only&&row.id).map(row=>row.id));
 for(const [module,roles] of Object.entries(familyRoles)){
  for(const family of draft.families[module]){
   for(const role of roles)if(ids.has(family[role])){
    items.push([moduleName(module),family.id,familyLabel(module,role),family[role]].join(' · '));
   }
  }
 }
 if(dropsFetalSelection(source))items.push([t('fetalSex'),draft.fetal_sex.id].filter(Boolean).join(' · '));
 if(source==='tables'&&(draft.reference||draft.reference_id||draft.reference_genome)){
  items.push([t('reference'),draft.reference||draft.reference_id].filter(Boolean).join(' · '));
 }
 return items;
}
function requestSource(target){
 const source=target.value;
 if(source===state.source)return;
 const removed=sourceRemovals(source);
 if(removed.length){
  // Restore immediately so closing the dialog (including Escape) leaves no pending selection.
  target.value=state.source;
  showConfirmation(t('changeSource'),t('discardInputs'),'confirm-source',{source,revision:draftRevision},removed);
  return;
 }
 changeSource(source);
}
function changeSource(source){
 const draft=state.draft;
 state.source=source;
 if(dropsFetalSelection(source))removeFetalAnalysis();
 if(source==='tables'){
  draft.caller='tables';
  draft.reference=null;
  delete draft.reference_id;
  delete draft.reference_genome;
  referenceForms.delete(draft);
 }else if(draft.caller==='tables')draft.caller='dnp';
 state.sampleKind=source==='tables'?'dnp-table':'bam';
 if(source!=='mixed')retainSamples(sample=>acceptsSample(source,sample));
 syncPanelPresets();
 invalidate();
 render();
}
function retainSamples(keep){
 const removed=state.draft.samples.filter((row,index)=>!keep(row,index));
 unassignFamilySamples(removed.filter(s=>!s.fetal_only).map(s=>s.id));
 state.draft.samples=state.draft.samples.filter(keep);
 clearMissingFetalInputs();
}
function renderFamilies(module){
 const rows=state.draft.families[module],roles=familyRoles[module];
 const samples=[...new Set(familySamples().map(s=>s.id))];
 return `<section class="section-gap"><div class="section-title"><h3>${moduleName(module)} · ${t('family')}</h3>${button(t('addFamily'),'add-family',{module},'small','plus')}</div><p class="help">${t('familyHelp')}</p>${rows.map((r,i)=>`<div class="family-row ${module==='cpi'?'pair':''}">${input(t('familyName'),`${module}-family-${i}`,r.id,`data-family="${module}|${i}|id" maxlength="48"`)}${roles.map(role=>select(familyLabel(module,role),`${module}-${i}-${role}`,[['',t('assign')],...samples.map(s=>[s,s])],r[role]||'',`data-family="${module}|${i}|${role}"`)).join('')}${button(t('remove'),'remove-family',{module,index:i},'quiet small','close')}</div>`).join('')}</section>`}
function renderAnalyses(){const d=state.draft,markers=activeMarkers(),selected=selectedModules();
 return `<h2>${t('whichAnalyses')}</h2><p class="muted section-gap">${t(d.caller==='tables'?'tableAnalyses':'optionalAnalyses')}</p><div class="grid ${markers.length>1?'two-columns':''} section-gap">${markers.map(m=>`<section class="branch"><div class="branch-header"><b>${m}</b><span class="badge neutral">${t(callerRuns(m)?'genotypes':'existingTables')}</span></div><div class="branch-body">${['contamination','cpi','cpin'].map(mod=>`<label class="check-row"><input type="checkbox" data-branch="${m}|${mod}" ${d.branches[m].includes(mod)?'checked':''}><span><b>${moduleName(mod)}</b><p>${t(mod+'Help')}</p></span></label>`).join('')}</div></section>`).join('')}${fetalOption()}</div>${selected.includes('cpi')?renderFamilies('cpi'):''}${selected.includes('cpin')?renderFamilies('cpin'):''}<div class="form-row">${markers.filter(m=>d.branches[m].some(a=>a==='cpi'||a==='cpin')).map(m=>fileField(t('population')+' '+m,'resource.'+m+'.popfreq',d.resources[m].popfreq,'table')).join('')}</div>${selected.some(mod=>mod==='cpi'||mod==='cpin')?`<p class="help">${esc(t('frequencyTableHelp'))}</p>`:''}${markerPanels.customAssembly()}${markerPanels.warning()}<details class="disclosure"><summary>${t('optionalPanels')}</summary><div class="details-body">${markers.map(m=>`<h3 class="section-gap">${m}</h3><div class="form-row">${d.branches[m].includes('contamination')?fileField(t('contaminationPanel'),'resource.'+m+'.contamination_panel',d.resources[m].contamination_panel,'table'):''}${d.branches[m].includes('cpin')?fileField(t('cpinPanel'),'resource.'+m+'.cpin_panel',d.resources[m].cpin_panel,'table'):''}</div>${d.branches[m].includes('cpi')?`<div class="section-title"><h3>${t('cpiPanels')}</h3>${button(t('addPanel'),'add-cutoff',{marker:m},'small','plus')}</div><p class="help">${t('allSitesHelp')}</p>${(d.resources[m].cpi_cutoffs||[]).map((c,i)=>`<div class="form-row">${input(t('name'),`cutoff-${m}-${i}`,c.label,`data-cutoff="${m}|${i}"`)}<div class="actions">${fileField(t('panel'),`cutoff.${m}.${i}`,c.path,'table')}${button(t('remove'),'remove-cutoff',{marker:m,index:i},'quiet small','close')}</div></div>`).join('')}`:''}`).join('')}</div></details>`}
function phase(key){if(['min_base_quality','min_mapping_quality','max_depth','mapping_quality_adjustment','baq','redo_baq','count_overlaps','include_orphans','excluded_flags'].includes(key))return 'phasePileup';if(['err_const_snp','err_const_dnp','min_fetal_reads','min_fetal_percent','mismatch_probability_snp','mismatch_probability_dnp','min_child_reads','include_zero'].includes(key))return 'phaseEstimate';if(state.boot.fetal_classification.thresholds.includes(key)||['min_autosomal_sites','min_x_sites','min_y_sites','min_dnp_fraction_percent','min_snp_fraction_percent'].includes(key))return 'phaseClassification';if(key.startsWith('log_cpi_'))return 'phasePlot';return 'phaseSelection'}
function parameterVisible(module,key,all=false){
 if(all)return true;
 if(phase(key)==='phasePileup')return state.draft.samples.some(s=>s.kind==='bam');
 const marker=/^(?:err_const|mismatch_probability)_(snp|dnp)$/.exec(key)?.[1].toUpperCase();
 return !marker||activeMarkers().includes(marker)&&state.draft.branches[marker].includes(module);
}
function resourceVisible(key,modules){
 return !key.startsWith('dnp_')||modules.includes('dnp-call');
}
// A number input may drop the comma in 4,1 or expose an incomplete 20e as
// an empty value. Parse the text ourselves. Keep invalid text for correction
// and server validation, never serialize it as a nullable or automatic value.
function numericInput(target,empty=null){
 const raw=target.value;
 if(target.validity?.badInput)return raw;
 if(raw==='')return empty;
 const normalized=raw.trim().replace(',','.');
 if(!/^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(normalized))return raw;
 const value=Number(normalized);
 if(!Number.isFinite(value)||value===0&&/[1-9]/.test(normalized.split(/[eE]/)[0]))return raw;
 return value;
}
function parameterError(code){
 if(typeof code!=='string'||!code.startsWith('scientific.'))return '';
 const [,module,key]=code.split('.');
 const def=state.settings[module]?.parameters?.[key];
 if(!def)return '';
 const kind=def.type==='integer'?'parameterInteger':def.type==='number'?'parameterNumber':'parameterInvalid';
 return moduleName(module)+' · '+t(kind).replace('{field}',L.field(key))+' '+range(def);
}
function range(def){
 if(def.choices)return def.choices.map(choiceLabel).join(' / ');
 const bounds=[];
 if(def.minimum!==undefined)bounds.push((def.exclusive_minimum?'> ':'≥ ')+def.minimum);
 if(def.maximum!==undefined)bounds.push('≤ '+def.maximum);
 return bounds.join(' · ')
}
function parameterUnit(unit){
 const labels={loci:['loci','sites'],rapporto:['rapporto','ratio'],probabilita:['probabilità','probability'],proporzione:['proporzione','proportion'],letture:['letture','reads'],coefficiente:['coefficiente','coefficient'],'bitmask SAM':['flag SAM','SAM flags'],'log10(CPI)':['log₁₀(CPI)','log₁₀(CPI)']};
 return labels[unit]?.[L.language==='en'?1:0]||unit
}
function choiceLabel(v){return {all:t('allCompatible'),other_allele:t('heterozygous'),heterozygous:t('heterozygous'),both:t('bothSiteSelections'),all_compatible_sites:t('allCompatible'),heterozygous_child_sites:t('heterozygous')}[v]||v}
function displayValue(v){if(v==null)return t('unspecified');if(typeof v==='boolean')return t(v?'yes':'no');if(Array.isArray(v))return v.join(', ');if(typeof v==='object')return JSON.stringify(v);return String(v??'')}
function parameterRows(module,scope='draft',readonly=false,all=false){
 const w=state.settings[module];
 const values=scope==='defaults'?(state.preferences.scientific_settings?.[module]||{}):draftSettings()[module];
 // Translating the labels can stop a search matching the row being edited.
 const editing=document.activeElement?.dataset?.parameter;
 const entries=Object.entries(w.parameters||{}).filter(([key,def])=>parameterVisible(module,key,all)&&
  (state.view!=='catalog'||editing===`${module}|${key}|${scope}`||
   [L.field(key),L.description(key,def),t(phase(key))].join(' ').toLowerCase().includes(state.catalogSearch.toLowerCase())));
 const groups=[...new Set(entries.map(([key])=>phase(key)))];
 return groups.map(group=>{
  const rows=entries.filter(([key])=>phase(key)===group);
  const inactive=!readonly&&rows.some(([key])=>thresholdInactive(module,key,scope));
  const help=inactive?`<p class="notice" id="fetal-thresholds-help"><b>${t('thresholdsInactive')}</b><br>${t('fetalOutcomeHelp')}</p>`:'';
  return `<section class="parameter-group"><h3>${t(group)}</h3>${help}${rows.map(([key,def])=>{
   const value=values?.[key]===null?'':values?.[key]??def.default;
   const locked=!readonly&&thresholdInactive(module,key,scope);
   const attrs=`data-parameter="${module}|${key}|${scope}"`+(locked?' disabled aria-describedby="fetal-thresholds-help"':'');
   const formatValue=v=>key==='excluded_flags'?archivedFlagNames(v):def.choices?choiceLabel(v):displayValue(v);
   const meta=[[t('defaultValue'),formatValue(def.default)],[t('allowed'),range(def)],[t('unit'),parameterUnit(def.unit)]]
    .filter(([,v])=>v!==null&&v!==undefined&&v!=='').map(([k,v])=>`<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('');
   const control=readonly?`<b>${esc(formatValue(value))}</b>`:
    def.type==='boolean'?`<label class="check-row"><input type="checkbox" ${attrs} aria-label="${esc(L.field(key))}" ${value?'checked':''}><span>${t('enabled')}</span></label>`:
    def.choices?`<select class="input" ${attrs} aria-label="${esc(L.field(key))}">${def.choices.map(v=>`<option value="${esc(v)}" ${v===value?'selected':''}>${esc(choiceLabel(v))}</option>`).join('')}</select>`:
    `<input class="input" type="text" inputmode="decimal" ${attrs} value="${esc(value)}" ${def.minimum!==undefined?`data-min="${def.minimum}"`:''} ${def.maximum!==undefined?`data-max="${def.maximum}"`:''} ${def.nullable?`placeholder="${esc(t('unspecified'))}"`:''} data-step="${def.type==='integer'?'1':'any'}" aria-label="${esc(L.field(key))}">`;
   const reset=readonly?'':locked?`<span class="badge neutral">${t('thresholdInactive')}</span>`:
    button(t('reset'),'reset-param',{module,key,scope},'quiet small');
   return `<div class="parameter-row"><div><h3>${esc(L.field(key))}</h3><p>${esc(L.description(key,def))}</p><dl class="parameter-meta">${meta}</dl></div><div class="parameter-value">${control}${reset}</div></div>${key==='excluded_flags'&&!readonly?flagsEditor(module,value,scope):''}`;
  }).join('')}</section>`;
 }).join('');
}
const readFlags=[1,2,4,8,16,32,64,128,256,512,1024,2048];
function flagLabel(bit){return t('readFlag.'+bit)}
// Bitwise operators silently truncate fractional values and coerce invalid text to zero.
function validFlagMask(module,value){
 const {minimum,maximum}=state.settings[module].parameters.excluded_flags;
 return Number.isInteger(value)&&value>=minimum&&value<=maximum;
}
function flagsEditor(module,value,scope){
 const editable=[4,8,256,512,1024,2048],valid=validFlagMask(module,value);
 const options=editable.map(bit=>{
  const attrs=!valid?'disabled':(value&bit)?'checked':'';
  return `<label><input type="checkbox" data-flag="${module}|${bit}|${scope}" ${attrs}>${esc(flagLabel(bit))}</label>`;
 });
 return `<details class="disclosure"><summary>${L.field('excluded_flags')}</summary>`+
  `<div class="details-body flags">${options.join('')}</div></details>`;
}
function resourceFields(){
 const max=state.boot.execution_maxima;
 return [
  ['cpus','cpuLimit',1e-9,max.cpus],['memory_mb','memoryLimit',state.boot.execution_minima.memory_mb,max.memory_mb],['max_workers','maxWorkers',1,max.workers],
  ['dnp_pileup_workers','dnpPileupWorkers',1,max.workers],['dnp_r_workers','dnpRWorkers',1,max.workers],
  ['pids_limit','processLimit',16,1048576],['dnp_block_mib','blockSize',1,4096],['dnp_block_loci','blockLoci',1,1000000],
 ];
}
function resourceRangeError(code){
 if(typeof code!=='string'||!code.startsWith('execution.')||!state.boot?.execution_maxima)return '';
 const field=resourceFields().find(([key])=>code==='execution.'+key);
 if(!field)return '';
 const [key,label,min,max]=field;
 const cpu=key==='cpus';
 return t(cpu?'resourceNumberRange':'resourceIntegerRange')
  .replace('{field}',t(label)).replace('{min}',cpu?min.toFixed(9):min).replace('{max}',max);
}
const manualResourceEditors=new WeakSet();
function autoResourceValues(execution){
 const budget=state.environment?.automatic_analysis_budget;
 const defaults=state.boot.execution_defaults||{};
 return {cpus:budget?.cpu_limit,memory_mb:budget?.memory_capacity_mib,
  max_workers:execution.execution_mode==='serial'?1:budget?.reason==='capacity-unavailable'?null:budget?.worker_ceiling,
  pids_limit:null,dnp_block_mib:defaults.dnp_block_mib,dnp_block_loci:defaults.dnp_block_loci};
}
async function refreshAutomaticLimits(view){
 try{await reloadResources()}catch{/* A failed read clears the cached limits. */}
 if(state.view!==view||(view==='new'&&state.step!==2))return;
 const scope=view==='new'?'draft':'defaults';
 const values=autoResourceValues(view==='new'?state.draft.execution:state.preferences.execution);
 for(const key of ['cpus','memory_mb','max_workers']){
  const field=$(scope+'-'+key);
  if(field?.readOnly)field.value=values[key]??'';
 }
}
function customResources(execution){
 const defaults=state.boot.execution_defaults||{};
 return manualResourceEditors.has(execution)||resourceFields().some(([key])=>
  execution[key]!=null&&execution[key]!==defaults[key]);
}
function switchResourceMode(execution,manual){
 const automatic=autoResourceValues(execution),defaults=state.boot.execution_defaults||{};
 for(const [key,,min,max] of resourceFields()){
  const v=automatic[key];
  execution[key]=manual&&Number.isFinite(v)&&v>0&&v>=min&&v<=max?v:(defaults[key]??null);
 }
 if(manual)manualResourceEditors.add(execution);else manualResourceEditors.delete(execution);
}
function redrawResourceEditor(target){
 const expanded=target.closest?.('details')?.open;
 render();
 const input=target.id&&$(target.id);
 if(expanded&&input?.closest?.('details'))input.closest('details').open=true;
 input?.focus?.({preventScroll:true});
}
function executionFields(execution,scope='draft'){
 const it=L.language==='it',manual=customResources(execution),automatic=autoResourceValues(execution);
 const mode=select(it?'Profilo risorse':'Resource profile',scope+'-resource-mode',
  [['auto',t('automatic')],['manual',it?'Manuale':'Manual']],manual?'manual':'auto',`data-resource-mode="${scope}"`);
 const modules=selectedModules();
 const fields=resourceFields().filter(([key])=>scope!=='draft'||resourceVisible(key,modules));
 const limits=fields.map(([key,label,min,max])=>{
  const value=manual?execution[key]:automatic[key];
  const phaseLimit=key==='dnp_pileup_workers'||key==='dnp_r_workers';
  const empty=phaseLimit?(it?'Calcolato sui dati della fase':'Calculated from phase inputs'):key==='pids_limit'?(it?'Nessun limite aggiuntivo':'No additional limit'):
   (manual?t('automatic'):(it?'Disponibile all’avvio del motore':'Available when the engine starts'));
  const attrs=manual?`type="text" inputmode="decimal" data-min="${min}" data-max="${max}" data-step="${key==='cpus'?'any':'1'}" data-execution="${key}|${scope}"`:'readonly';
  return input(t(label),scope+'-'+key,value??(!manual&&phaseLimit&&execution.execution_mode==='serial'?1:''),`${attrs} placeholder="${esc(empty)}"`);
 }).join('');
 const help=it?'CPU, memoria e processi indicano i limiti prima della ripartizione tra esperimenti. Il motore sceglie i processi di ogni fase in base ai dati e alle risorse assegnate.':'CPU, memory and workers are ceilings before sharing between experiments. The engine selects workers for each phase from its data and the assigned resources.';
 return `<p class="help">${esc(help)}</p><div class="execution-grid section-gap">${mode}${select(t('mode'),scope+'-execution-mode',[['auto',t('automatic')],['serial',t('serial')]],execution.execution_mode||'auto',`data-execution="execution_mode|${scope}"`)}${limits}${select(t('hashes'),scope+'-input-hashes',[['auto',t('automatic')],['full',t('fullHashes')]],execution.input_hashes||'auto',`data-execution="input_hashes|${scope}"`)}</div>${scope==='draft'?`<label class="check-row section-gap"><input type="checkbox" data-execution="performance_diagnostics|${scope}" ${execution.performance_diagnostics?'checked':''}><span>${t('diagnostics')}</span></label>`:''}`;
}
const profileNameKey=name=>name.trim().replace(/\s+/g,' ');
function profileOptions(preferences){
 const names=Object.keys(preferences?.parameter_profiles||{}).sort((a,b)=>a.localeCompare(b,L.language));
 // Keep existing keys intact. Native select controls collapse repeated spaces,
 // so number any older duplicates and distinguish all profiles from defaults.
 const seen=new Map();
 const entries=names.map(name=>{
  const label=profileNameKey(name),index=(seen.get(label)||0)+1;
  seen.set(label,index);
  return [name,t('namedProfile')+(index>1?' '+index:'')+' · '+label];
 });
 return [['',t('personalDefaults')],...entries];
}
function renderProfilePicker(){
 const selected=state.profileChoice||'';
 return `<div class="section-gap">${select(t('parameterProfile'),'parameter-profile',profileOptions(state.baseline),selected,'data-field="profileChoice"')}<p class="help">${t('profileScope')}</p><div class="actions">${button(t('applyProfile'),'apply-profile')}${button(t('saveAsProfile'),'new-profile',{},'','plus')}${selected?button(t('removeProfile'),'remove-profile',{name:selected},'quiet'):''}</div></div>`;
}
function renderParameters(){return `<h2>${t('parameters')}</h2>${renderProfilePicker()}${selectedModules().map(m=>`<details class="disclosure" open><summary>${moduleName(m)}</summary><div class="details-body">${m==='cpin'?`<p class="help">${t('postnatalSelectionHelp')}</p>`:''}${parameterRows(m)}</div></details>`).join('')}<details class="disclosure"><summary>${t('execution')}</summary><div class="details-body">${executionFields(state.draft.execution)}</div></details>`}
let locusEditor=null;
function locusLabel(key){return key[0]+':'+key.slice(1).join('–')}
function reviewTargetLabel(target){
 return [moduleName(target.module),target.marker,target.biological_id,target.name,...target.regions.map(r=>r==='autosomes'?t('regionAutosomes'):r.toUpperCase()),...target.families].filter(Boolean).join(' · ');
}
function reviewSelections(reviewsByStep,targets=[]){
 return Object.entries(reviewsByStep||{}).flatMap(([step,reviews])=>Object.entries(reviews).map(([sample,review])=>{
  const target=targets.find(item=>item.step===step&&item.sample===sample);
  const title=target?reviewTargetLabel(target):step+' · '+sample;
  const retained=Number.isInteger(review.retained)&&Number.isInteger(review.total)?` · ${t('retainedLoci')} ${review.retained}/${review.total}`:'';
  const rows=review.loci.map((key,i)=>esc([locusLabel(key),review.reasons?.[i]].filter(Boolean).join(' · ')));
  return `<details class="disclosure"><summary>${esc(title)} · ${review.loci.length} ${t('excludedLoci')}${retained}</summary><p class="details-body">${rows.join('<br>')}</p></details>`;
 })).join('');
}
function canPauseCalling(){
 return state.draft.caller!=='tables'&&!state.draft.locus_reviews&&selectedModules().some(m=>!m.endsWith('-call'));
}
function callingReviewChoice(){
 if(!canPauseCalling())return '';
 return `<div class="review-block"><label class="check-row"><input type="checkbox" data-review-after-calling="true" ${state.draft.review_after_calling?'checked':''} aria-describedby="pause-help"><span>${t('pauseForReview')}</span></label>
  <p class="help" id="pause-help">${t('pauseForReviewHelp')}</p></div>`;
}
function reviewControls(){
 const selections=reviewSelections(state.draft.locus_reviews,state.preview?.reviewable_tables);
 if(!selections&&!state.draft.samples.some(sample=>sample.kind.endsWith('-table')))return '';
 return `<div class="review-block"><h3>${t('manualLoci')}</h3><p class="help">${t('manualLociScope')}</p>${selections}
  <div class="actions">${button(t('reviewCountTables'),'review-tables')}${selections?button(t('clearLocusSelections'),'clear-locus-reviews',{},'quiet'):''}</div></div>`;
}
async function checkDraftPlan({review=false}={}){
 if(startingDraft)return;
 const version=++planCheckVersion,revision=draftRevision,draft=state.draft,page=resultSession.version;
 // The review picker and Show planned steps validate the same draft. Only the
 // latest request may publish a plan or report a failure, even across controls.
 const cached=review&&!state.error&&state.preview;
 if(!cached&&(state.preview||state.error)){setPlan(null);refreshWizard()}
 if(review){
  locusEditor=null;
  modal(t('reviewCountTables'),esc(t('loading')));
 }
 const dialog=modalRevision;
 const current=()=>version===planCheckVersion&&draft===state.draft&&page===resultSession.version&&
  (!review||dialog===modalRevision&&state.view==='new');
 let preview;
 try{preview=cached||await rpc('plan.preview',{draft:submittedDraft()})}
 catch(error){
  if(!current())return;
  if(review)closeModal();
  if(revision===draftRevision)throw error;
  return;
 }
 if(!current())return;
 if(revision!==draftRevision){
  if(review)closeModal();
  toast(L.language==='it'?'La configurazione è cambiata. Verificala di nuovo.':'Configuration changed. Validate it again.');
  return;
 }
 setPlan(preview);refreshWizard();
 if(markerPanels.assemblyChange(preview))revealWizardTop();
 if(!review)return;
 const targets=preview.reviewable_tables||[];
 const items=targets.map((target,index)=>button(reviewTargetLabel(target),'review-table',{index})).join('');
 modal(t('reviewCountTables'),items?`<p class="help">${t('manualLociScope')}</p><div class="actions">${items}</div>`:empty(t('noReviewTables')));
}
function addReviewedLoci(editor,review){
 (review?.loci||[]).forEach((locus,i)=>{
  const key=JSON.stringify(locus);
  if(!editor.selected.has(key))editor.selected.set(key,{locus,reason:review.reasons?.[i]||''});
 });
}
function reusableReview(editor,source){
 if(!source||source.step===editor.target.step||source.sample!==editor.target.sample||source.marker!==editor.target.marker)return;
 const review=editor.draft.locus_reviews?.[source.step]?.[source.sample];
 if(review?.loci.length&&review.source_sha256===editor.digest)return review;
}
function currentReview(editor){
 return editor===locusEditor&&editor.draft===state.draft&&editor.revision===draftRevision&&
  editor.check===planCheckVersion&&editor.preview===state.preview?.preview_id&&state.view==='new';
}
function reuseLoci(index){
 const editor=locusEditor;
 if(!editor?.page||!currentReview(editor))return;
 const review=reusableReview(editor,state.preview?.reviewable_tables[index]);
 if(!review)return;
 addReviewedLoci(editor,review);
 return loadLocusPage(editor,editor.page.offset,editor.query);
}
async function loadLocusPage(editor,offset,query){
 const sequence=++editor.sequence,generation=modalRevision;
 const current=()=>currentReview(editor)&&sequence===editor.sequence&&generation===modalRevision;
 try{
  const page=await rpc('plan.loci',{preview_id:editor.preview,step:editor.target.step,sample:editor.target.sample,offset,query});
  if(!current())return;
  if(editor.digest&&editor.digest!==page.source_sha256)
   throw Object.assign(new Error(t('reviewSourceChanged')),{code:'input_changed'});
  editor.digest=page.source_sha256;editor.page=page;editor.query=query;
  const rows=page.rows.map((row,index)=>{
   const key=JSON.stringify(row.locus),label=locusLabel(row.locus);
   const selected=editor.selected.get(key);
   const reason=`<input class="input" id="locus-reason-${index}" data-locus-reason="${index}" maxlength="500" aria-label="${esc(t('locusReason')+' '+label)}" placeholder="${esc(t('locusReason'))}" value="${esc(selected?.reason||'')}" ${selected?'':'hidden'}>`;
   return `<tr><td><label><input type="checkbox" data-locus-index="${index}" aria-label="${esc(t('excludeLocus')+' '+label)}" ${selected?'checked':''}> ${esc(label)}</label>${reason}</td>${['REF','ALT','N_REF','N_ALT','N_Other'].map(col=>`<td>${esc(row[col]??'—')}</td>`).join('')}</tr>`;
  }).join('');
  const pager=`<div class="actions">${offset?button(t('previous'),'review-page',{offset:Math.max(0,offset-page.limit)},'small'):''}${offset+page.rows.length<page.matched?button(t('next'),'review-page',{offset:offset+page.limit},'small'):''}</div>`;
  const cpi=['cpi','cpin'].includes(editor.target.module);
  const scope=cpi?state.preview.reviewable_tables.filter(t=>t.step===editor.target.step):[];
  const scopeText=scope.length?`<p>${t('cpiLocusScope')} ${esc([...new Set(scope.flatMap(t=>t.families))].join(', '))} · ${esc(scope.map(t=>t.biological_id).join(', '))}</p>`:'';
  const choices=state.preview.reviewable_tables.map((source,index)=>reusableReview(editor,source)?
   button(reviewTargetLabel(source),'reuse-loci',{index},'small'):'').join('');
  const reuse=choices?`<details class="disclosure"><summary>${t('reuseLoci')}</summary><p class="help">${t('reuseLociHelp')}</p><div class="actions">${choices}</div></details>`:'';
  modal(reviewTargetLabel(editor.target),`${scopeText}<p class="help">${t('markToExclude')}</p>${reuse}<div class="form-row">${input(t('locusSearch'),'locus-query',query)}${button(t('search'),'review-search')}</div>
   <div class="table-scroll"><table class="table"><caption>${offset+(rows?1:0)}–${offset+page.rows.length} / ${page.matched}</caption><thead><tr><th>${t('excludeLocus')}</th><th>REF</th><th>ALT</th><th>N_REF</th><th>N_ALT</th><th>N_Other</th></tr></thead><tbody>${rows}</tbody></table></div>${pager}
   <p role="status" id="locus-count">${editor.selected.size} ${t('excludedLoci')}</p><p role="alert" id="locus-review-error"></p>`,
   button(t(cpi?'applyCpiLoci':'applyLocusSelection'),'apply-loci',{},'primary'),'review-tables');
 }catch(error){if(current())reviewError(error)}
}
async function editLoci(index){
 const target=state.preview?.reviewable_tables?.[index];
 if(!target)return;
 const review=state.draft.locus_reviews?.[target.step]?.[target.sample];
 const editor={target,draft:state.draft,revision:draftRevision,check:planCheckVersion,
  preview:state.preview.preview_id,digest:review?.source_sha256,
  selected:new Map(),sequence:0};
 addReviewedLoci(editor,review);
 locusEditor=editor;
 await loadLocusPage(editor,0,'');
}
async function applyLoci(){
 const editor=locusEditor;
 if(!editor?.page||!currentReview(editor))return;
 const generation=modalRevision,sequence=++editor.sequence;
 const {step,sample}=editor.target;
 const current=()=>currentReview(editor)&&generation===modalRevision&&sequence===editor.sequence;
 try{
  const selection=[...editor.selected.values()];
  const preview=await rpc('plan.review_loci',{preview_id:editor.preview,step,sample,source_sha256:editor.digest,
   loci:selection.map(item=>item.locus),reasons:selection.map(item=>item.reason)});
  if(!current())return;
  if(preview.fetal_region_excluded){
   $('locus-review-error').innerHTML=esc(preview.fetal_region_excluded)+
    (canSkipFetal()?button(t('skipFetal'),'skip-fetal'):'');
   return;
  }
  for(const key of ['locus_reviews','locus_review_families']){
   if(Object.keys(preview[key]).length)state.draft[key]=preview[key];else delete state.draft[key];
  }
  invalidate();state.preview=preview;closeModal();render();
 }catch(error){if(current())reviewError(error)}
}
function reviewError(error){
 // Editing errors are recoverable in the dialog. A lost input or expired
 // token invalidates the plan itself, including the Start shortcut.
 const field=$('locus-review-error');
 if(field&&!['input_changed','input_unavailable','preview_expired','storage_changed'].includes(error.code)){
  field.textContent=humanError(error);return;
 }
 setPlan(null);closeModal();throw error;
}
function familyReview(resolveSample){
 function block(module,family,marker,resolve){
  const title=[moduleName(module),marker,family.id].filter(Boolean).map(esc).join(' · ');
  const details=familyRoles[module].map(role=>{
   const {id,path}=resolve(family[role]);
   const source=path?`<div class="path">${esc(path)}</div>`:'';
   return `<dt>${esc(familyLabel(module,role))}</dt><dd>${esc(id||t('assign'))}${source}</dd>`;
  }).join('');
  return `<div class="review-block"><h3>${title}</h3><dl class="review-list">${details}</dl></div>`;
 }
 const preview=state.preview;
 if(preview?.samples&&!preview.after_review){
  return preview.steps.map(({workflow,parameters,inputs})=>{
   if(!Object.hasOwn(familyRoles,workflow))return '';
   const families=inputs?.pairs||inputs?.trios||[];
   return families.map(family=>block(workflow,family,parameters.marker_type,resolveSample)).join('');
  }).join('');
 }
 // Before validation (or while the analysis is deferred), show a file only
 // when the biological ID alone identifies it unambiguously.
 const files=new Map();
 for(const {id,path} of familySamples())files.set(id,files.has(id)?null:path);
 const resolve=id=>({id,path:files.get(id)});
 return selectedModules().filter(module=>Object.hasOwn(familyRoles,module)).map(module=>
  state.draft.families[module].map(family=>block(module,family,'',resolve)).join('')).join('');
}
function reviewedStep(step,resolveSample){
 const workflow=step.workflow||step.module,params=step.parameters;
 const title=[moduleName(workflow),params?.marker_type,step.inputs?.sample].filter(Boolean).map(esc).join(' · ');
 const lines=[title],settings=params?.scientific_settings;
 if(workflow==='contamination'&&step.inputs?.samples){
  // The verified inputs already contain the ordered union for this marker.
  const ids=step.inputs.samples.map(ref=>resolveSample(ref).id);
  lines.push(esc(t('samples')+' · '+ids.join(', ')));
 }
 // Show the verified plan, including the fallback when both fetal filters were left blank.
 const parameter=(key,suffix='')=>{
  const value=settings[key];
  const shown=value==null?t('disabled'):String(value).replace('.',L.language==='it'?',':'.')+suffix;
  return esc(L.field(key)+' · '+shown);
 };
 if(['cpi','fetal-sex'].includes(workflow)&&settings&&Object.hasOwn(settings,'min_fetal_reads')&&
    Object.hasOwn(settings,'min_fetal_percent')){
  lines.push(parameter('min_fetal_reads')+' / '+parameter('min_fetal_percent','%'));
 }
 if(workflow==='cpi'&&settings&&Object.hasOwn(settings,'log_cpi_upper'))lines.push(parameter('log_cpi_upper'));
 return `<li>${lines.join('<br>')}</li>`;
}
function renderReview(){
 const d=state.draft,processed=state.preview?.samples,branches=state.preview?.analyses_by_marker||d.branches;
 const labels=processed?[...new Set(processed.map(sample=>sample.biological_id||sample.id||sample.sample_id))]:draftSampleNames();
 // A biological ID can refer to several maternal files. Only the step's
 // internal sample reference identifies the input used for this marker.
 const samples=new Map((processed||[]).map(row=>[row.sample_id,row]));
 const resolveSample=ref=>{
  const row=samples.get(ref.sample);
  return {id:row?.biological_id||ref.sample,path:row?.original_path};
 };
 return `<h2>${t('review')}</h2>${markerPanels.review()}${demoRevision===draftRevision?demoExpectedResults():''}${state.jobs.some(job=>!terminal(job))?notice(t('concurrentWarning'),'warning'):''}<div class="review-block"><dl class="review-list"><dt>${t('experimentName')}</dt><dd>${esc(d.name)}</dd><dt>${t('samples')}</dt><dd>${labels.map(esc).join(', ')||t('emptyValue')}</dd><dt>${t('markers')}</dt><dd>${displayMarkers().join(' / ')}</dd>${d.reference&&d.samples.some(s=>s.kind==='bam')?`<dt>${t('reference')}</dt><dd class="path">${esc(d.reference_id?assemblyLabel((state.preview?.reference_genome||d.reference_genome)?.build||referenceForm('new').build)+' · ':'')}${esc(d.reference)}</dd>`:''}</dl></div>${bamIndexSummary(state.preview?.alignment_indexes||draftIndexRows(d))}<div class="review-block"><h3>${t('expectedResults')}</h3>${fetalReview()}${activeMarkers().map(marker=>{const analyses=[...(callerRuns(marker)?[t('genotypes')]:[]),...(branches[marker]||[]).map(moduleName)];return `<p><b>${marker}</b> · ${analyses.length?analyses.join(' · '):t('noMarkerAnalysis')}</p>`}).join('')}</div>${familyReview(resolveSample)}${callingReviewChoice()}${d.review_after_calling&&canPauseCalling()?'':reviewControls()}<div class="review-block"><h3>${t('resultLocation')}</h3><p>${t('archive')} → ${esc(d.name)} → ${t('results')}</p>${state.preview?.results_dir?`<p class="path">${esc(state.preview.results_dir)}</p>`:''}</div>${state.preview?`<div class="section-gap">${notice(t('validated'))}<ol class="plan-list">${state.preview.steps.map(step=>reviewedStep(step,resolveSample)).join('')}</ol></div>`:`<p class="help section-gap">${t('startChecksHelp')}</p>`}<div class="actions section-gap">${startingDraft===d?`<span class="start-check" role="status"><span aria-hidden="true" class="check-spinner ${state.motion?'':'paused'}"></span>${t('checkingPlan')}</span>`:button(t('showPlan'),'validate-plan',{},'quiet small')}</div>`}
function analysisBusy(){return Boolean(startingDraft)||state.jobs.some(job=>!terminal(job))}
// Preference edits can invalidate an offer while its final request is still
// pending. Keep the installation visible and block further submissions until
// the service reports its outcome.
let activeInstall=null;
function updateBusy(){return activeInstall!==null||['downloading','preparing_install','install_unknown','handoff_started','revealing'].includes(state.update?.status)}
function renderNew(){
 const d=state.draft,outcomes=selectedModules();
 const steps=['samples','analysis','parameters','review'].map((key,i)=>
  `<button id="wizard-step-${i}" class="step ${state.step===i?'active':''}" data-action="step" data-index="${i}" role="tab" aria-selected="${state.step===i}"><span>${i+1}</span>${t(key)}</button>`).join('');
 const forward=state.step<3?button(t('continue'),'step',{index:state.step+1},'primary','arrow'):
  updateBusy()?notice(t('error.analysis_after_update'),'warning'):
  `<button class="button primary" data-action="start-analysis" ${startingDraft?'disabled aria-busy="true"':''}>${icon('play')}${t('startAnalysis')}</button>`;
 return heading(t('new'),t('newCopy'))+`<div class="form-layout section-gap">
  <section class="panel wizard-panel" id="experiment-wizard">
   <div class="wizard-toolbar">
    <div class="steps" role="tablist" aria-label="${t('new')}">${steps}</div>
    <div class="actions wizard-actions">${state.step?button(t('back'),'step',{index:state.step-1},'','back'):''}${forward}</div>
   </div>
   <div class="panel-body">${state.error?notice(state.error,'error'):''}${[renderInputs,renderAnalyses,renderParameters,renderReview][state.step]()}</div>
  </section>
  <aside class="side-summary"><h3>${t('review')}</h3><dl><div><dt>${t('name')}</dt><dd id="draft-name-summary">${esc(d.name)||'—'}</dd></div><div><dt>${t('samples')}</dt><dd id="draft-samples-summary">${draftSampleNames().length}</dd></div><div><dt>${t('markers')}</dt><dd>${displayMarkers().join(' / ')||'—'}</dd></div><div class="wizard-outcomes"><dt>${t('expectedResults')}</dt><dd>${outcomes.length?`<ul>${outcomes.map(module=>`<li>${esc(moduleName(module))}</li>`).join('')}</ul>`:'—'}</dd></div></dl></aside>
 </div>`
}
function wizardMessage(key){
 if(!key)return '';
 if(key==='fetalRegionalPanels'&&state.draft.fetal_sex)return t(key)+' '+missingFetalRoles(state.draft.fetal_sex).join(', ')+'.';
 return t(key);
}
function showWizardStep(index,key=''){
 state.step=index;state.errorSource=key;state.error=wizardMessage(key);render();
 $('wizard-step-'+index).focus({preventScroll:true});
 revealWizardTop();
}
function revealWizardTop(){
 // Align the whole panel to keep its alert below the sticky step bar.
 const panel=$('experiment-wizard');
 if(window.scrollY>0&&panel&&panel.getBoundingClientRect().top<0)panel.scrollIntoView({block:'start'});
}
// Disabling the triggering button drops focus before a native picker or
// validation request opens. Its replacement may be a different control.
function wizardFocusAfterAction(button){
 const {action,key}=button.dataset;
 if(document.activeElement!==button||!['choose-path','reference-register','add-samples','validate-plan'].includes(action)||
    !button.closest('#experiment-wizard'))return;
 const {draft,step}=state;
 return ()=>{
  if(document.activeElement!==document.body||state.view!=='new'||state.draft!==draft||state.step!==step||
     $('modal-root').firstChild)return;
  if(state.error||(action==='validate-plan'&&markerPanels.assemblyChange())){
   $('wizard-step-'+step)?.focus({preventScroll:true});
   return;
  }
  const selector=`[data-action="${action}"]`+(key?`[data-key="${CSS.escape(key)}"]`:'');
  // Registering a local FASTA replaces Browse with the saved-file list.
  const next=$('experiment-wizard')?.querySelector(selector)||(key==='reference'?$('new-registered-fasta'):null);
  const section=next?.closest('details');
  if(section)section.open=true;
  next?.focus();
 };
}
function renderArchive(){if(state.run)return renderRun();return heading(t('archive'),t('archiveCopy'),button(t('openFolder'),'import-run',{},'','archive')+button(t('new'),'navigate',{view:'new'},'primary','plus'))+`<section class="panel"><div class="panel-body"><div class="toolbar"><input class="input stretch" id="archive-search" maxlength="1000" placeholder="${t('archiveSearch')}" aria-label="${t('search')}" value="${esc(state.archiveSearch)}" data-search="archive">${select(t('status'),'archive-status',[['all',t('all')],['succeeded',t('succeeded')],['failed',t('failed')],['running',t('running')],['interrupted',t('interrupted')],['unknown',t('unknown')]],state.archiveStatus,'data-field="archiveStatus"')}${select(t('markers'),'archive-marker',[['all',t('all')],['DNP','DNP'],['SNP','SNP']],state.archiveMarker,'data-field="archiveMarker"')}</div></div><div id="archive-results">${archiveRows()}</div></section>`}
function jobProgress(job){const p=job.progress;if(p&&Number.isFinite(p.completed)&&Number.isFinite(p.total)&&p.total>0)return Math.max(0,Math.min(100,p.completed/p.total*100));if(typeof p==='number')return Math.max(0,Math.min(100,p));if(p&&typeof p==='object'){const value=p.percent??p.percentage??p.overall_percent;if(Number.isFinite(Number(value)))return Math.max(0,Math.min(100,Number(value)))}return null}
function terminal(job){return ['succeeded','completed','failed','cancelled','canceled','interrupted','planned'].includes(job.status)}
function jobDisplayStatus(job){
 if(job.status==='running'&&job.progress?.phase==='waiting-for-resources')return 'queued';
 return job.status;
}
function activityIndicator(jobs){
 const active=jobs.filter(job=>!terminal(job));
 const waiting=active.filter(job=>jobDisplayStatus(job)==='queued').length;
 return [[active.length-waiting,'running'],[waiting,'queued']].filter(([n])=>n).map(([n,key])=>n+' · '+t(key)).join(' / ');
}
function progressLabel(p, withSamples=true){if(!p)return '';const phases={'verify-bai':['Verifica del BAI sul BAM completo','Checking the BAI against the entire BAM'],'waiting-for-resources':['In attesa di CPU e memoria disponibili','Waiting for available CPU and memory'],'preparing-runtime':['Avvio dell’ambiente di calcolo','Starting the computation environment'],'verifying-engine':['Verifica del motore di analisi','Checking the analysis engine'],'checking-inputs':['Verifica degli input','Checking inputs'],'preparation':['Preparazione degli input','Preparing inputs'],'plan-preflight':['Verifica del piano','Checking plan'],'presentation-preparation':['Preparazione dei risultati','Preparing results'],'r-execution':['Calcolo R','R computation'],'output-validation':['Controllo dei risultati','Checking outputs'],'presentation-finalization':['Esportazione dei risultati','Exporting results'],'plan-presentation':['Riepilogo delle analisi','Analysis summary'],'pileup':['Preparazione del pileup','Preparing pileup'],'pileup-index':['Indicizzazione del pileup','Indexing pileup'],'pileup-reading':['Lettura del pileup','Reading pileup'],'dnp-processing':['Calcolo DNP','DNP computation'],'plots':['Creazione dei grafici','Creating plots'],'dnp-indexed-selection':['Selezione delle letture','Selecting reads'],'snp-target-selection':['Selezione delle letture sulle regioni del pannello SNP','Selecting reads that overlap the SNP panel'],'dnp-target-selection':['Selezione delle letture sulle regioni del pannello DNP','Selecting reads that overlap the DNP panel'],'dnp-indexed-pileup':['Pileup dalle regioni indicizzate','Pileup from indexed regions'],'dnp-pileup':['Preparazione pileup DNP','Preparing DNP pileup']};const phase=phases[p.phase]?.[L.language==='en'?1:0]||p.phase||t('progressUnknown');return [p.workflow?moduleName(p.workflow):'',phase,...(withSamples?p.sample_ids||[]:[])].filter(Boolean).join(' · ')}
function elapsedTime(job){
 const started=Date.parse(job.created_at||job.started_at||''),finished=job.finished_at?Date.parse(job.finished_at):Date.now();
 if(!Number.isFinite(started)||!Number.isFinite(finished))return '';
 const seconds=Math.max(0,Math.floor((finished-started)/1000)),minutes=Math.floor(seconds/60),hours=Math.floor(minutes/60);
 return t('elapsed')+': '+(hours?hours+' h ':'')+(minutes?minutes%60+' min ':'')+seconds%60+' s';
}
function progressText(job){const p=jobProgress(job);return p===null?t('progressUnknown'):format(p,1)+' % · '+t('currentPhase')}
function phaseTitle(job){
 if(job.status==='queued'&&!job.progress?.phase)return t('waitingToPrepare');
 const label=progressLabel(job.progress,false);
 return label||job.message||(terminal(job)?t(job.status):t('preparingAnalysis'));
}
function sampleLabel(job){
 const current=job.progress?.sample_ids||[];
 if(current.length)return current.join(', ');
 if(job.only_sample)return job.only_sample;
 return job.sample_count?t('samplesInExperiment')+' · '+format(job.sample_count,0):'—';
}
function eventsMarkup(job){
 const events=job.events||[];
 return events.map(event=>{
  const time=new Date(event.at);
  const label=Number.isNaN(time.getTime())?'':time.toLocaleTimeString(L.language==='en'?'en-GB':'it-IT');
  return `<li><time datetime="${esc(event.at)}">${esc(label)}</time> ${esc(progressLabel(event.progress))}</li>`;
 }).join('');
}
function logText(entry){return entry.error||entry.lines.join('\n')||(entry.revision===null?t('loading'):t('noLogEntries'))}
async function refreshJobLog(job){
 const entry=visibleLogs.get(job.id);
 if(!entry||entry.busy||entry.revision===job.log_revision)return;
 entry.busy=true;
 try{
  const result=await rpc('jobs.logs',{job_id:job.id,after:entry.revision??0});
  if(visibleLogs.get(job.id)!==entry)return;
  entry.lines=(result.reset?result.lines:entry.lines.concat(result.lines)).slice(-result.limit);
  entry.revision=result.revision;entry.error='';
 }catch(error){entry.error=humanError(error)}
 finally{
  entry.busy=false;
  if(state.view==='activity'&&visibleLogs.get(job.id)===entry){
   const el=$('job-log-'+job.id);
   if(el){const atEnd=el.scrollHeight-el.scrollTop-el.clientHeight<20;el.textContent=logText(entry);if(atEnd)el.scrollTop=el.scrollHeight}
  }
 }
}
function dnaLoader(){return `<div class="dna-loader helix ${state.motion?'':'paused'}" aria-hidden="true">${Array.from({length:10},(_,i)=>`<span class="dna-rung" style="--rung:${i}"></span>`).join('')}</div>`}
const workerReasons={
  'workload-memory-budget':['La stima di memoria limita il numero di processi.','Estimated memory use limits the worker count.'],
  'workload-memory-unavailable':['Memoria richiesta non stimabile.','Memory requirements could not be estimated.'],
  'workload-exceeds-budget-serial':['La memoria stimata supera quella assegnata. Esecuzione seriale.','Estimated memory exceeds the allocation. Running serially.'],
  'shared-budget-child':['Questa attività è già parte di un gruppo parallelo.','This task is already running inside a parallel group.'],
  'fixed-capacity-task-budget':['Il piano tiene conto dei limiti assegnati e delle attività disponibili.','The plan accounts for the allocation and available tasks.'],
  'memory-budget':['La memoria disponibile limita il numero di processi.','Available memory limits the worker count.'],
  'task-count':['Il numero di attività indipendenti disponibili limita i processi utilizzabili.','The number of independent tasks limits the workers the phase can use.'],
  'global-cap':['È stato raggiunto il limite complessivo dei processi per l’esperimento.','The experiment’s overall worker limit was reached.'],
  'requested-serial':['L’esperimento è stato avviato in modalità seriale.','The experiment was started in serial mode.'],
  'acquisition-memory-budget':['Il budget di memoria per il pileup limita i processi utilizzabili.','The pileup memory budget limits the worker count.'],
  'acquisition-capacity-task-budget':['Il conteggio è limitato dalle risorse concesse alla fase e dai cromosomi del pannello.','The allocation is bounded by the phase resources and the panel chromosomes.'],
  'workload-not-observed':['Il motore non disponeva di una stima del carico per assegnare altri processi.','The engine had no workload estimate to allocate additional workers.'],
  'single-worker':['È previsto un solo processo per il pileup.','One worker was allocated to pileup.'],
  'single-worker-budget':['Le risorse assegnate consentono un solo processo per il pileup.','The resource allocation allows one pileup worker.'],
  'shared-worker-limit':['Il campione ha ricevuto un solo processo di calcolo.','The sample was assigned one compute worker.'],
  'single-chromosome':['Il pannello interessa un solo cromosoma.','The panel covers one chromosome.'],
  'indexed-chromosomes':['Il pannello e le risorse consentono di elaborare più cromosomi insieme.','The panel and available resources allow chromosomes to run in parallel.'],
  'depth-budget':['La memoria disponibile non consente di elaborare più cromosomi insieme.','The available memory does not support processing multiple chromosomes together.'],
  'non-coordinate-header':['L’intestazione del BAM non indica un ordinamento per coordinate.','The BAM header does not declare coordinate sorting.'],
  'ambiguous-contig':['Alcuni nomi dei cromosomi non consentono la lettura per regione.','Some chromosome names cannot be used in a regional query.'],
  'paired-read-overlap':['Per correggere le sovrapposizioni di queste letture appaiate, samtools deve elaborare i cromosomi insieme.','To correct overlaps between these paired reads, samtools needs to process the chromosomes together.'],
  'overlap-check-unavailable':['Per preservare la correzione delle sovrapposizioni tra letture appaiate, il motore le elabora insieme quando non può verificare che sia possibile suddividerle per cromosoma.','The engine processes paired reads together to preserve overlap correction when it cannot verify that splitting them by chromosome is safe.'],
  'regional-read-failed':['La lettura per cromosoma non è riuscita.','Chromosome access failed.'],
  'target-selection-failed':['La selezione delle letture del pannello non è riuscita.','Panel read selection failed.'],
  'private-target-read-failed':['La lettura della copia delle regioni selezionate non è riuscita.','Reading the selected panel copy failed.'],
  'cram-sequential':['Scansione ordinata del CRAM','Ordered CRAM scan'],
  'target-index-unavailable':['Non è stato possibile preparare gli indici temporanei delle regioni del pannello.','The temporary indices for the panel regions could not be prepared.']
 };
const acquisitionMethods={
 'sequential-scan':['Lettura sequenziale dei file originali','Sequential scan of the original alignments'],
 'private-alignment-index':['Lettura diretta del BAM originale per cromosoma con l’indice dell’esperimento','Direct chromosome access to the original BAM using this experiment’s index'],
 'private-target-index':['Lettura per cromosoma della copia indicizzata delle letture selezionate','Chromosome access to an indexed copy of the selected reads'],
 'private-target-scan':['Lettura sequenziale delle regioni selezionate per il pannello','Sequential scan of reads selected for the panel']
};
const phaseNames={
 'Analisi':['Analisi','Analysis'],'Campioni SNP':['Campioni SNP','SNP samples'],
 'DNPcall e SNPcall':['DNPcall e SNPcall','DNPcall and SNPcall'],
 'dnp-blocks':['Blocchi DNP','DNP blocks'],'dnp-sample-blocks':['Blocchi DNP per campione','DNP sample blocks'],
 'snp-read-groups':['Gruppi di letture SNP','SNP read groups'],'snp-likelihood-loci':['Verosimiglianza per SNP','SNP likelihoods'],
 'snp-samples':['Campioni SNP','SNP samples'],'caller-overlap':['Esecuzione dei caller','Caller scheduling'],
 'cpi-pairs':['Coppie CPI','CPI pairs'],'cpin-trios':['Trii CPI','CPI trios'],'cpi-thresholds':['Soglie CPI','CPI thresholds'],
 'cpi-cutoffs':['Pannelli CPI','CPI panels'],'contamination-rows':['Righe per la contaminazione','Contamination rows'],
 'contamination-samples':['Campioni per la contaminazione','Contamination samples']
};
function phaseResourceMarkup(data){
 const en=L.language==='en',lang=en?1:0,b=data.budget,unset=t('notAvailable');
 const label=key=>Object.hasOwn(phaseNames,key)?phaseNames[key][lang]:key;
 const count=v=>v==null?unset:format(v,0);
 const memory=v=>v==null?unset:format(v,0)+' MiB';
 const cpu=v=>v==null?unset:format(v,3)+' CPU';
 const fields=[[t('cpuLimit'),cpu(b.cpu_limit)],[t('memoryLimit'),memory(b.memory_capacity_mib)],
               [t('phaseMemory'),memory(b.memory_budget_mib)],[t('phaseCeiling'),count(b.worker_ceiling)]];
 const summary='<dl class="detail-values">'+fields.map(([name,value])=>`<div><dt>${esc(name)}</dt><dd>${esc(value)}</dd></div>`).join('')+'</dl>';
 const rows=data.phases.map(p=>{
  const task=p.kind==='tasks';
  const step=label(p.step),phase=task?label(p.phase):p.phase+' · samtools';
  const reason=Object.hasOwn(workerReasons,p.reason)?workerReasons[p.reason][lang]:null;
  const access=Object.hasOwn(acquisitionMethods,p.access)?acquisitionMethods[p.access][lang]:null;
  const limits=[p.cpu!=null?cpu(p.cpu):null,p.memory_mib!=null?memory(p.memory_mib):null,
   p.ceiling!=null?t('phaseCeiling')+' '+count(p.ceiling):null,
   p.planned!=null?t('phasePlanned')+' '+count(p.planned):null].filter(Boolean).join(' · ');
  const measured=(p.lower_bound?t('atLeast')+' ':'')+count(p.observed);
  const title=[step,phase].filter((item,i,all)=>item&&all.indexOf(item)===i).join(' · ');
  return `<tr><td><b>${esc(title)}</b>${[access,limits,reason].filter(Boolean).map(s=>'<p class="help">'+esc(s)+'</p>').join('')}</td><td>${esc(count(p.workers))}</td><td>${esc(measured)}<p class="help">${t(task?'phaseTasks':'phaseProcesses')}</p></td></tr>`;
 }).join('');
 const table=rows?`<div class="table-scroll"><table class="table phase-resources"><thead><tr><th>${t('phaseName')}</th><th>${t('phaseAssigned')}</th><th>${t('phasePeak')}</th></tr></thead><tbody>${rows}</tbody></table></div>`:notice(t('noPhaseDetails'));
 return summary+'<p class="help">'+t('phaseObservedHelp')+'</p>'+(data.incomplete?notice(t('partialPhaseDetails'),'warning'):'')+table;
}
function dnpAcquisitionMarkup(decisions,showAll=false,reductions=[]){
 const english=L.language==='en';
 const reasons=workerReasons;
 const warnings=reductions.map(d=>{
  const phase=(d.phase==='pileup'?(english?'DNP pileup':'Pileup DNP'):(english?'DNP R calculation':'Calcolo R DNP'))+(d.step_id?' ('+d.step_id+')':'');
  const counts=english?`Requested workers: ${d.requested}. Assigned: ${d.assigned}.`:`Processi richiesti: ${d.requested}. Assegnati: ${d.assigned}.`;
  const plan=d.planned&&d.planned!==d.assigned&&d.planned!==d.requested?(english?` Intermediate plan: ${d.planned}.`:` Piano intermedio: ${d.planned}.`):'';
  const reason=Object.hasOwn(reasons,d.reason)?reasons[d.reason][english?1:0]:(english?'The phase summary records the allocation without a specific reason.':'Il riepilogo della fase registra il conteggio senza specificarne il motivo.');
  return `<div class="notice warning">${icon('info')} ${esc(phase+' · '+counts+plan+' '+reason)}</div>`;
 }).join('');
 return warnings+(decisions||[]).map(d=>{
  if(!Object.hasOwn(acquisitionMethods,d.method))return '';
  const route=acquisitionMethods[d.method][english?1:0];
  const reason=Object.hasOwn(reasons,d.reason)?reasons[d.reason][english?1:0]:'';
  const phase=(english?'DNP pileup':'Pileup DNP')+(decisions.length>1&&d.step_id?' ('+d.step_id+')':'');
  if(d.workers<d.planned_workers&&!reductions.some(item=>item.phase==='pileup'&&item.step_id===d.step_id)){
   const count=english?`workers reduced from ${d.planned_workers} to ${d.workers}`:`processi ridotti da ${d.planned_workers} a ${d.workers}`;
   return `<div class="notice warning">${icon('info')} ${esc(phase+' · '+count+'. '+[reason,route+'.'].filter(Boolean).join(' '))}</div>`;
  }
  return showAll?`<p class="help">${esc(phase+' · '+route+(d.workers?(english?' · Assigned workers: ':' · Processi assegnati: ')+d.workers:'')+(reason?'. '+reason:''))}</p>`:'';
 }).join('');
}
function experimentErrorMarkup(item){
 const {error,status,persistence_error:storage,log_error:logError}=item;
 if(!error&&!storage&&!logError&&!item.admission_warning)return '';
 const message=experimentMessage(item.error_code??error?.code,item.error_filename??error?.filename);
 const diagnostic=typeof error==='string'?error:error?.message??JSON.stringify(error);
 const interrupted=status==='interrupted'||status==='cancelled';
 let content='';
 if(error&&diagnostic!==storage){
  const summary=message||t(interrupted?'experimentError.interrupted':'experimentError.unknown');
  content=notice(summary,interrupted?'warning':'error');
 }
 if(storage)content+=notice(t('experimentSaveFailed'),'error');
 if(logError)content+=notice(t('experimentLogIncomplete'),'warning');
 if(item.admission_warning)content+=notice(t('experimentReleaseWarning'),'warning');
 const details=[...new Set([error&&diagnostic,storage,logError])].filter(Boolean).join('\n');
 if(details&&details!==message){
  const expanded=!message&&!storage?' open':'';
  content+=`<details class="disclosure"${expanded}><summary>${t('experimentDiagnostic')}</summary><div class="details-body"><pre class="original-text">${esc(details)}</pre></div></details>`;
 }
 return content;
}
function renderJobCard(job){
  const status=jobDisplayStatus(job),waiting=status==='queued';
  const p=jobProgress(job),indeterminate=p===null&&!terminal(job);
  const log=visibleLogs.get(job.id);
  return `<section class="panel section-gap" data-job-card="${esc(job.id)}" data-job-status="${esc(status)}" data-job-run="${esc(job.run_id||'')}" data-dnp-decisions="${job.dnp_acquisitions?.length||0}"><div class="progress-card">
   <div class="job-header"><h2>${esc(job.name||job.run_name||job.id)}</h2>${badge(status)}</div>
   <dl class="job-facts"><div><dt>${t(terminal(job)?'lastPhase':'activityPhase')}</dt><dd data-job-phase>${esc(phaseTitle(job))}</dd></div><div><dt>${t('samples')}</dt><dd data-job-sample>${esc(sampleLabel(job))}</dd></div></dl>
   ${!waiting&&!terminal(job)?`<div class="job-progress">${dnaLoader()}<div><span data-job-progress-text>${progressText(job)}</span><p class="help" data-job-elapsed>${esc(elapsedTime(job))}</p></div></div>`:`<p class="help" data-job-elapsed>${esc(elapsedTime(job))}</p>`}
   ${waiting?'':`<div class="progress-track ${indeterminate?'indeterminate':''} ${state.motion?'':'paused'}" role="progressbar" aria-label="${esc(t('currentPhase'))}" aria-valuemin="0" aria-valuemax="100" ${p===null?'':`aria-valuenow="${p}"`}><span ${indeterminate?'':`style="width:${p??(job.status==='succeeded'?100:0)}%"`}></span></div>`}
   ${dnpAcquisitionMarkup(job.dnp_acquisitions)}
   ${experimentErrorMarkup(job)}
   <section class="job-events" ${job.events?.length?'':'hidden'}><h3>${t('recentActivity')}</h3><ol data-event-revision="${job.event_revision??0}">${eventsMarkup(job)}</ol></section>
   <div class="actions section-gap">${terminal(job)?button(t('removeFromList'),'remove-job',{id:job.id},'quiet small','close'):['finalizing','cancel_requested'].includes(job.status)?'':button(t('stopAnalysis'),'cancel-job',{id:job.id},'danger','stop')}${job.run_id?button(t(job.review_after_calling&&job.status==='succeeded'?'callingReady':'openResults'),'open-run',{id:job.run_id,job:job.id},'primary','arrow'):''}
    <button class="button quiet small" data-action="job-log" data-id="${esc(job.id)}" aria-expanded="${!!log}" aria-controls="job-log-${esc(job.id)}">${t('technicalLog')}</button>
   </div><pre id="job-log-${esc(job.id)}" class="job-log" ${log?'':'hidden'}>${log?esc(logText(log)):''}</pre></div></section>`;
}
function renderActivity(){
 const active=state.jobs.filter(job=>!terminal(job)&&jobDisplayStatus(job)!=='queued');
 const waiting=state.jobs.filter(job=>jobDisplayStatus(job)==='queued'),finished=state.jobs.filter(terminal);
 const actions=button(t('reload'),'refresh-jobs',{},'','activity')+button(t('new'),'navigate',{view:'new'},'primary','plus');
 return heading(t('activity'),t('jobHelp'),actions)+(active.length?`<section><h2>${t('activeExperiments')}</h2>${active.map(renderJobCard).join('')}</section>`:'')
  +(waiting.length?`<section class="section-gap"><h2>${t('waitingExperiments')}</h2>${waiting.map(renderJobCard).join('')}</section>`:'')
  +(!active.length&&!waiting.length&&!finished.length?empty(t('noJobs'),'',button(t('archive'),'navigate',{view:'archive'},'','archive')):'')
  +(finished.length?`<section class="section-gap"><h2>${t('finishedJobs')}</h2>${finished.map(renderJobCard).join('')}</section>`:'');
}
let jobListVersion=0;
async function refreshJobs(){
 // Navigation, manual refresh and polling can finish out of order.
 const version=++jobListVersion;
 let jobs;
 try{jobs=await rpc('jobs.list',{include_logs:false})}
 catch(error){if(version===jobListVersion)throw error;return}
 if(version!==jobListVersion)return;
 const busy=analysisBusy();
 state.jobs=jobs.jobs||jobs;
 if(busy!==analysisBusy())refreshUpdatePanel();
 $('job-indicator').textContent=activityIndicator(state.jobs);
 // The initial render already displayed the cached jobs. Keep its controls
 // and animations alive unless the set or structure of the cards changed.
 if(state.view==='activity'&&!$('modal-root').innerHTML&&!updateActivity())render();
}
function updateActivity(){
 // Update the existing cards so DNA and indeterminate animations are not restarted by polling.
 const cards=[...document.querySelectorAll('[data-job-card]')];
 const byId=new Map(state.jobs.map(job=>[job.id,job]));
 if(cards.length!==byId.size||cards.some(card=>{const job=byId.get(card.dataset.jobCard);return !job||card.dataset.jobStatus!==jobDisplayStatus(job)||card.dataset.jobRun!==(job.run_id||'')||Number(card.dataset.dnpDecisions||0)!==(job.dnp_acquisitions?.length||0)}))return false;
 cards.forEach(card=>{
  const job=byId.get(card.dataset.jobCard),p=jobProgress(job),unknown=p===null&&!terminal(job);
  card.querySelector('[data-job-phase]').textContent=phaseTitle(job);
  card.querySelector('[data-job-sample]').textContent=sampleLabel(job);
  const events=card.querySelector('[data-event-revision]');
  if(events.dataset.eventRevision!==String(job.event_revision??0)){
   events.innerHTML=eventsMarkup(job);events.dataset.eventRevision=String(job.event_revision??0);
   card.querySelector('.job-events').hidden=!job.events?.length;
  }
  const label=card.querySelector('[data-job-progress-text]');if(label)label.textContent=progressText(job);
  card.querySelector('[data-job-elapsed]').textContent=elapsedTime(job);
  const track=card.querySelector('.progress-track');
  if(!track)return;
  const bar=track.querySelector('span');
  track.classList.toggle('indeterminate',unknown);track.classList.toggle('paused',!state.motion);
  if(p===null)track.removeAttribute('aria-valuenow');else track.setAttribute('aria-valuenow',String(p));
  if(unknown)bar.style.removeProperty('width');else bar.style.width=(p??(job.status==='succeeded'?100:0))+'%';
  const dna=card.querySelector('.dna-loader');if(dna)dna.classList.toggle('paused',!state.motion);

 });
 return true;
}
function entryLabel(entry){return (entry.label||entry.sample_label||entry.family_id||t('summary'))+(entry.analysis?' · '+choiceLabel(entry.analysis):'')+(entry.cutoff?' · '+entry.cutoff:'')}
function displayMeasurement(n,{scale,unit}){
 const value=n*(scale??1);
 const exponential=value!==0&&(Math.abs(value)<.00001||Math.abs(value)>=1e7);
 const text=exponential?value.toExponential(5).replace('.',L.language==='it'?',':'.'):format(value,6);
 if(unit==='%')return text+' %';
 if(['percentage_points','punti %','percentage points'].includes(unit))return text+' '+t('percentagePoints');
 return text;
}
function metricValue(metric){
 if(metric.available===false||absent(metric.value))return t('notAvailable');
 const n=number(metric.value);
 return n===null?esc(metric.value):displayMeasurement(n,metric);
}
const genotypeLabels={'0/0':'homozygousReference','0/1':'heterozygousCall','1/1':'homozygousAlternate'};
function genotypeCell(value,expanded){
 const label=t(genotypeLabels[value]);
 return `<span class="locus-genotype" title="${esc(label)}">${esc(value)}</span>${expanded?' '+esc(label):''}`;
}
function resultCell(value,column,expanded=false){
 // Identifiers can spell a missing-value token, a boolean or a number.
 if(column.key==='sample')return esc(column.values&&Object.hasOwn(column.values,value)?column.values[value]:value);
 if(value!=null&&value!==''&&/^(Cutoff|Pair|Trio|individuo|id|sample_id|family_id)$/i.test(column.key))return esc(value);
 if(value==='NA'&&column.values?.NA)return esc(column.values.NA);
 if(absent(value))return `<span class="muted">${t('notAvailable')}</span>`;
 const key=column.key;
 if((key==='GT'||key.startsWith('GT_'))&&Object.hasOwn(genotypeLabels,value))return genotypeCell(value,expanded);
 if(/^(chr|chrom|chromosome|pos|pos1|pos2|position|start|end)$/i.test(key))return esc(value);
 // A rounded frequency can hide the entire signed difference from one.
 if(['Frequency_delta','Ref_f.pop','Alt_f.pop'].includes(key))return esc(L.language==='it'?String(value).replace('.',','):String(value).replace(',','.'));
 if(column.values&&Object.hasOwn(column.values,value)&&column.values[value])return esc(column.values[value]);
 if(value==='TRUE'||value==='FALSE')return t(value==='TRUE'?'yes':'no');
 if(key==='Analysis')return esc(choiceLabel(value));
 if(key==='Status'){
  const label='siteStatus.'+value;
  return esc(Object.hasOwn(L.strings,label)?t(label):value);
 }
 const n=number(value);
 if(n===null)return esc(value);
 return `<span title="${esc(t('originalValue')+': '+value)}">${esc(displayMeasurement(n,column))}</span>`;
}
function metrics(entries){return `<div class="metrics">${entries.map(m=>{const v=metricValue(m);return `<div class="metric"><span>${esc(m.label)}</span><strong class="${v.length>18?'long':''}" title="${esc(absent(m.raw_value)?m.value??'':m.raw_value)}">${v}</strong>${m.description?`<small>${esc(m.description)}</small>`:''}</div>`}).join('')}</div>`}
function genotypeBars(entry){const counts=entry.genotype_counts;if(!counts)return '';const max=Math.max(1,...Object.values(counts));return `<section class="section-gap"><h3>${t('genotypeDistribution')}</h3><div class="genotype-bars">${['0/0','0/1','1/1','unassigned'].map(key=>`<div><span>${key==='unassigned'?t('unassigned'):key}</span><div class="bar-track"><span style="width:${(counts[key]||0)/max*100}%"></span></div><b>${format(counts[key]||0,0)}</b></div>`).join('')}</div></section>`}
function resultHelp(){return `<details class="disclosure"><summary>${t('resultHelpTitle')}</summary><div class="details-body"><p>${t('resultHelp')}</p></div></details>`}
const outcomeKeys={genotypes:'assigned',prenatal_cpi:'CPI_medianFF',postnatal_cpi:'CPI',contamination:'mean_contamination',fetal_sex:'Fetal_sex'};
const bandLabels={below:'bandBelow',at_lower:'bandLower',between:'bandBetween',at_upper:'bandUpper',above:'bandAbove'};
function outcomeValue(summary,metric){
 if(!metric?.available||absent(metric.value))return t('notAvailable');
 if(metric.values&&Object.hasOwn(metric.values,metric.value))return esc(metric.values[metric.value]);
 if(summary.kind==='prenatal_cpi'&&metric.key==='CPI_medianFF'||
    summary.kind==='postnatal_cpi'&&['CPI','Log10_CPI'].includes(metric.key)){
  let recorded=String(metric.value);
  if(summary.kind==='prenatal_cpi'&&/^[+-]?\d+(?:\.\d+)?$/.test(recorded)){
   const [integer,fraction='']=recorded.split('.');
   recorded=integer+'.'+fraction.padEnd(3,'0');
  }
  return esc(L.language==='it'?recorded.replace('.',','):recorded);
 }
 return metricValue(metric);
}
function outcomePanel(entry,compact=false){
 const summary=entry.summary;
 if(!summary||!Object.hasOwn(outcomeKeys,summary.kind))return '';
 const values=summary.metrics||[],primaryKey=outcomeKeys[summary.kind];
 const primary=values.find(item=>item.key===primaryKey);
 const metric=primary?.available===false&&summary.kind==='postnatal_cpi'?values.find(item=>item.key==='Log10_CPI'&&item.available)||primary:primary;
 if(!metric)return '';
 const complete=summary.step_status==='succeeded';
 const band=summary.guide_band;
 const bandKey=complete&&band&&Object.hasOwn(bandLabels,band.position)?bandLabels[band.position]:null;
 const total=summary.kind==='genotypes'&&values.find(item=>item.key==='site_count');
 const value=complete?outcomeValue(summary,metric):t('outcomeIncomplete');
 const sites=complete&&metric.available&&total?.available?' / '+metricValue(total):'';
 const label=summary.kind==='genotypes'?t('sitesWithGenotype'):metric.label;
 const verdict=complete&&summary.conclusion;
 const headline=verdict&&summary.kind!=='fetal_sex'?`<strong class="outcome-verdict" data-cpi-verdict>${esc(verdict.title)}</strong>`:'';
 const note=verdict?.explanation||summary.guide_note;
 const verificationNote=note?`<small class="help">${esc(note)}</small>`:'';
 const frequency=complete&&summary.frequency_warning;
 const frequencyNote=frequency?`<div class="notice warning">${esc(frequency.label)} · ${esc(frequency.value)}
  ${button(t('details'),'open-file',{id:entry.dnp_frequency_usage.file_id},'small','file')}</div>`:'';
 const outcome=`${headline}<span class="outcome-label"${metric.description?` title="${esc(metric.description)}"`: ''}>${esc(label)}</span><strong data-outcome-value>${value}${sites}</strong>`;
 if(compact)return `<div class="outcome-preview" data-outcome="${summary.kind}"><b>${esc(entryLabel(entry))}</b>${outcome}${verificationNote}</div>`;
 const interval=bandKey?`${band.exclude_at_lower?'(':'['}${esc(band.lower)}, ${esc(band.upper)}${band.include_at_upper?')':']'}`:'';
 const guideText=bandKey?`<div class="outcome-band" data-band="${esc(band.position)}"><span class="guide-scale" aria-hidden="true"><i></i><i></i><i></i></span><span><b>${t('logReferenceBand')}</b> · ${t(bandKey)} ${interval}</span></div>`:'';
 const secondary=values.filter(item=>item.key!==metric.key&&item.key!=='site_count'&&
     !(summary.kind==='genotypes'&&['hom_ref','heterozygous','hom_alt'].includes(item.key)));
 if(summary.kind==='genotypes'){
  const reads=entry.metrics?.find(item=>item.key==='read_observations');
  if(reads)secondary.push(reads);
 }
 return `<section class="outcome-panel" data-outcome="${summary.kind}" aria-label="${t('resultOverview')}">
  <div class="outcome-main">${outcome}</div>${guideText}${verificationNote}${frequencyNote}
  ${complete&&secondary.length?`<dl class="outcome-support">${secondary.map(item=>`<div><dt>${esc(item.label)}</dt><dd>${outcomeValue(summary,item)}</dd></div>`).join('')}</dl>`:''}
 </section>`;
}
function archiveBlocked(){return state.run?.warnings?.some(item=>item.code==='archive.integrity')}
function reportButton(){return archiveBlocked()?'':button(t('exportReport'),'choose-report',{},'','file')}
function renderResultsSummary(){
 const groups=state.overview?.modules||[];
 const hasCounts=!archiveBlocked()&&groups.some(group=>group.module.endsWith('-call')&&group.entries?.length);
 const pending=!archiveBlocked()&&state.run?.status==='succeeded'&&state.run.recorded_parameters?.calling_review;
 const review=pending?`<div class="review-block"><h3>${t('callingReady')}</h3><p class="help">${t('callingReadyHelp')}</p>${button(t('resumeCalling'),'resume-calling',{},'primary','arrow')}</div>`:'';
 const cards=groups.map(group=>{
  const entries=group.entries||[],warnings=group.warnings||[];
  const available=entries.length||(!warnings.length&&(group.files||[]).some(file=>['table','pdf'].includes(file.kind)));
  const title=moduleName(group.module)+(group.module.endsWith('-call')?'':' · '+group.marker);
  const status=t(group.status||'planned');
  const previews=entries.slice(0,3).map(entry=>outcomePanel(entry,true)).join('');
  const more=previews&&(entries.length>3||group.summary_truncated)?`<small>${t('moreResultsInModule')}</small>`:'';
  const notices=warnings.map(w=>notice(typeof w==='string'?w:w.message,'warning')).join('');
  return `<article class="module-card"><div><h3>${esc(title)}</h3><p>${esc(status)}</p></div><div>${previews?'':`<span class="help">${t(available?'available':'noResults')}</span>`}${button(t(available?'openResults':'details'),'result-module',{module:group.module+'|'+group.marker},'primary small','arrow')}</div>${previews||notices?`<div class="outcome-previews">${notices}${previews}${more}</div>`:''}</article>`;
 }).join('');
 const unverifiedInputs=state.run?.warnings?.some(w=>w.code==='archive.integrity'&&w.source==='inputs');
 const fetal=state.run?.draft?.fetal_sex;
 const recalculateBam=fetal?fetal.source==='bam':Boolean(state.run?.recorded_parameters?.fetal_sex?.bam);
 const missing=Object.keys(state.settings).filter(module=>!unverifiedInputs&&!groups.some(group=>group.module===module)&&
  (!archiveBlocked()||module==='fetal-sex'&&recalculateBam));
 const additional=missing.map(module=>`<div class="section-title"><h3>${esc(moduleName(module))}</h3>${button(t('prepareAnalysis'),'prepare-module',{module},'small','plus')}</div>`).join('');
 return review+bamIndexSummary(state.run?.recorded_parameters?.alignment_indexes,true)+`<div class="section-title"><h2>${t('results')}</h2><div class="actions">${hasCounts?button(t('fromPreviousCalls'),'choose-count-analysis',{},'small','plus'):''}${groups.some(group=>group.entries?.length)?reportButton():''}${button(t('downloadAll'),'export-run',{},'','download')}</div></div>${cards?`<div class="module-grid">${cards}</div>`:empty(t('noResults'))}${additional?`<details class="disclosure"><summary>${t('notRun')}</summary><div class="details-body">${additional}</div></details>`:''}${resultHelp()}`;
}
function shownColumns(table,all=false){if(all||table.file?.is_read_identity||table.columns.some(c=>c.key==='Frequency_delta'))return table.columns;const preferred=['chr','pos','pos1','pos2','REF','ALT','GT','N_REF','N_ALT','N_Other','contamination','Status','Paternity_Index','Mismatch','Child_support','GT_child','Genotype_combination','Paternity_status','CPI','Log10_CPI','log_CPI','Iteration','Min_child_reads','Through_min_child_reads','N_sites','Matching_sites','Mismatching_sites'];const selected=table.columns.filter(c=>preferred.includes(c.key));return selected.length?selected:table.columns.slice(0,8)}
function rowLocus(row){
 const keys=Object.fromEntries(Object.keys(row||{}).map(key=>[key.toLowerCase(),key]));
 const chromosome=row?.[keys.chr||keys.chrom||keys.chromosome],position=row?.[keys.pos||keys.pos1];
 if(chromosome===undefined||position===undefined||!/^[A-Za-z0-9_.-]+$/.test(String(chromosome))||!/^\d+$/.test(String(position)))return null;
 const start=Number(position),last=keys.pos2&&/^\d+$/.test(String(row[keys.pos2]))?Number(row[keys.pos2]):start;
 if(!Number.isSafeInteger(start)||!Number.isSafeInteger(last)||start<1||last<start)return null;
 return String(chromosome)+':'+start+'-'+last;
}
function tablePager(table){
 const pending=table.appliedQuery!==state.tableSearch;
 const first=table.rows.length?table.offset+1:0;
 const last=Math.min(table.offset+table.rows.length,table.matched);
 const pageButton=(key,offset,enabled)=>
  `<button class="button small" data-action="table-page" data-offset="${offset}" ${enabled&&!pending?'':'disabled'}>${t(key)}</button>`;
 const previous=pageButton('previous',Math.max(0,table.offset-table.limit),table.offset>0);
 const next=pageButton('next',table.offset+table.limit,table.has_more);
 return `<div class="pager"><span>${format(first,0)}–${format(last,0)} / ${format(table.matched,0)}</span><div class="actions">${previous}${next}</div></div>`;
}
function tableView(table,{compact=false,all=state.allColumns}={}){
 if(!table)return empty(t('noResults'));
 const columns=shownColumns(table,all);
 const header=columns.map(c=>{
  const unit=c.unit&&!['proportion','log10','%','percentage_points'].includes(c.unit)?`<small> ${esc(c.unit)}</small>`:'';
  return `<th scope="col" title="${esc(c.description||'')}">${esc(c.label)}${unit}</th>`;
 }).join('');
 const rows=table.rows.map((row,i)=>{
  const cells=columns.map(col=>`<td>${resultCell(row[col.key],col)}</td>`).join('');
  const details=button(t('details'),'row-details',{file:table.file.id,row:table.row_numbers?.[i]??table.offset+i},'quiet small','arrow');
  const locus=!table.file.diagnostic&&state.run?.has_igv_inputs&&rowLocus(row);
  const igv=locus?button(t('viewInIgv'),'run-igv',{locus},'quiet small','igv'):'';
  return `<tr>${cells}<td><div class="actions">${details}${igv}</div></td></tr>`;
 }).join('');
 const caption=`${format(table.matched,0)} / ${format(table.total,0)} ${t('rows')}`;
 const message=table.rows.length?'':empty(t(emptyHomTable(table)?'noHomSites':'noRows'));
 return `<div class="table-scroll" tabindex="0" role="region" aria-label="${esc(table.file?.label||t('results'))}"><table class="table result-table">`+
  `<caption>${caption}</caption><thead><tr>${header}<th scope="col">${t('details')}</th></tr></thead><tbody>${rows}</tbody></table>`+
  `${message}</div>${compact?'':tablePager(table)}`;
}
function renderCurve(table){
 return resultCurves.renderCurve(table,state.curveModes,state.curvePages);
}
function renderFiles(files=state.files,includeCopies=false){const shown=files.filter(file=>includeCopies||file.canonical!==false),copies=includeCopies?[]:files.filter(file=>file.canonical===false);return `<div class="file-list">${shown.map(f=>`<article class="file-row"><span class="file-icon">${esc(f.kind==='table'?f.name.split('.').pop().toUpperCase():f.kind.toUpperCase())}</span><div><b>${esc(f.label||f.name)}</b><small>${esc([moduleName(f.module),f.marker,f.sample_label,f.family_label,f.analysis?choiceLabel(f.analysis):''].filter(Boolean).join(' · '))} · ${format(f.size_bytes/1024,1)} KB</small><details class="file-name"><summary>${t('fileName')}</summary>${esc(f.relative_path||f.name)}</details></div><div class="actions">${['table','pdf'].includes(f.kind)?button(t('open'),'open-file',{id:f.id},'small','file'):''}${button(t('download'),'export-file',{id:f.id},'small quiet','download')}</div></article>`).join('')||(copies.length?'':empty(t('noResults')))}</div>${copies.length?`<details class="disclosure"><summary>${t('presentationCopies')} · ${copies.length}</summary><div class="details-body">${renderFiles(copies,true)}</div></details>`:''}`}
function resultRowDetails(row,columns){const groups=[['',columns.filter(c=>!/_mother$|_father$|_child$/.test(c.key))],...[['mother','mother'],['father','father'],['child','child']].map(([key,label])=>[t(key==='child'&&Object.hasOwn(row,'Include_homozygous_child')?'presumedFetus':label),columns.filter(c=>c.key.endsWith('_'+key))])];return groups.filter(([,cols])=>cols.length).map(([name,cols])=>`${name?`<h3 class="section-gap">${name}</h3>`:''}<dl class="detail-values">${cols.map(c=>`<div><dt>${esc(c.label)}</dt><dd>${resultCell(row[c.key],c,true)}${number(row[c.key])!==null?`<small>${t('originalValue')}: ${esc(row[c.key])}</small>`:''}${c.description?`<small>${esc(c.description)}</small>`:''}</dd></div>`).join('')}</dl>`).join('')}
function renderSourceSummary(group,entry){
 if(!entry.row)return '';
 const columns=Object.keys(entry.row).map(key=>group.summary_columns?.[key]||{key,label:resultFieldLabel(key)});
 const assessed=group.module==='fetal-sex'&&entry.summary?.conclusion?.minimum_fraction_percent!=null;
 const note=assessed?`<p class="help">${t('nativeFetalHelp')}</p>`:'';
 return `<details class="disclosure"><summary>${t(assessed?'nativeFetalSummary':'summary')}</summary><div class="details-body">${note}${resultRowDetails(entry.row,columns)}</div></details>`;
}
function isPrenatalHom(file){
 return file?.module==='cpi'&&file.name?.endsWith('_HOM_child_sites.txt');
}
function emptyHomTable(table){
 return table.total===0&&isPrenatalHom(table.file);
}
function prenatalHetHelp(files,hom){
 // The same family and panel can occur in more than one workflow step.
 const matches=files.filter(f=>f.canonical!==false&&f.kind==='table'&&f.name.endsWith('_HET_child_sites.txt')&&
  f.step_id===hom.step_id&&f.family_id===hom.family_id&&f.cutoff===hom.cutoff);
 const open=matches.length===1?button(t('openHetSites'),'open-file',{id:matches[0].id},'small','file'):'';
 return `<div class="actions"><p class="help">${t('hetOriginals').replace('{originals}',t('originals'))}</p>${open}</div>`;
}
function renderSiteDetails(group){
 const table=state.table;
 if(!table)return '';
 const {file}=table,hom=isPrenatalHom(file);
 const title=hom?esc(file.label)+' (HOM)':t('siteDetails');
 const heading=`<div class="section-title"><h3>${title}</h3>${button(t('download'),'export-file',{id:file.id},'small','download')}</div>`;
 const help=hom?prenatalHetHelp(group.files||[],file):'';
 const filters=emptyHomTable(table)?'':`<div class="toolbar"><input id="site-search" class="input stretch" aria-label="${t('search')}" placeholder="${t('siteSearch')}" data-search="table" value="${esc(state.tableSearch)}"><label class="check-row"><input type="checkbox" data-field="allColumns" ${state.allColumns?'checked':''}><span>${t('allColumns')}</span></label></div>`;
 return heading+help+filters+tableView(table);
}
function renderModule(){const group=currentGroup();if(!group)return empty(t('noResults'));const entry=currentEntry();return `<div class="toolbar">${select(t('markers'),'result-marker',(state.overview.modules||[]).filter(g=>g.module===group.module).map(g=>[g.module+'|'+g.marker,g.marker]),state.module,'data-result="module"')}${group.entries.length?select(group.module==='contamination'||group.module==='fetal-sex'||group.module.endsWith('-call')?t('sample'):t('family'),'result-entry',group.entries.map((e,i)=>[String(i),entryLabel(e)]),String(state.entry),'data-result="entry"'):''}${entry?reportButton():''}</div>${group.warnings?.map(w=>notice(typeof w==='string'?w:w.message,'warning')).join('')||''}${entry?`${outcomePanel(entry)||metrics(entry.metrics||[])}${genotypeBars(entry)}${renderSourceSummary(group,entry)}${state.curves.map(renderCurve).join('')}${renderSiteDetails(group)}${group.matrix_file_ids?.length?`<details class="disclosure"><summary>${t('compareGenotypes')}</summary><div class="details-body">${group.matrix_file_ids.map(id=>button([t('open'),group.matrix_labels?.[id]].filter(Boolean).join(' · '),'open-file',{id},'small','file')).join('')}</div></details>`:''}`:empty(t('noResults'))}<details class="disclosure"><summary>${t('originals')}</summary><div class="details-body">${renderFiles(group.files||[])}</div></details>${resultHelp()}`}
function resultFieldLabel(key){
 if(key==='Marker_type')return t('markers');
 if(key==='Analysis')return t('phaseSelection');
 if(key==='individuo')return t('sample');
 if(key==='Min_fetal_reads'||key==='Min_child_reads')return L.field(key.toLowerCase());
 const label='resultField.'+key;
 return Object.hasOwn(L.strings,label)?t(label):L.field(key);
}
function readIdentityNotice(w){
 if(w.code==='output.read_identity'){
  const text=L.language==='it'
   ? 'Marker non valutabili per identità di lettura ambigua · '+w.excluded_markers+' (di cui '+w.missing_names+' con nome mancante). Altri marker con gruppi incompleti esclusi · '+w.partial_markers
   : 'Markers unavailable due to ambiguous read identity · '+w.excluded_markers+' (including '+w.missing_names+' with missing names). Other markers with incomplete groups omitted · '+w.partial_markers;
  const audit=!archiveBlocked()&&state.files.find(f=>f.is_read_identity&&f.recorded_sha256&&f.step_id===(w.step_id||'standalone'));
  const details=audit?button(t('details'),'open-file',{id:audit.id},'small','file'):'';
  return '<div class="notice warning">'+esc(w.marker+' · '+w.sample+' · '+text)+' '+details+'</div>';
 }
 // Preserve the original warning when displaying a historical run.
 const text=L.language==='it'
  ? 'Identificativo di lettura ripetuto nella stessa posizione. Siti vicini nel pannello possono cambiare conteggi e genotipi. Righe del pileup coinvolte'
  : 'A read name occurs more than once at one position. Nearby panel sites may affect counts and genotypes. Affected pileup rows';
 return notice('DNP · '+w.sample+' · '+text+' · '+w.rows,'warning');
}
function renderRun(){const run=state.run,groups=state.overview?.modules||[];let content='';if(state.runTab==='results'){content=`<div class="module-tabs" role="tablist"><button role="tab" aria-selected="${!state.module}" class="${!state.module?'active':''}" data-action="result-module" data-module="">${t('summary')}</button>${[...new Set(groups.map(g=>g.module))].map(module=>`<button role="tab" aria-selected="${currentGroup()?.module===module}" class="${currentGroup()?.module===module?'active':''}" data-action="result-module" data-module="${esc(groups.find(g=>g.module===module).module+'|'+groups.find(g=>g.module===module).marker)}">${module.endsWith('-call')?module.startsWith('dnp')?'DNP':'SNP':moduleName(module)}</button>`).join('')}<button role="tab" aria-selected="${state.module==='files'}" class="${state.module==='files'?'active':''}" data-action="result-module" data-module="files">${t('files')}</button></div><div class="results-body">${state.module==='files'?`<div class="section-title"><h2>${t('files')}</h2>${button(t('downloadAll'),'export-run',{},'','download')}</div>`+renderFiles():state.module?renderModule():renderResultsSummary()}</div>`}else if(state.runTab==='samples'){content=`<div class="table-scroll"><table class="table"><thead><tr><th>${t('sampleName')}</th><th>${t('sampleFile')}</th></tr></thead><tbody>${run.samples.map(s=>`<tr><td>${esc(s.label||s.id)}</td><td>${esc(s.filename)}<details class="file-name"><summary>${t('details')}</summary>${esc(s.path||'')}</details></td></tr>`).join('')}</tbody></table></div>`}else if(state.runTab==='parameters'){content=renderArchivedSettings(run)}else{content=`<div class="panel-body"><dl class="review-list"><dt>${t('status')}</dt><dd>${runBadge(run)}</dd><dt>${t('date')}</dt><dd>${date(run.started_at)} → ${date(run.finished_at)}</dd><dt>${t('applicationVersion')}</dt><dd>${esc(run.version||'—')}</dd></dl>${experimentErrorMarkup(run)}${(run.warnings||[]).filter(w=>w.code!=='archive.integrity'&&!['output.repeated_qname','output.read_identity'].includes(w.code)).map(w=>notice(w.message||w.reason||JSON.stringify(w),'warning')).join('')}<details class="disclosure"><summary>${t('files')}</summary><div class="details-body">${renderFiles(state.files.filter(f=>!f.module))}</div></details></div>`}return heading(run.name||run.id,'',button(t('rerun'),'reuse-run',{},'','play')+button(t('openRunDirectory'),'open-run-directory',{id:run.id},'','archive')+button(t('exportDiagnostics'),'export-diagnostics',{id:run.id},'','download')+(run.has_igv_inputs?button(t('viewInIgv'),'run-igv',{},'','igv'):'')+(run.can_remove===true?button(t('removeFromList'),'remove-run',{id:run.id},'quiet','close'):''),t('archive'))+`<div class="meta-row"><span>${date(run.started_at)}</span><span>${esc(run.markers.join(' / '))}</span><span>${runSampleCount(run)} ${t(runSampleCount(run)===1?'sample':'samples').toLowerCase()}</span>${badge(run.status)}</div>${run.status!=='succeeded'?notice(t('partialResults'),'warning'):''}${run.status_note?notice(run.status_note,'warning'):''}${(run.warnings||[]).filter(w=>w.code==='archive.integrity').map(w=>notice(w.message,w.pending?'info':'error')).join('')}${(run.warnings||[]).filter(w=>['output.repeated_qname','output.read_identity'].includes(w.code)).map(readIdentityNotice).join('')}${dnpAcquisitionMarkup(run.dnp_acquisitions,true,run.dnp_worker_reductions)}<section class="panel section-gap"><div class="tabs" role="tablist">${[['results','results'],['samples','samples'],['parameters','usedSettings'],['provenance','provenance']].map(([value,key])=>`<button class="tab ${state.runTab===value?'active':''}" role="tab" aria-selected="${state.runTab===value}" data-action="run-tab" data-tab="${value}">${t(key)}</button>`).join('')}</div>${content}</section><div class="section-title"><div><h3>${t('newFromSettings')}</h3><p class="help">${t('rerunHelp')}</p></div>${button(t('rerun'),'reuse-run',{},'','play')}</div>`}
function archivedFlagNames(value){
 if(!Number.isSafeInteger(Number(value))||Number(value)<0)return displayValue(value);
 const selected=readFlags.filter(bit=>(Number(value)&bit)!==0).map(flagLabel);
 if(Number(value)>4095)selected.push(t('additionalCategories')+': '+value);
 return selected.join(' · ')||t('emptyValue')
}
function renderArchivedSettings(run){
 const sections=(run.settings||[]).map(snapshot=>{
  const document=snapshot.document||{},step=(run.steps||[]).find(s=>s.id===snapshot.step_id),sample=(run.samples||[]).find(s=>s.id===step?.sample_id);
  const label=[moduleName(snapshot.module),snapshot.marker,sample?.label||sample?.id].filter(Boolean).join(' · ');
  const parameters=Object.entries(document.parameters||{}).filter(([key])=>!['SNP','DNP'].includes(snapshot.marker)||!key.startsWith('err_const_')||key==='err_const_'+snapshot.marker.toLowerCase()).map(([key,value])=>`<div><dt>${esc(L.field(key))}<small>${t(phase(key))}</small></dt><dd>${esc(absent(value)?t('notAvailable'):key==='excluded_flags'?archivedFlagNames(value):typeof value==='string'?choiceLabel(value):displayValue(value))}</dd></div>`).join('');
  const constants=Object.entries(document.constants||{}).map(([key,stored])=>{
   const entry=stored&&typeof stored==='object'&&!Array.isArray(stored)?stored:{value:stored},current=state.settings[snapshot.module]?.constants?.[key];
   const sameModel=current&&JSON.stringify(current.value)===JSON.stringify(entry.value);
   const description=sameModel?constantDescription(key,entry):(typeof entry.description==='object'?entry.description[L.language]||entry.description.it||entry.description.en||'':entry.description||'');
   const value=sameModel?constantValue(snapshot.module,key,entry):`<div class="readonly-value">${esc(displayValue(entry.value))}</div>`;
   return `<section class="parameter-group"><h3>${esc(constantLabel(key,entry))}</h3>${description?`<p class="help">${esc(description)}</p>`:''}${value}</section>`
  }).join('');
  return `<details class="disclosure" open><summary>${esc(label)}</summary><div class="details-body"><dl class="detail-values">${parameters}</dl>${constants?`<details class="disclosure"><summary>${t('constants')} · ${t('readOnly')}</summary><div class="details-body">${constants}</div></details>`:''}</div></details>`
 }).join('');
 const executionLabels={input_hashes:'hashes',cpus:'cpuLimit',memory_mb:'memoryLimit',pids_limit:'processLimit',performance_diagnostics:'diagnostics',execution_mode:'mode',max_workers:'maxWorkers',dnp_block_mib:'blockSize',dnp_block_loci:'blockLoci',dnp_pileup_workers:'dnpPileupWorkers',dnp_r_workers:'dnpRWorkers'};
 const execution=Object.entries(run.execution||{}).filter(([key])=>!key.startsWith('dnp_block_')||(run.modules||[]).includes('dnp-call')).map(([key,value])=>{
  const label=executionLabels[key]?t(executionLabels[key]):L.field(key),rendered=value===null?t('automatic'):value==='auto'?t('automatic'):value==='serial'?t('serial'):key==='input_hashes'&&value==='full'?t('fullHashes'):displayValue(value);
  return `<div><dt>${esc(label)}</dt><dd>${esc(rendered)}</dd></div>`
 }).join('');
 const provenance=t('recordedSettings');
 const reviewTargets=Object.entries(run.locus_reviews||{}).flatMap(([step,reviews])=>Object.keys(reviews).map(sample=>{
  const analysis=run.steps.find(s=>s.id===step),row=run.samples.find(s=>s.id===sample);
  return {step,sample,module:analysis?.module||step,marker:analysis?.marker,biological_id:row?.biological_id||sample,
   name:row?.filename,regions:[],families:(run.families||[]).filter(f=>f.step_id===step).map(f=>f.id)};
 }));
 return reviewSelections(run.locus_reviews,reviewTargets)+`<div class="panel-body"><p class="help">${provenance}</p><div class="actions">${button(t('phaseResources'),'phase-resources',{},'small','info')}</div>${sections}${execution?`<details class="disclosure"><summary>${t('execution')} · ${t('readOnly')}</summary><div class="details-body"><dl class="detail-values">${execution}</dl></div></details>`:''}${!sections&&!execution?empty(t('noResults')):''}</div>`
}
function math(expr,label){return `<div class="formula"><math xmlns="http://www.w3.org/1998/Math/MathML" display="block" aria-label="${esc(label)}"><mrow>${expr}</mrow></math></div>`}
const mn=v=>`<mn>${v}</mn>`,mi=v=>`<mi>${v}</mi>`,mo=v=>`<mo>${esc(v)}</mo>`,sub=(v,s)=>`<msub>${mi(v)}<mtext>${s}</mtext></msub>`,frac=(a,b)=>`<mfrac><mrow>${a}</mrow><mrow>${b}</mrow></mfrac>`,power=(a,b)=>`<msup><mrow>${a}</mrow><mrow>${b}</mrow></msup>`,par=s=>mo('(')+s+mo(')');
function constantLabel(key,entry){
 const label=L.field(key);
 return key==='missing_result'&&entry.value==='NA'?label+' (NA)':label;
}
function constantValue(module,key,entry){const nr=sub('n','REF'),na=sub('n','ALT'),no=sub('n',L.language==='en'?'other':'altre'),sum=nr+mo('+')+na,label=L.field(key);let expr='';
 if(key==='missing_result'&&entry.value==='NA')return ''; // The glossary heading shows the recorded marker.
 if(key==='phred_error_probability')expr=mi('ε')+mo('=')+power(mn(10),mo('−')+frac(mi('Q'),mn(10)));
 else if(key==='count_ratio')expr=mi('r')+mo('=')+frac(nr,sum);
 else if(key==='other_fraction_denominator')expr=nr+mo('+')+na+mo('+')+no;
 else if(key==='site_contamination')expr=sub('c','i')+mo('=')+frac(sub('n',L.language==='en'?'unexpected':'inattese'),sum);
 else if(key==='sample_contamination')expr=mi('c')+mo('=')+frac(mn(1),mi('m'))+`<munderover><mo>∑</mo><mrow><mi>i</mi><mo>=</mo><mn>1</mn></mrow><mi>m</mi></munderover>`+sub('c','i');
 else if(key==='pi_formula')expr=sub('PI','i')+mo('=')+frac(sub('t','i'),sub('p','i'));
 else if(key==='het_het_pi')expr=sub('PI','i')+mo('=')+frac(mn(1),sub('p','REF')+mo('+')+sub('p','ALT'));
 else if(key==='fetal_fraction_formula')expr=mi('F')+mo('=')+`<mi mathvariant="normal">${L.language==='en'?'median':'mediana'}</mi>`+par(frac(mn(2)+mo('·')+sub('n',L.language==='en'?'fetal':'fetali'),sum));
 else if(key==='likelihood_formula'){const g=mi('g'),eps=mi('ε'),p=par(frac(mn(2)+mo('−')+g,mn(2))+mo('·')+par(mn(1)+mo('−')+eps)+mo('+')+frac(g,mn(2))+mo('·')+eps);expr=sub('ℓ','REF')+par(g)+mo('=')+`<mo>∑</mo><mi mathvariant="normal">ln</mi>`+p;return math(expr,label)+`<p class="help">${L.language==='en'?'REF observations; REF/ALT weights are exchanged for ALT. The selected genotype maximizes the combined natural log-likelihood. Other reads do not contribute.':'Osservazioni REF; per ALT i pesi REF/ALT sono scambiati. Il genotipo scelto massimizza la somma delle log-verosimiglianze naturali. Le altre letture non contribuiscono.'}</p>`}
 else if(key==='heterozygous_transmission')expr=mi('P')+mo('=')+frac(mn(1),mn(2));
 else if(key==='homozygous_transmission')expr=mi('P')+mo('=')+mn(1);
 else if(key==='population_frequencies')expr=mn(0)+mo('<')+mi('p')+mo('≤')+mn(1);
 else if(key==='log_cpi_base')expr=`<msub><mi mathvariant="normal">log</mi>${mn(10)}</msub>`+par('<mi mathvariant="normal">CPI</mi>');
 if(expr){
  const legend={pi_formula:'piSymbols',phred_error_probability:'phredSymbols',sample_contamination:'contaminationSymbols',count_ratio:'readCountSymbols',other_fraction_denominator:'readCountSymbols',site_contamination:'readCountSymbols',fetal_fraction_formula:'readCountSymbols'}[key];
  return math(expr,label)+(legend?`<p class="help">${esc(t(legend))}</p>`:'')
 }
 const meanings={one_site_sd:[t('notAvailable'),t('notAvailable')],likelihood_log_base:['Logaritmo naturale (base e)','Natural logarithm (base e)'],indel_policy:['Escludi le osservazioni con inserzioni o delezioni in una posizione della finestra.','Discard observations with an insertion or deletion at any position in the window.'],maternal_selection:['Siti con madre omozigote','Sites with a homozygous mother'],curve_threshold_semantics:['Supporto dell’allele paterno obbligato dopo il filtro iniziale degli alleli del figlio.','Obligatory paternal allele support after the initial child genotype support filter.'],likelihood_quality:module==='dnp-call'?['Media aritmetica delle qualità Phred delle due basi centrali','Arithmetic mean of the two central Phred qualities']:['Qualità Phred della base SNP centrale','Phred quality of the central SNP base']};return `<div class="readonly-value">${esc(meanings[key]?.[L.language==='en'?1:0]??displayValue(entry.value))}</div>`}
function constantDescription(key,entry){
 if(key==='classification_rule'){
  const combinations=state.boot.fetal_classification.combinations.map(({autosomes,x,y})=>[autosomes,x,y].join('/'));
  return t('fetalClassificationRule').replace('{markers}',combinations.join(L.language==='it'?' e ':' and '));
 }
 if(key==='missing_result'&&entry.value==='NA')return t('missingResultHelp');if(key==='population_frequencies')return t('frequencyDomain');if(L.language!=='en')return entry.description||'';return {het_het_pi:'For a heterozygous mother and child, PI equals 1 when the two population frequencies sum to 1.',ploidy:'Diploid model; changing ploidy requires a different scientific model.',allele_alphabet:'Alleles supported by this model.',phred_offset:'Phred+33 quality encoding, not a quality threshold.',phred_error_probability:'Definition of the conversion from Phred quality to error probability.',genotypes:'Diploid states in the biallelic model.',likelihood_log_base:'Likelihoods are sums of natural logarithms, not normalized probabilities.',other_filter_comparison:'Comparison used at the other-read threshold.',indel_policy:'Applies to the complete observation window.',window_bases:'The site plus one flanking base on each side.',count_ratio:'REF fraction among REF and ALT observations only.',likelihood_quality:'Flanking bases determine whether a complete window exists.',likelihood_formula:'The called genotype maximizes the likelihood of REF and ALT observations.',other_fraction_denominator:'All REF, ALT and other observations.',site_contamination:'Unexpected reads divided by REF and ALT reads at each informative site.',sample_contamination:'Arithmetic mean of retained per-site contamination estimates.',one_site_sd:'Sample standard deviation is undefined with a single informative site.',heterozygous_transmission:'Mendelian transmission from a heterozygous father.',homozygous_transmission:'Mendelian transmission from a homozygous father.',log_cpi_base:'Base of the logarithm reported for the Combined Paternity Index.',pi_formula:'Paternal transmission probability, or the mismatch error probability, divided by the population frequency of the obligatory allele.',fetal_fraction_formula:'Median of twice the fetal read fraction at informative sites.',maternal_selection:'The postnatal model selects homozygous maternal sites.',curve_threshold_semantics:'The curve threshold is evaluated after the initial support filter.'}[key]||''}
function renderCatalog(){const modules=Object.keys(state.settings).filter(m=>state.catalogModule==='all'||state.catalogModule===m);return heading(t('catalog'),state.catalogDefaults?t('preferencesHelp'):'',state.catalogDefaults?button(t('savePreferences'),'save-preferences',{},'primary','check'):'')+`<section class="panel"><div class="panel-body"><div class="toolbar"><input id="catalog-search" class="input stretch" placeholder="${t('parameterSearch')}" aria-label="${t('search')}" value="${esc(state.catalogSearch)}" data-search="catalog">${select(t('analysis'),'catalog-module',[['all',t('all')],...Object.keys(state.settings).map(m=>[m,moduleName(m)])],state.catalogModule,'data-field="catalogModule"')}${select(t('catalog'),'catalog-type',[['parameters',t('parameters')],['constants',t('constants')]],state.catalogType,'data-field="catalogType"')}</div>${modules.map(m=>{const content=state.catalogType==='parameters'?parameterRows(m,state.catalogDefaults?'defaults':'draft',!state.catalogDefaults,true):Object.entries(state.settings[m].constants).filter(([key,p])=>[constantLabel(key,p),constantDescription(key,p)].join(' ').toLowerCase().includes(state.catalogSearch.toLowerCase())).map(([key,p])=>`<div class="parameter-row"><div><h3>${esc(constantLabel(key,p))}</h3><p>${esc(constantDescription(key,p))}</p>${constantValue(m,key,p)}</div><div><span class="badge neutral">${t(key==='population_frequencies'?'inputConstraint':'readOnly')}</span></div></div>`).join('');return content?`<section class="parameter-group"><h2>${moduleName(m)}</h2>${content}</section>`:''}).join('')}</div></section>`}
function renderDefaultResourceEditor(showSave=false){
 const save=showSave?button(t('savePreferences'),'save-preferences',{},'primary','check'):'';
 return `<section class="panel section-gap"><div class="panel-header"><h2>${t('execution')}</h2>${save}</div><div class="panel-body">${executionFields(state.preferences.execution,'defaults')}</div></section>`;
}
function renderPreferences(){const p=state.preferences;return heading(t('settings'),t('preferencesHelp'),button(t('savePreferences'),'save-preferences',{},'primary','check'))+`<div class="grid two-columns"><section class="panel"><div class="panel-header"><h2>${t('dataDirectory')}</h2></div><div class="panel-body">${fileField(t('dataDirectory'),'preference.data_dir',p.data_dir||state.boot.layout.data_dir,'directory')}<div class="section-gap">${fileField(t('runsDirectory'),'preference.runs_dir',p.runs_dir||state.boot.layout.runs_dir,'directory')}</div><div class="divider"></div><h3>${t('scientificDefaults')}</h3>${select(t('defaultProfile'),'default-profile',profileOptions(p),p.default_profile||'','data-preference="default_profile"')}<p class="help">${t('profileLocation')}</p><div class="actions section-gap">${button(t('editDefaults'),'edit-defaults',{},'','catalog')}</div></div></section><section class="panel"><div class="panel-header"><h2>${t('updates')}</h2></div><div class="panel-body">${select(t('updateChannel'),'update-channel',[['stable',t('stable')],['testing',t('testing')]],p.update_channel,'data-preference="update_channel"')}<label class="check-row section-gap"><input type="checkbox" data-preference="check_updates_on_startup" ${p.check_updates_on_startup?'checked':''}><span>${t('checkStartup')}</span></label><div class="divider"></div><div class="settings-row"><div><b>${t('motion')}</b><p>${t('motionHelp')}</p></div><input aria-label="${t('motion')}" type="checkbox" data-field="motion" ${state.motion?'checked':''}></div></div></section></div>${renderDefaultResourceEditor()}`}
function renderResources(){
 const s=state.environment||{},runtime=s.runtime||{},virtual=['wsl','lima'].includes(s.backend),italian=L.language==='it';
 const rows=[['Computer',s.host],[italian?'Ambiente · configurazione salvata':'Environment · saved configuration',runtime.configured],
  [italian?'Ambiente · risorse effettive':'Environment · effective resources',runtime.effective]];
 if(virtual&&s.suggested?.cpus>0&&s.suggested?.memory_mib>0)rows.push([italian?'Allocazione suggerita per la VM':'Suggested VM allocation',s.suggested]);
 rows.push([italian?'Profilo automatico delle analisi':'Automatic analysis profile',{cpus:s.automatic_analysis_budget?.cpu_limit,memory_mib:s.automatic_analysis_budget?.memory_capacity_mib}],
  [italian?'Limiti personalizzati delle analisi':'Custom analysis limits',s.container]);
 return `<table class="table"><thead><tr><th>${t('environment')}</th><th>CPU</th><th>RAM · MiB</th></tr></thead><tbody>${rows.map(([label,v])=>`<tr><td>${esc(label)}</td><td>${format(v?.cpus,2)}</td><td>${format(v?.memory_mib,0)}</td></tr>`).join('')}</tbody></table>${(s.warnings||[]).map(w=>notice(w,'warning')).join('')}${virtual?`<details class="disclosure"><summary>${esc(L.language==='it'?'Modifica i limiti dell’ambiente virtuale':'Edit virtual environment limits')}</summary><div class="details-body"><div class="form-row">${input(t('memoryLimit'),'runtime-memory',state.runtimeMemory??runtime.configured?.memory_mib??runtime.effective?.memory_mib??'','type="number" min="128" data-field="runtimeMemory"')}${input(t('cpuLimit'),'runtime-cpus',state.runtimeCpus??runtime.configured?.cpus??runtime.effective?.cpus??'','type="number" min="1" data-field="runtimeCpus"')}</div>${button(t('previewResources'),'preview-resources',{},'','settings')}</div></details>`:''}`}
function renderInstallation(){const s=state.installation;if(!s)return '';const items=[...(s.runtimes||[]),...(s.cache||[])];return `<details class="disclosure"><summary>${L.language==='it'?'Installazione e spazio':'Installation and storage'}</summary><div class="details-body">${items.map(item=>`<div class="settings-row"><div><b>${esc(item.name)}</b><p>${format(item.size_bytes/1024/1024,1)} MiB · ${esc(item.reason||'')}</p><p class="path">${esc(item.path)}</p></div>${item.removable?button(t('remove'),'maintain',{operation:'cleanup',target:item.id},'danger small'):''}</div>`).join('')}${s.recovery?.reason?`<p class="help section-gap">${esc(s.recovery.reason)}</p>`:''}${s.recovery?.recoverable?button(L.language==='it'?'Ripara / riprendi preparazione':'Repair / resume setup','maintain',{operation:'recover',target:s.recovery.id},'','settings'):''}${(s.warnings||[]).map(w=>notice(w,'warning')).join('')}</div></details>`}
function updateMessage(status){
 if(status==='channel_changed')return t('error.update_channel_changed');
 const key='updateStatus.'+status;
 return Object.hasOwn(L.strings,key)?t(key):t('updateStatus.failed');
}
async function expireUpdate(update,error){
 if(state.update!==update)return true;
 const changed=error.code==='update_channel_changed';
 if(!changed&&error.code!=='update_search_again')return false;
 const expired=changed?{status:'channel_changed'}:{status:'failed',message:humanError(error)};
 state.update=expired;
 if(state.view==='environment')render();
 // Keep unrelated unsaved edits. Refresh only a channel the user has not edited.
 if(changed&&state.preferences.update_channel===state.baseline.update_channel){
  const saved=await rpc('preferences.get').catch(()=>null);
  if(saved&&state.update===expired&&state.preferences.update_channel===state.baseline.update_channel){
   state.preferences.update_channel=state.baseline.update_channel=saved.update_channel;
   if(state.view==='settings')render();
  }
 }
 return true;
}
function refreshUpdatePanel(){
 const panel=state.view==='environment'&&$('update-panel');
 if(panel)panel.innerHTML=renderUpdate();
}
function refreshAfterUpdate(){
 if(state.view==='environment'||(state.view==='new'&&state.step===3))render();
}
async function checkUpdates(automatic=false){
 if(updateBusy())return;
 const channel=state.preferences.update_channel;
 const checking={status:'checking'};
 state.update=checking;
 if(state.view==='environment')render();
 let result;
 try{result=await rpc('updates.check',{channel})}
 catch(error){
  if(await expireUpdate(checking,error))return;
  result={status:'failed',message:humanError(error)};
 }
 if(state.update!==checking||channel!==state.preferences.update_channel)return;
 state.update=result;
 if(state.view==='environment')render();
 if(automatic&&result.offer)toast(updateMessage(result.status)+' NewPat '+result.offer.version);
}
async function downloadUpdate(){
 const update=state.update;
 if(!update?.offer_id||updateBusy()||update.downloaded)return;
 if(analysisBusy())return toast(t('error.update_after_run'));
 update.status='downloading';render();
 try{
  const result=await rpc('updates.download',{offer_id:update.offer_id});
  if(state.update!==update)return;
  if(result.status!=='verified')throw new Error(t('updateStatus.download_failed'));
  update.downloaded=result;update.status='verified';
 }catch(error){
  if(await expireUpdate(update,error))return;
  if(['update_after_run','update_runtime_busy'].includes(error.code)){
   update.status='available';toast(humanError(error));
  }else{
   update.status='download_failed';update.message=humanError(error);
  }
 }finally{refreshAfterUpdate()}
}
async function installUpdate(update){
 const offer_id=update.offer_id,attempt_id=crypto.getRandomValues(new Uint32Array(4)).join('-');
 try{return await rpc('updates.install',{offer_id,attempt_id,confirmed:true})}
 catch(error){
  if(error.code&&error.code!=='handoff_pending')throw error;
  // A local timeout can precede the worker's decision. Never resubmit the
  // installation or infer success from a busy response. Poll only its status.
  for(;;){
   const outcome=await rpc('updates.handoff_status',{offer_id,attempt_id}).catch(()=>null);
   if(outcome?.close_required===true||outcome?.status==='manual_install')return outcome;
   if(outcome?.status==='not_started'){
    throw responseError({code:outcome.error_code||'update_not_started'},t('operationError'));
   }
   const status=outcome?.status==='preparing_install'?'preparing_install':'install_unknown';
   if(update.status!==status){
    update.status=status;
    refreshUpdatePanel();
   }
   await new Promise(resolve=>setTimeout(resolve,outcome?500:1500));
  }
 }
}
async function handoffUpdate(reveal,offerId){
 const update=state.update;
 if(activeInstall||!update?.downloaded||update.status!=='verified'||(offerId&&offerId!==update.offer_id))return;
 if(analysisBusy()){
  if(!reveal)closeModal();
  return toast(t('error.update_after_run'));
 }
 if(reveal){
  update.status='revealing';
  refreshUpdatePanel();
 }else{
  // Consent is final. Dismiss both confirmation actions before the first
  // await so neither Escape nor Cancel can suggest a cancelled launch.
  delete update.manualCommand;
  delete update.manualReason;
  update.status='preparing_install';
  activeInstall=update;
  closeModal();
  if(state.view==='environment')render();
 }
 let result;
 try{
  result=reveal?await rpc('updates.reveal',{offer_id:update.offer_id}):
                await installUpdate(update);
 }catch(error){
  if(activeInstall===update)activeInstall=null;
  if(await expireUpdate(update,error)){refreshAfterUpdate();return}
  if(error.code==='update_package'||error.code==='update_download_first'){
   delete update.downloaded;update.status='download_failed';update.message=humanError(error);
  }else update.status='verified';
  refreshAfterUpdate();
  if(reveal&&error.code==='update_finder')throw new Error(t('showInFinderFailed'));
  throw error;
 }
 if(activeInstall===update&&!result.close_required)activeInstall=null;
 if(result.status==='manual_install'&&result.command){
  update.manualCommand=result.command;
  update.manualReason=result.reason;
 }
 update.status=result.close_required?'handoff_started':'verified';
 refreshAfterUpdate();
 if(result.close_required)await rpc('app.close');
}
function renderUpdate(){
 const u=activeInstall||state.update,installing=updateBusy();
 const check=installing?'':button(t('checkUpdates'),'check-updates',{},'','activity');
 let content=u?`<p role="status">${esc(updateMessage(u.status))}</p>`:`<p class="help">${t('updateChannel')}: ${t(state.preferences.update_channel)}</p>`;
 if(!installing&&u?.message&&!['available','up_to_date','no_eligible_release','verified','downloading'].includes(u.status)){
  content+=`<details class="disclosure"><summary>${t('experimentDiagnostic')}</summary><pre>${esc(u.message)}</pre></details>`;
 }
 if(!installing&&u?.offer){
  content+=`<p class="section-gap"><b>NewPat ${esc(u.offer.version)}</b> · ${esc(t(u.offer.channel))}</p>`;
  let action=button(t('downloadAndVerify'),'download-update',{},'primary','download');
  if(analysisBusy())action=notice(t('error.update_after_run'),'warning');
  else if(u.downloaded){
   if(u.manualCommand){
    const reason='installLinuxReason.'+u.manualReason;
    content+=notice([t('installLinuxManualTitle'),Object.hasOwn(L.strings,reason)?t(reason):'',t('installLinuxManualHelp')].join(' '),'warning')+
     `<pre class="path" tabindex="0" data-manual-command>${esc(u.manualCommand)}</pre>`;
   }
   if(u.offer.asset?.platform?.startsWith('darwin-')){
    content+=`<p>${t('installMacUpdateHelp')}</p><p class="path">${esc(u.downloaded.path)}</p>`;
    action=button(t('showInFinder'),'reveal-update',{},'primary','archive');
   }else action=button(t('installAndClose'),'install-update',{},'primary','check');
  }
  content+=`<div class="actions section-gap">${action}</div>`;
 }
 return `<section class="panel section-gap"><div class="panel-header"><h2>${t('updates')}</h2>${check}</div><div class="panel-body">${content}</div></section>`;
}
function demoExpectedResults(){
 return `<details class="disclosure section-gap"><summary>${t('demoExpected')}</summary><div class="details-body"><p>${t('demoLoci')}</p><p>${t('demoCounts')}</p></div></details>`;
}
function renderExamples(){
 return `<section class="panel section-gap"><div class="panel-body"><h2>${t('sampleDataset')}</h2>
  <p class="section-gap">${t('demoHelp')}</p>${button(t('openDemo'),'open-demo',{},'primary','arrow')}
  ${demoExpectedResults()}
  <p class="section-gap">${t('sampleDatasetHelp')}</p>${button(t('saveExampleData'),'save-example-data',{},'','download')}</div></section>`;
}
function renderEnvironmentCheck(){
 const result=state.environmentCheck;
 if(!result||result.status==='checking')return '';
 const failed=result.status!=='passed';
 const key=failed?({runtime_timeout:'environmentTimeout',runtime_unavailable:'environmentUnavailable'}[result.code]||'environmentFailed'):'environmentPassed';
 const logs=result.logs?.length?`<details class="disclosure"><summary>${t('logs')}</summary>
   <div class="details-body"><pre class="job-log">${esc(result.logs.join('\n'))}</pre></div></details>`:'';
 return `<div class="section-gap" data-environment-result>${notice(t(key),failed?'error':'')}${logs}</div>`;
}
let resourceRead=0;
async function reloadResources(){
 const revision=++resourceRead;
 try{
  const snapshot=await rpc('resources.get');
  if(revision===resourceRead)state.environment=snapshot;
 }catch(error){
  if(revision!==resourceRead)return;
  state.environment=null;
  throw error;
 }
}
async function checkEnvironment(){
 if(state.environmentCheck?.status==='checking')return;
 const pending={status:'checking'};
 state.environmentCheck=pending;
 render();
 let result;
 try{
  result=await rpc('environment.check',{check_runtime:true});
  if(result?.status!=='passed'||result.runtime_checked!==true||!Array.isArray(result.logs)){
   result={status:'failed'};
  }
 }catch(error){
  result={status:'failed',code:error.code,logs:[error.message]};
 }
 // Applying a VM change invalidates the result of a check started before it.
 try{
  if(state.environmentCheck===pending&&result.status==='passed'){
   await reloadResources();
  }
 }finally{
  if(state.environmentCheck===pending){
   state.environmentCheck=result;
   if(state.view==='environment')render();
  }
 }
}
function renderEnvironment(){
 const check=state.environmentCheck?.status==='checking'
  ?`<span role="status">${t('environmentChecking')}</span>`
  :button(t('checkEnvironment'),'check-environment',{},'primary','check');
 return heading(t('environment'),t('environmentHelp'),check+button(t('exportDiagnostics'),'export-diagnostics',{},'','download'))+
  `${renderEnvironmentCheck()}<section class="panel section-gap"><div class="panel-header"><h2>${t('resourceSettings')}</h2>
  ${button(t('reload'),'load-resources',{},'small','activity')}</div><div class="panel-body">${state.environment?renderResources():empty(t('loading'))}</div></section>
  ${renderDefaultResourceEditor(true)}<div id="update-panel">${renderUpdate()}</div>${renderInstallation()}${renderExamples()}
  <section class="panel section-gap"><div class="panel-body"><h2>${t('helpTitle')}</h2><p class="section-gap">${t('helpText')}</p></div></section>`;
}
function renderIgvNavigation(){
 const v=state.igv,n=v.navigation||{},disabled=v.loaded?'':'disabled',chromosomes=n.chromosomes||v.chromosomes||[];
 const locus=v.locusDraft?.value??(v.locus||'all');
 return `<div class="igv-navigation-row">${select(t('chromosome'),'igv-chromosome',[['all',t('wholeGenome')],...chromosomes.filter(c=>c.name!=='all').map(c=>[c.name,c.name])],n.chromosome||'all',`data-field="igvChromosome" ${disabled}`)}<div class="field igv-region-field"><label for="igv-locus">${t('region')}</label><div class="file-field"><input id="igv-locus" class="input" value="${esc(locus)}" placeholder="${esc(t('regionExample'))}" data-field="igvLocus" ${disabled}><button class="button" data-action="igv-search" ${disabled}>${icon('arrow')}${t('goRegion')}</button></div></div></div><div id="igv-navigation-tools">${renderIgvTools()}</div>`;
}
function renderIgvTools(){
 const v=state.igv,n=v.navigation||{},disabled=v.loaded?'':'disabled';
 const controls=`<div class="igv-navigation-actions"><div class="actions"><button class="button small" data-action="igv-back" ${v.loaded&&n.canBack?'':'disabled'}>${icon('back')}${t('previousRegion')}</button><button class="button small" data-action="igv-all" ${disabled}>${icon('home')}${t('backToGenome')}</button><button class="button small" data-action="igv-zoom-in" ${v.loaded&&n.canZoom?'':'disabled'} aria-label="${t('zoomIn')}">${icon('plus')}${t('zoomIn')}</button><button class="button small" data-action="igv-zoom-out" ${v.loaded&&n.canZoom?'':'disabled'} aria-label="${t('zoomOut')}">− ${t('zoomOut')}</button></div><button class="button quiet small" data-action="igv-save" ${disabled}>${icon('download')}${t('saveSession')}</button></div>`;
 const wide=n.wholeGenome||Number.isFinite(n.start)&&Number.isFinite(n.end)&&n.end-n.start>=100000;
 const hasAlignment=(v.loadedSources?.tracks||[]).some(track=>/\.(bam|cram)$/i.test(track.path||'')||['bam','cram'].includes(String(track.format||'').toLowerCase()));
 const help=!v.loaded?(!v.reference.fasta?'igvSelectReference':'igvOpenFirst'):!hasAlignment?'igvAddAlignment':wide?'igvZoomHelp':'igvRegionHelp';
 return controls+`<p class="help igv-navigation-help" role="status">${t(help)}</p>`;
}
function resetIgvLocus(){
 state.igv.locusDraft=null;
 const field=$('igv-locus');
 if(field)field.value=state.igv.locus||'all';
}
function syncIgvNavigation(n){
 if(!n)return;
 const v=state.igv;
 v.navigation=n;v.locus=n.locus||'all';
 if(state.view!=='igv'||!v.loaded||!$('igv-navigation'))return;
 // IGV can report the same move again when the tracks finish loading.
 // Keep the search row mounted, including focus, selection and any unsent text.
 $('igv-chromosome').value=n.chromosome||'all';
 const field=$('igv-locus');
 if(!v.locusDraft&&field.value!==v.locus)field.value=v.locus;
 $('igv-navigation-tools').innerHTML=renderIgvTools();
}
let pendingIgvRun=null;
async function openRunIgv(locus){
 const version=resultSession.version;
 const current=()=>version===resultSession.version&&state.view==='archive';
 if(!current()||pendingIgvRun===version)return;
 pendingIgvRun=version;
 let selection;
 try{
  selection=await rpc('run.igv',{...runParams(),...(locus?{locus}:{})});
 }catch(error){
  if(current())throw error;
  return;
 }finally{
  if(pendingIgvRun===version)pendingIgvRun=null;
 }
 if(!current())return;
 rememberPage();closeModal();
 return loadIgvViewer({reference:selection.reference,tracks:selection.tracks,locus:selection.locus||'all',padResultLocus:!!locus});
}
async function loadIgvViewer(selection){
 // Archive and Back must own the source controls before the reference list
 // arrives. A later visit to the same view cannot resume an abandoned load.
 if(selection)state.igv={...selection};
 else if(state.view!=='igv'||state.igv.loading)return;
 const v=state.igv,version=++igvLoadVersion;
 const current=()=>state.view==='igv'&&state.igv===v&&version===igvLoadVersion;
 ++referenceForm('igv').token;
 igvNavigationUnsubscribe?.();igvNavigationUnsubscribe=null;
 window.NewPatIGV?.dispose();
 Object.assign(v,{loaded:false,loading:'preparing',locusDraft:null,navigation:null});
 try{
  if(selection){
   await navigate('igv',{remember:false});
   if(!current())return;
  }else render();
  const request=clone({reference:v.reference,tracks:v.tracks,locus:v.locus||'all'});
  const prepared=await rpc('igv.prepare',request);
  if(!current())return;
  if(v.padResultLocus){
   const match=/^([^:]+):(\d+)-(\d+)$/.exec(prepared.locus||'');
   const chromosome=match&&(prepared.chromosomes||[]).find(c=>c.name===match[1]);
   if(chromosome)prepared.locus=chromosome.name+':'+Math.max(1,Number(match[2])-50)+'-'+Math.min(chromosome.length,Number(match[3])+50);
  }
  v.loading='mounting';
  window.NewPatIGV.setLanguage(L.language);
  await window.NewPatIGV.mount($('igv-container'),prepared);
  if(!current())return;
  v.loading=null;v.loaded=true;v.padResultLocus=false;
  v.loadedSources=clone(prepared.sources||request);
  v.reference=clone(v.loadedSources.reference);v.tracks=clone(v.loadedSources.tracks);
  v.chromosomes=prepared.chromosomes||[];
  v.navigation=window.NewPatIGV.getNavigation?.()||{locus:prepared.locus||'all',chromosome:'all',chromosomes:v.chromosomes,wholeGenome:true};
  v.locus=v.navigation.locus;
  render();igvNavigationUnsubscribe=window.NewPatIGV.onNavigation?.(syncIgvNavigation);
 }catch(error){
  if(!current())return;
  v.loading=null;v.loaded=false;
  render();$('igv-container').innerHTML=notice(humanError(error),'error');
  throw error;
 }
}
function renderIGV(){
 const v=state.igv,loaded=v.loadedSources,dirty=v.loaded&&JSON.stringify({reference:v.reference,tracks:v.tracks})!==JSON.stringify({reference:loaded?.reference,tracks:loaded?.tracks});
 const ready=!v.loading&&v.reference?.fasta&&v.tracks.every(track=>track.path&&(track.index_mode!=='external'||track.index));
 const indexPicker=(track,i)=>{
  if(!/\.bam$/i.test(track.path||''))return /\.cram$/i.test(track.path||'')?'':fileField(t('annotationIndex'),`igv-track.${i}.index`,track.index,'tabix');
  const external=track.index_mode==='external';
  return `<div><label class="check-row"><input type="checkbox" data-igv-bai="${i}" ${external?'checked':''}><span>${t('indexExternal')}</span></label>
   ${external?fileField(t('indexBai')+' · '+basename(track.path),`igv-track.${i}.index`,track.index,'bai'):''}</div>`;
 };
 const openViewer=`<button type="button" class="button primary" data-action="igv-load"${ready?'':' disabled'}>${icon('igv')}${esc(t(v.loaded?'reloadGenome':'loadGenome'))}</button>`;
 const infoLabel=esc(t('igvAbout'));
 const header=`<div class="page-heading"><div><div class="igv-title"><h1>${esc(t('igv'))}</h1><button type="button" class="button igv-info" data-action="igv-about" title="${infoLabel}" aria-label="${infoLabel}">${icon('info')}</button></div><p>${esc(t('igvHelp'))}</p></div></div>`;
 return header+(v.reference?.historical_identity_incomplete?notice(t('historicalReferenceUnverified'),'warning'):'')+`<details class="panel igv-sources" ${v.loaded?'':'open'}><summary>${t('igvFiles')}${v.loaded?` · ${esc(basename(loaded?.reference?.fasta))} · ${loaded?.tracks?.length||0} ${t('tracks').toLowerCase()}`:''}</summary><fieldset class="panel-body" style="border:0;margin:0;min-width:0"${v.loading?' disabled aria-busy="true"':''}><h2>${t('igvReferenceStep')}</h2><p class="help section-gap">${t('igvReferenceHelp')}</p>${renderReferencePicker('igv')}<div class="section-title"><h2>${t('igvTracksStep')}</h2>${button(t('addTrack'),'igv-add-track',{},'small','plus')}</div><p class="help">${t('igvTrackHelp')}</p>${v.tracks.some(track=>/\.bam$/i.test(track.path||''))?`<p class="help">${t('indexRisk')}</p>`:''}${v.tracks.map((track,i)=>`<div class="igv-track">${input(t('name'),'track-name-'+i,track.name,`data-track-name="${i}"`)}${fileField(t('alignment'),`igv-track.${i}.path`,track.path,'alignment')}${indexPicker(track,i)}${button(t('removeTrack'),'igv-remove-track',{index:i},'quiet small','close')}</div>`).join('')}<div class="actions section-gap">${openViewer}<span class="help">${t('igvMissing')}</span></div></fieldset></details>${dirty?notice(t('igvUnapplied'),'warning'):v.loaded&&loaded?.tracks?.some(track=>track.index_mode==='external')?notice(t('indexVerified')):''}<section id="igv-navigation" class="panel igv-navigation section-gap" aria-label="${t('igvNavigation')}">${renderIgvNavigation()}</section><div id="igv-container" class="igv-container section-gap">${empty(t(v.loading?'viewerLoading':'igvNotLoaded'))}</div>`;
}
function renderNavigation(){
 const navigation=$('navigation');
 navigation.setAttribute('aria-label',t('mainNavigation'));
 navigation.innerHTML=nav.map((key,i)=>{
  const current=state.view===key;
  const divider=i===5?'<div class="nav-divider"></div>':'';
  return divider+`<button class="nav-button ${current?'active':''}" data-action="navigate" data-view="${key}" `+
   `${current?'aria-current="page"':''}>${icon(key)}<span>${t(key)}</span></button>`;
 }).join('');
 $('breadcrumb').textContent='NewPat / '+t(state.view);
 $('page-back').hidden=state.view==='home';
 $('version').textContent=state.boot.version;
 $('language-'+L.language).checked=true;
 document.querySelectorAll('[data-text]').forEach(el=>el.textContent=t(el.dataset.text));
 $('job-indicator').textContent=activityIndicator(state.jobs);
}
function render(){
 if(!state.boot)return;
 resultCurves.reset();
 const existingIgv=state.view==='igv'&&(state.igv.loaded||state.igv.loading==='mounting')?$('igv-container'):null;
 renderGeneration++;
 renderNavigation();
 const views={
  home:renderHome,new:renderNew,archive:renderArchive,activity:renderActivity,
  catalog:renderCatalog,settings:renderPreferences,environment:renderEnvironment,igv:renderIGV,
 };
 const html=(views[state.view]||renderHome)();
 if(!keepPreferenceInput(html))$('main').innerHTML=html;
 if(existingIgv){
  $('igv-container').replaceWith(existingIgv);
  window.NewPatIGV?.resize?.();
 }
}
// A language change or resource refresh can finish in the middle of an edit.
// Keep the original text control (including unparsed input and its selection)
// while refreshing translated labels and values merged from other windows.
function keepPreferenceInput(html){
 const active=document.activeElement;
 if(!['settings','environment','catalog'].includes(state.view)||
    active?.tagName!=='INPUT'||active.type!=='text'||active.readOnly)return false;
 const {execution,parameter}=active.dataset;
 if(!(execution||parameter)?.endsWith('|defaults'))return false;
 const template=document.createElement('template');
 template.innerHTML=html;
 const selector=parameter?`[data-parameter="${CSS.escape(parameter)}"]`:'#'+CSS.escape(active.id);
 const next=template.content.querySelector(selector);
 if(!next||next.disabled||next.readOnly)return false;
 for(const key of ['aria-label','placeholder']){
  if(next.hasAttribute(key))active.setAttribute(key,next.getAttribute(key));
 }
 const main=$('main'),old=[...main.childNodes];
 const {selectionStart,selectionEnd,selectionDirection}=active;
 main.append(template.content);
 if(next.parentNode.moveBefore){
  next.parentNode.moveBefore(active,next);
  next.remove();
 }else{
  next.replaceWith(active);
  active.focus({preventScroll:true});
 }
 for(const node of old)node.remove();
 // Some webviews retain focus across moveBefore but lose the text selection.
 active.setSelectionRange(selectionStart,selectionEnd,selectionDirection);
 return true;
}
// A reference check or a language change may finish between keystrokes.
// Rendering removes the focused node, which can fire change before blur.
// An unfinished sample name must not reassign any family or maternal role.
let replacingInput=null;
function refreshWizard(){
 const active=document.activeElement;
 if(state.view!=='new'||active?.tagName!=='INPUT'||active.type!=='text'||
    active.readOnly||!active.closest('#experiment-wizard'))return render();
 const {sample,parameter}=active.dataset;
 const selector=active.id?'#'+CSS.escape(active.id):sample!==undefined?
  `[data-sample="${sample}"]`:parameter?`[data-parameter="${CSS.escape(parameter)}"]`:'';
 if(!selector)return render();
 const {value,selectionStart,selectionEnd,selectionDirection}=active;
 const row=state.draft.samples[sample];
 replacingInput=active;
 try{render()}finally{replacingInput=null}
 const next=$('experiment-wizard')?.querySelector(selector);
 if(!next||next.disabled||next.readOnly)return;
 next.value=value;
 if(row){
  $('draft-samples-summary').textContent=String(draftSampleNames(row,value).length);
  // Programmatic restoration alone does not produce change on the next Tab.
  next.addEventListener('blur',()=>{
   if(row===state.draft.samples[sample])onValue(next);
  },{once:true});
 }
 const section=next.closest('details');
 if(section)section.open=true;
 next.focus({preventScroll:true});
 next.setSelectionRange(selectionStart,selectionEnd,selectionDirection);
}
function refreshPreservingInput(id){const inputElement=$(id),start=inputElement?.selectionStart,value=inputElement?.value;render();const next=$(id);if(next){next.focus();if(typeof start==='number'&&next.setSelectionRange)next.setSelectionRange(start,start)}}
function humanError(error){
 const message=String(error?.message||error||t('operationError'));
 if(error?.localized)return message;
 // Recognize a field or an option only in its own right. Never rewrite a file name or a diagnostic.
 if(Object.hasOwn(L.fields,message))return L.field(message);
 const frequency=message.match(/^(Ref_f\.pop|Alt_f\.pop) deve essere finita tra 0 e 1\.$/);
 if(frequency)return frequency[1]+' '+t('frequencyError');
 const option=message.match(/^--(dnp|snp)-(contamination-panel|cpi-cutoffs|cpin-panel|popfreq|panel)$/);
 if(option){
  const labels={panel:'panel',popfreq:'population','contamination-panel':'contaminationPanel','cpi-cutoffs':'cpiPanels','cpin-panel':'cpinPanel'};
  return t(labels[option[2]])+' '+option[1].toUpperCase();
 }
 return message;
}
function showError(error){
 const message=humanError(error);
 if(state.view==='new'){
  state.errorSource=error?.localized?{code:error.code,filename:error.filename,translations:error.translations}:null;
  state.error=message;refreshWizard();revealWizardTop();
 }else toast(message);
}
let modalRevision=0,reportCaptureController=null;
function modal(title,body,footer='',backAction=''){modalRevision++;if(!$('modal-root').innerHTML)previousFocus=document.activeElement;$('modal-root').innerHTML=`<div class="modal-backdrop" data-action="modal-backdrop"><section class="modal" role="dialog" aria-modal="true" aria-labelledby="dialog-title"><header class="modal-header"><h2 id="dialog-title">${esc(title)}</h2>${backAction?button(t('back'),backAction,{},'small','back'):button(t('close'),'close-modal',{},'small','close')}</header><div class="modal-body">${body}</div>${footer?`<footer class="modal-footer">${footer}</footer>`:''}</section></div>`;$('modal-root').querySelector('button')?.focus()}
function closeModal(){locusEditor=null;modalRevision++;reportCaptureController?.abort();$('modal-root').innerHTML='';state.modalTable=null;previousFocus?.focus?.();previousFocus=null}
function reportSelection(){
 const field=$('report-cases');
 return Array.from(field.querySelectorAll('input[name="report-case"]'));
}
function updateReportCount(){
 const boxes=reportSelection();
 const selected=boxes.filter(box=>box.checked).length;
 $('report-count').textContent=t('reportSelected')+' '+format(selected,0)+' / '+format(boxes.length,0);
 if(selected&&$('report-status').textContent===t('chooseReportResult'))$('report-status').textContent='';
}
function reportResultFields(cases,selected,includeAll){
 const groups=new Map();
 for(const item of cases){
  const key=item.module+'|'+item.marker;
  if(!groups.has(key))groups.set(key,[]);
  groups.get(key).push(item);
 }
 const fields=Array.from(groups.values(),rows=>{
  const first=rows[0],module=moduleName(first.module);
  const title=first.marker&&!module.endsWith(' '+first.marker)?module+' · '+first.marker:module;
  return `<fieldset class="report-group"><legend>${esc(title)}</legend>`+rows.map(item=>
   `<label class="check-row"><input type="checkbox" name="report-case" value="${esc(item.id)}" ${includeAll||item.id===selected?.id?'checked':''}><span>${esc(item.label.startsWith(title+' · ')?item.label.slice(title.length+3):item.label)}</span></label>`).join('')+'</fieldset>';
 }).join('');
 const actions=cases.length>1?button(t('reportSelectAll'),'report-select',{scope:'all'},'quiet small')+button(t('reportSelectNone'),'report-select',{scope:'none'},'quiet small'):'';
 return `<fieldset id="report-cases" class="choice-fieldset"><legend>${t('reportResult')}</legend><div class="actions report-select-actions">${actions}<span id="report-count" class="help" role="status"></span></div><div class="report-case-list">${fields}</div></fieldset>`;
}
async function chooseReport(){
 const runId=state.runId,language=L.language,version=resultSession.version,entry=currentEntry();
 modal(t('exportReport'),`<p role="status">${t('loading')}</p>`);
 const revision=modalRevision;
 const current=()=>revision===modalRevision&&version===resultSession.version&&state.view==='archive'&&state.runId===runId&&L.language===language;
 let result;
 try{result=await rpc('reports.cases',{...runParams(),language})}
 catch(error){if(current()){closeModal();throw error}return}
 if(!current())return;
 let notes=(result.notes||[]).map(message=>notice(message,'warning')).join('');
 if(!result.cases.length){modal(t('exportReport'),`<p>${t('noReportResults')}</p>`+notes);return}
 const selected=entry&&result.cases.find(item=>item.file_id===entry.file_id&&(item.row_number??null)===(entry.row_number??null)
   &&item.family_context?.step_id===entry.family_context?.step_id&&item.family_context?.id===entry.family_context?.id
   &&item.family_context?.role===entry.family_context?.role);
 if(entry&&!selected)notes=notice(t('reportEntryUnavailable'),'warning')+notes;
 const resultField=reportResultFields(result.cases,selected,!entry);
 const formatField=`<fieldset id="report-kind" class="choice-fieldset"><legend>${t('reportFormat')}</legend><div class="form-row">
  <label class="choice"><input id="report-summary" type="radio" name="report-kind" value="summary" checked><span><b>${t('summaryPdf')}</b><small>${t('summaryPdfHelp')}</small></span></label>
  <label class="choice"><input id="report-detailed" type="radio" name="report-kind" value="detailed"><span><b>${t('detailedPdf')}</b><small>${t('detailedPdfHelp')}</small></span></label>
  <label class="choice"><input id="report-combined" type="radio" name="report-kind" value="combined"><span><b>${t('combinedPdf')}</b><small>${t('combinedPdfHelp')}</small></span></label>
 </div></fieldset>`;
 modal(t('exportReport'),notes+resultField+formatField+'<div id="report-error" class="notice error" role="alert"></div>','<span id="report-status" class="help" role="status"></span>'+button(t('cancel'),'close-modal')+
  button(t('savePdf'),'save-report',{run:runId,language,revision:version},'primary','download'));
 updateReportCount();
}
async function storeReportPdf(selection,pdf){
 if(pdf.length<=1200000)return rpc('reports.save',{...selection,data_base64:pdf});
 // Decode independently aligned groups to avoid a second full binary string in memory.
 const parts=[];
 for(let i=0;i<pdf.length;i+=65536){
  const chunk=atob(pdf.slice(i,i+65536)),bytes=new Uint8Array(chunk.length);
  for(let j=0;j<chunk.length;j++)bytes[j]=chunk.charCodeAt(j);
  parts.push(bytes);
 }
 const version=resultSession.version;
 const {case_ids,...metadata}=selection;
 metadata.selection=case_ids.length===1?case_ids[0]:'combined';
 const encoded=new TextEncoder().encode(JSON.stringify(metadata));
 const header=btoa(Array.from(encoded,byte=>String.fromCharCode(byte)).join(''));
 let response,message;
 try{
  response=await fetch('../report-pdf',{method:'POST',credentials:'same-origin',headers:{
   'Content-Type':'application/pdf','X-NewPat-Report':header},body:new Blob(parts,{type:'application/pdf'})});
  message=await response.json();
 }catch{throw new Error(t('connectionError'))}
 if(message.error?.code==='archive_changed')archiveChanged(metadata,version);
 if(!response.ok||message.error)throw responseError(message.error,t('connectionError'));
 return message.result;
}
async function addReportIgv(bundle,selection,current,signal){
 let views={};
 try{
  const response=await rpc('reports.igv',{...runParams(selection.run_id,selection.run_token),language:selection.language,case_ids:selection.case_ids});
  views=response.views;
 }catch{/* Archived results remain reportable when IGV inputs are unavailable. */}
 for(const result of bundle.results){
  if(!current())return;
  const view=views?.[result.case_id];
  const reason=[view?.reason||t('reportIgvUnavailable'),view?.site,view?.selection_note].filter(Boolean).join(' ');
  result.igv={reason,site:view?.site||''};
  if(!view?.available)continue;
  try{
   const capture=await window.NewPatReportIGV.capture(view,{language:selection.language,signal});
   if(capture?.image)result.igv={...capture,site:view.site,build:view.build,
    caption:[capture.caption,view.selection_note].filter(Boolean).join(' ')};
  }catch{/* A viewer failure must not discard selected scientific results. */}
 }
}
async function saveReport(data){
 const revision=modalRevision;
 const current=()=>revision===modalRevision&&state.view==='archive'&&state.runId===data.run&&resultSession.version===Number(data.revision)&&L.language===data.language;
 if(!current())return;
 const field=$('report-cases'),format=$('report-kind'),status=$('report-status');
 if(field.disabled)return;
 const failure=$('report-error');
 failure.textContent='';
 const boxes=reportSelection(),caseIds=boxes.filter(box=>box.checked).map(box=>box.value);
 if(!caseIds.length){status.textContent=t('chooseReportResult');boxes[0]?.focus();return}
 const kind=$('report-combined').checked?'combined':$('report-detailed').checked?'detailed':'summary';
 const selection={...runParams(),language:data.language,case_ids:caseIds,kind};
 const controller=new AbortController();
 reportCaptureController=controller;
 field.disabled=true;
 format.disabled=true;
 status.textContent=t('preparingPdf');
 try{
  const model=await rpc('reports.prepare',selection);
  if(!current())return;
  if(selection.kind!=='summary'){
   await addReportIgv(model,selection,current,controller.signal);
   if(!current())return;
  }
  const pdf=await window.NewPatReports.render(model,selection.kind);
  if(!current())return;
  status.textContent='';
  const result=await storeReportPdf(model.verification?{...selection,verification:model.verification}:selection,pdf);
  if(current()&&!result.cancelled){closeModal();toast(t('reportSaved'))}
 }catch(error){
  if(current()){
   failure.textContent=humanError(error);
   failure.scrollIntoView?.({block:'nearest'});
  }
 }finally{
  if(reportCaptureController===controller)reportCaptureController=null;
  field.disabled=false;format.disabled=false;status.textContent='';
 }
}
function safeLocalUrl(url){const parsed=new URL(url,location.href);if(parsed.origin!==location.origin||!['http:','https:'].includes(parsed.protocol))throw new Error(t('operationError'));return parsed.href}
function tableWarning(table){return table.file?.diagnostic?notice(t('diagnosticTable'),'warning'):''}
function showTableDialog(table){
 state.modalTable=table;
 const pager=`<div class="pager"><span>${format(table.rows.length?table.offset+1:0,0)}–${format(table.offset+table.rows.length,0)} / ${format(table.total,0)} ${t('rows')}</span><div class="actions"><button class="button small" data-action="modal-table-page" data-offset="${Math.max(0,table.offset-100)}" ${!table.offset?'disabled':''}>${t('previous')}</button><button class="button small" data-action="modal-table-page" data-offset="${table.offset+100}" ${table.has_more?'':'disabled'}>${t('next')}</button></div></div>`;
 const region=currentGroup()?.matrix_labels?.[table.file.id];
 modal([table.file.label||table.file.name,region].filter(Boolean).join(' · '),tableWarning(table)+tableView(table,{compact:true,all:true})+pager,button(t('download'),'export-file',{id:table.file.id},'','download'),'close-modal');
}
async function readDialog(method,params){
 const request=++modalRevision,version=resultSession.version,entry=resultSession.entryVersion;
 const run=state.runId,tab=state.runTab;
 const current=()=>request===modalRevision&&version===resultSession.version&&
  entry===resultSession.entryVersion&&run===state.runId&&tab===state.runTab;
 try{
  if(method==='runs.table'&&archiveBlocked()&&(state.module==='files'||state.runTab==='provenance'))params={...params,diagnostic:true};
  const result=await rpc(method,{...runParams(),...params});
  if(current())return result;
 }catch(error){
  if(current())throw error;
 }
}
async function openFile(id,offset=0){
 const file=state.files.find(item=>item.id===id);
 if(file?.kind==='table'){
  const table=await readDialog('runs.table',{file_id:id,offset,limit:100});
  if(table)showTableDialog(table);
 }else if(file?.kind==='pdf'){
  const info=await readDialog('files.url',{file_id:id});
  if(info){
   state.modalTable=null;
   const title=file.label||file.name;
   const frame='<iframe class="pdf-preview" src="'+esc(safeLocalUrl(info.url))+'" title="'+esc(title)+'"></iframe>';
   modal(title,'<p class="help">'+t('pdfFallback')+'</p>'+frame,
    button(t('download'),'export-file',{id},'','download'),'close-modal');
  }
 }
}
async function openRowDetails(file,row){
 const table=await readDialog('runs.table',{file_id:file,offset:Number(row),limit:1});
 if(!table?.rows[0])return;
 const back=state.modalTable?.file.id===file&&$('modal-root').innerHTML;
 modal(t('siteDetails'),tableWarning(table)+resultRowDetails(table.rows[0],table.columns),
  button(t('download'),'export-file',{id:file},'','download'),back?'back-to-table':'close-modal');
}
async function navigate(view,{remember=true,keepRun=false}={}){
 if(!nav.includes(view))return;
 clearTimeout(archiveSearchTimer);
 ++archiveListVersion;
 if(remember&&(view!==state.view||view==='archive'&&state.run&&!keepRun))rememberPage();
 if(view==='home')pageTrail.length=0;
 if(view!=='activity')visibleLogs.clear();
 resultSession.invalidate();
 if(state.view==='igv'&&view!=='igv'){
  ++igvLoadVersion;
  igvNavigationUnsubscribe?.();
  igvNavigationUnsubscribe=null;
  window.NewPatIGV?.dispose();
  state.igv.locusDraft=null;
  state.igv.loading=null;
  state.igv.loaded=false
 }
 state.error='';
 state.view=view;
 if(view==='archive'&&!keepRun){state.run=null;state.archiveListing=null}
 render();
 $('main').focus();
 try{
  if(['home','archive'].includes(view)){await refreshVisibleRuns()}
  else if(view==='activity'){await refreshJobs()}
  else if(['new','settings','igv'].includes(view)){
   // These reads can finish between keystrokes, even after a wizard step change.
   // Replacing the whole form would detach its focused input and drop the next key.
   const reads=[];
   if(view!=='settings')reads.push(refreshReferencePicker(view));
   if(view!=='igv')reads.push(refreshAutomaticLimits(view));
   await Promise.all(reads);
  }else if(view==='environment'){
   const results=await Promise.allSettled([reloadResources(),rpc('installation.get')]);
   if(results[0].status==='rejected'&&state.view===view)showError(results[0].reason);
   if(results[1].status==='fulfilled')state.installation=results[1].value;
   if(state.view===view)render()
  }
 }catch(error){showError(error)}
}
let preferenceWrite=Promise.resolve();
async function savePreferenceValues(preferences,baseline,profileName){
 const originalChannel=baseline.update_channel;
 // Profiles and general preferences share one stored snapshot. Queue the
 // captured payloads so an older reply cannot overwrite a newer baseline.
 const send=()=>rpc('preferences.save',{preferences,baseline,profile_name:profileName});
 preferenceWrite=preferenceWrite.catch(()=>{}).then(send);
 const saved=await preferenceWrite;
 // The service revokes offers on a change from the submitted baseline,
 // even when a second session has already saved our pending channel.
 if(saved.update_channel!==originalChannel)state.update=null;
 if(saved.runs_dir!==baseline.runs_dir||saved.data_dir!==baseline.data_dir){
  invalidate();
  ++archiveListVersion;state.recentRuns=[];state.archiveListing=null;state.archivePage=0;
 }
 return saved;
}
// Preserve edits made during the RPC without losing changes to other fields
// merged by the service from a second session.
function pendingPreferences(sent,current,saved){
 if(JSON.stringify(sent)===JSON.stringify(current))return saved;
 if(!current||typeof current!=='object'||Array.isArray(current))return current;
 const result={...saved};
 for(const key of Object.keys(current)){
  if(JSON.stringify(sent?.[key])!==JSON.stringify(current[key]))
   result[key]=pendingPreferences(sent?.[key],current[key],saved?.[key]);
 }
 return result;
}
async function savePreferences(){
 const sent=clone(state.preferences);
 const saved=await savePreferenceValues(sent,state.baseline);
 if(saved.update_channel!==state.preferences.update_channel)state.update=null;
 const before=state.preferences;
 state.preferences=pendingPreferences(sent,before,saved);
 if(manualResourceEditors.has(before.execution))manualResourceEditors.add(state.preferences.execution);
 state.baseline=clone(saved);
 state.environmentCheck=null;
 // Another window may have changed a different field in this same editor.
 if(state.view==='catalog'&&state.catalogDefaults&&
    JSON.stringify(before.scientific_settings)!==JSON.stringify(state.preferences.scientific_settings)){
  const active=document.activeElement,key=active?.dataset?.parameter;
  render();
  if(key&&active!==document.activeElement){
   $('main').querySelector(`[data-parameter="${CSS.escape(key)}"]`)?.focus({preventScroll:true});
  }
 }
 await saveUi();
 toast(t(JSON.stringify(state.preferences)===JSON.stringify(state.baseline)?'saved':'savedWithPending'));
 if(['settings','environment'].includes(state.view)){
  await reloadResources();
  if(['settings','environment'].includes(state.view))render();
 }
}
function sameProfile(expected,actual){
 if(expected===actual)return true;
 if(!expected||!actual||typeof expected!=='object'||typeof actual!=='object')return false;
 const keys=Object.keys(expected);
 return keys.length===Object.keys(actual).length&&keys.every(key=>Object.hasOwn(actual,key)&&sameProfile(expected[key],actual[key]));
}
async function persistProfile(name,remove=false){
 const baseline=state.baseline,draft=state.draft,dialog=modalRevision;
 const current=()=>dialog===modalRevision&&draft===state.draft;
 let profiles={...baseline.parameter_profiles};
 let defaultProfile=baseline.default_profile||'';
 if(remove){
  delete profiles[name];
  if(defaultProfile===name)defaultProfile='';
 }else{
  // Profiles include every module. Validate all edits instead of silently
  // replacing a disabled module's thresholds with the previous values.
  const snapshot=clone({scientific_settings:state.draft.scientific_settings,execution:state.draft.execution});
  delete snapshot.execution.performance_diagnostics;
  profiles={...profiles,[name]:snapshot};
 }
 const requested={...baseline,parameter_profiles:profiles,default_profile:defaultProfile};
 // Persist the named profile independently from unsaved edits in Settings.
 try{
  $('toast').classList.remove('visible');$('toast').textContent='';
  const saved=await savePreferenceValues(requested,baseline,name);
  const returned=saved.parameter_profiles;
  const matches=returned&&(remove?!Object.hasOwn(returned,name):
   Object.hasOwn(returned,name)&&sameProfile(profiles[name],returned[name]));
  if(!matches)throw responseError({code:'preferences_conflict'});
  const previous=state.baseline,nextBaseline=clone(saved);
  for(const [key,value] of Object.entries(saved)){
   if(key==='parameter_profiles'||JSON.stringify(state.preferences[key])===JSON.stringify(previous[key])){
    if(key==='update_channel'&&state.preferences[key]!==value)state.update=null;
    state.preferences[key]=clone(value);
   }else if(Object.hasOwn(previous,key)){nextBaseline[key]=clone(previous[key]);}
  }
  if(remove&&state.preferences.default_profile===name)state.preferences.default_profile='';
  if(remove&&nextBaseline.default_profile===name)nextBaseline.default_profile='';
  state.baseline=nextBaseline;
  // The write is durable even if the user closed its dialog and resumed
  // typing, opened a different dialog or started another experiment.
  if(current()){
   state.profileChoice=remove?'':name;
   if(state.errorSource?.code==='preferences_conflict'){state.error='';state.errorSource=null}
   closeModal();render();
  }else{
   if(remove&&state.profileChoice===name){
    state.profileChoice='';
    $('main').querySelector('[data-action="remove-profile"]')?.remove();
   }
   const picker=$('parameter-profile');
   if(picker)picker.innerHTML=selectOptions(profileOptions(state.baseline),state.profileChoice);
   if(['settings','environment','catalog'].includes(state.view))render();
  }
  toast(t('saved'));
 }catch(error){
  if(!current())return toast(humanError(error));
  closeModal();throw error;
 }
}
function showConfirmation(title,message,action,data={},items=[]){
 const details=items.length?`<ul>${items.map(item=>`<li class="path">${esc(item)}</li>`).join('')}</ul>`:'';
 modal(title,`<p>${esc(message)}</p>${details}`,button(t('cancel'),'close-modal')+button(title,action,data,'primary'));
}
function safeSampleId(path,kind){let name=basename(path).replace(/\.[^.]+$/,'').replace(/[^A-Za-z0-9_-]/g,'_');if(!/^[A-Za-z]/.test(name))name='S_'+name;name=name.slice(0,42)||'Sample';let candidate=name,n=2;while(state.draft.samples.some(s=>s.id.toLowerCase()===candidate.toLowerCase()&&(s.kind===kind||(!s.kind.endsWith('-table')&&!kind.endsWith('-table')))))candidate=name+'_'+n++;return candidate}
async function openArchiveDraft(operation,{id,module,counts,token}){
 const page=resultSession.version,view=state.view,origin=state.runId,dialog=modalRevision;
 const version=++draftLoadVersion,revision=draftRevision;
 const current=()=>version===draftLoadVersion&&revision===draftRevision&&dialog===modalRevision&&
  page===resultSession.version&&view===state.view&&origin===state.runId;
 const caller=operation==='prepare-module'&&module.endsWith('-call');
 const method=operation==='resume-calling'?'run.review_calling':
  operation==='reuse-run'||caller?'run.reuse':'run.prepare';
 const params=runParams(id||origin,token);
 if(method==='run.prepare'){
  params.module=module;
  if(counts==='true')params.from_calling_tables=true;
 }
 let result;
 try{result=await rpc(method,params)}
 catch(error){
  if(!current())return;
  if($('modal-root').innerHTML)closeModal();
  throw error;
 }
 if(!current())return;
 if($('modal-root').innerHTML)closeModal();
 applyDraft(result);
 if(operation==='resume-calling')state.step=3;
 if(operation==='prepare-module'){
  if(caller){
   delete state.draft.fetal_sex;state.draft.caller=module.startsWith('dnp')?'dnp':'snp';state.source='bam';
   retainSamples(sample=>sample.kind==='bam'||state.draft.caller==='snp'&&sample.kind==='snp-pileup');
   state.draft.branches={DNP:[],SNP:[]};
  }else if(module==='fetal-sex'){
   const fetal=state.draft.fetal_sex;
   if(fetal?.source==='bam'){
    if(maternalBams().length)state.step=1;
   }else{
    const needed=fetal&&Object.hasOwn(fetal,'autosomes')?2:1;
    const ready=maternalTableIds().some(id=>{
     const samples=state.draft.samples.filter(row=>row.id===id);
     return samples.some(row=>row.kind==='snp-table')&&samples.filter(row=>row.kind==='dnp-table').length>=needed;
    });
    if(ready||fetal?.regional&&fetalRoles(fetal).every(([role])=>fetalTableRow(role,fetal[role])))state.step=1;
   }
  }else state.step=1;
 }
 const draft=state.draft;
 await navigate('new');
 if(state.draft!==draft||state.view!=='new')return;
 if(operation==='resume-calling'&&state.step===3)await checkDraftPlan({review:true});
 if(operation==='reuse-run')toast(t('rerunHelp'));
}
async function action(name,data,element){
 if(state.igv.loading&&(data.key?.startsWith('igv-')||data.scope==='igv'&&name.startsWith('reference-')))return;
 if(['reference-register','reference-download','reference-cancel'].includes(name))return referenceAction(name,data);
 if(name==='page-back')return pageBack();
 if(name==='back-to-table'&&state.modalTable)return showTableDialog(state.modalTable);
 if(name==='navigate'){
  if(data.view==='catalog')state.catalogDefaults=false;
  if(data.view==='new'&&editedDraft()){
   showConfirmation(t('new'),t('replaceDraft'),'new-experiment');return;
  }
  return data.view==='new'?newExperiment():navigate(data.view);
 }
 if(name==='new-experiment')return newExperiment();
 if(name==='resume-draft')return navigate('new');
 if(name==='archive-page')return requestArchivePage(Math.max(0,Number(data.page)));
 if(name==='retry-boot')return boot();
 if(name==='close-modal')return closeModal();
 if(name==='modal-backdrop'){closeModal();return}
 if(name==='choose-path'){await choosePath(data.key,data.filter);refreshWizard();return}
 if(name==='review-frequencies')return reviewFrequencies(data);
 if(name==='restore-marker-file'){markerPanels.restore(data.key);invalidate();render();return}
 if(name==='clear-path'){setPath(data.key,null);render();return}
 if(name==='add-samples')return addSamples();
 if(name==='confirm-panel-change'){
  closeModal();
  if(state.view==='new'&&String(draftRevision)===data.revision){
   markerPanels.change(data.key,data.value);invalidate();render();
  }
  return;
 }
 if(name==='confirm-source'){
  closeModal();
  if(state.view==='new'&&String(draftRevision)===data.revision)changeSource(data.source);
  return;
 }
 if(name==='remove-sample'){retainSamples((row,index)=>index!==Number(data.index));invalidate();render();return}
 if(name==='skip-fetal')return skipFetalStep();
 if(name==='step'){
  const next=Number(data.index),d=state.draft;
  if(next>state.step){
   const fetal=d.fetal_sex;
   if(!d.name.trim()||!d.samples.length)return showWizardStep(state.step,'inputRequired');
   if(next>1&&markerPanels.needsConfirmation())return showWizardStep(1,'checkDnpFrequencies');
   if(fetal?.source==='bam'&&next>1){
    if(!fetal.id||!maternalBams().some(sample=>sample.id===fetal.id))return showWizardStep(state.step,'chooseMaternalBam');
    if(!fetal.panels&&(!d.resources.DNP.panel||!d.resources.SNP.panel))return showWizardStep(1,'fetalBamPanels');
   }else if(fetal?.source==='sample-tables'&&next>1){
    if(!fetal.id.trim())return showWizardStep(1,'fetalInputsRequired');
    if(needsDownstreamDnp(fetal)&&!fetal.downstream_dnp)return showWizardStep(state.step,'chooseDownstreamDnp');
   }
   if(fetal&&next>1){
    const missing=missingFetalRoles(fetal);
    if(missing.length)return showWizardStep(1,'fetalRegionalPanels');
   }
  }
  return showWizardStep(next);
 }
 if(name==='add-family'){const rows=state.draft.families[data.module];let n=rows.length+1;while(rows.some(r=>r.id==='Family_'+n))n++;rows.push({id:'Family_'+n,mother:'',father:'',...(data.module==='cpin'?{child:''}:{})});invalidate();render();return}
 if(name==='remove-family'){state.draft.families[data.module].splice(Number(data.index),1);invalidate();render();return}
 if(name==='add-cutoff'){const r=state.draft.resources[data.marker];r.cpi_cutoffs??=[];r.cpi_cutoffs.push({label:'Panel_'+(r.cpi_cutoffs.length+1),path:''});invalidate();render();return}
 if(name==='remove-cutoff'){state.draft.resources[data.marker].cpi_cutoffs.splice(Number(data.index),1);invalidate();render();return}
 if(name==='reset-param'){
  setParameter(data.module,data.key,data.scope,state.settings[data.module].parameters[data.key].default);
  render();return;
 }
 if(name==='choose-count-analysis'){
  modal(t('fromPreviousCalls'),['cpi','cpin','contamination','fetal-sex'].map(module=>
   button(moduleName(module),'prepare-module',{module,counts:'true'})).join(''));return;
 }
 if(name==='confirm-archive-draft'){
  if(Number(data.page)!==resultSession.version||Number(data.revision)!==draftRevision)return closeModal();
  return openArchiveDraft(data.operation,data);
 }
 if(['reuse-run','prepare-module','resume-calling'].includes(name)){
  if(!editedDraft())return openArchiveDraft(name,data);
  const title={'reuse-run':'rerun','prepare-module':'prepareAnalysis','resume-calling':'resumeCalling'}[name];
  showConfirmation(t(title),t('archiveReplace'),'confirm-archive-draft',{
   operation:name,id:data.id||state.runId,token:data.token??state.run?.run_token??'',module:data.module,counts:data.counts,
   page:resultSession.version,revision:draftRevision,
  });
  return;
 }
 if(name==='review-tables')return checkDraftPlan({review:true});
 if(name==='review-table')return editLoci(Number(data.index));
 if(name==='reuse-loci')return reuseLoci(Number(data.index));
 if(name==='review-page'&&locusEditor)return loadLocusPage(locusEditor,Number(data.offset),locusEditor.query);
 if(name==='review-search'&&locusEditor)return loadLocusPage(locusEditor,0,$('locus-query').value);
 if(name==='apply-loci')return applyLoci();
 if(name==='clear-locus-reviews'){delete state.draft.locus_reviews;delete state.draft.locus_review_families;invalidate();render();return}
 if(name==='validate-plan')return checkDraftPlan();
 if(name==='confirm-bai-start'){
  closeModal();
  if(String(draftRevision)!==data.revision||state.preview?.preview_id!==data.preview)return;
  return action('start-analysis',{confirmedPreview:data.preview});
 }
 if(name==='start-analysis'){
  const draft=state.draft,revision=draftRevision;
  if(startingDraft)return;
  if(updateBusy())return toast(t('error.analysis_after_update'));
  ++planCheckVersion;
  startingDraft=draft;state.error='';render();
  const current=()=>draft===state.draft&&revision===draftRevision;
  let review=null;
  try{
   const preview=state.preview||await rpc('plan.preview',{draft:submittedDraft()});
   if(!current())return;
   // Give a newly detected change the same visible review as a preset change.
   if(!state.preview&&markerPanels.assemblyChange(preview)&&!markerPanels.assemblyChange()){
    review=preview;return;
   }
   const external=(preview.alignment_indexes||[]).filter(row=>row.requested==='external');
   if(external.length&&data?.confirmedPreview!==preview.preview_id){
    review=preview;
    showConfirmation(t('indexConfirm'),t('indexRisk'),'confirm-bai-start',
     {revision:draftRevision,preview:preview.preview_id},external.map(row=>row.sample_id+' · '+row.bam+' → '+row.bai));
    return;
   }
   const job=await rpc('analysis.start',{preview_id:preview.preview_id,...(external.length?{confirm_external_bai:true}:{})});
   ++jobListVersion;
   state.jobs=[job,...state.jobs.filter(item=>item.id!==job.id)];
   if(current())cleanDraft=JSON.stringify(draft);
   if(current()&&state.view==='new'){rememberPage();state.view='activity';render();$('main').focus()}
   await refreshVisibleRuns();
  }catch(error){if(current())throw error}
  finally{
   startingDraft=null;
   refreshUpdatePanel();
   if(current())state.preview=review;
   if(state.view==='new'&&state.step===3){render();if(review&&current())revealWizardTop()}
  }
  return;
 }
 if(name==='job-log'){
  const job=state.jobs.find(item=>item.id===data.id);if(!job)return;
  if(visibleLogs.has(job.id))visibleLogs.delete(job.id);
  else visibleLogs.set(job.id,{revision:null,lines:[],busy:false,error:''});
  const toggle=document.querySelectorAll('[data-action="job-log"]');
  const control=[...toggle].find(button=>button.dataset.id===job.id);
  const area=$('job-log-'+job.id),entry=visibleLogs.get(job.id);
  if(control&&area){control.setAttribute('aria-expanded',String(!!entry));area.hidden=!entry;area.textContent=entry?logText(entry):''}
  if(entry)await refreshJobLog(job);
  return;
 }
 if(name==='refresh-jobs')return refreshJobs();
 if(name==='cancel-job'){showConfirmation(t('stopAnalysis'),t('stopConfirm'),'confirm-cancel-job',{id:data.id});return}
 if(name==='remove-job'){const job=state.jobs.find(job=>job.id===data.id);showConfirmation(t('removeFromList'),t(job?.run_id?'removeRunConfirm':'dismissJobConfirm'),'confirm-remove-job',{id:data.id});return}
 if(name==='confirm-remove-job'){
  const job=state.jobs.find(item=>item.id===data.id);
  const removed=await rpc('jobs.remove',{job_id:data.id});
  if(removed.run_id&&job?.results_root)forgetRunPages(removed.run_id,job.results_root);
  if(removed.archive_id)forgetRunPages(removed.archive_id);
  visibleLogs.delete(data.id);closeModal();
  await Promise.all([loadRuns(),refreshJobs()]);
  if(state.view!=='activity')render();
  toast(t('removedFromList'));return;
 }
 if(name==='confirm-cancel-job'){await rpc('jobs.cancel',{job_id:data.id});closeModal();return refreshJobs()}
 if(name==='open-run'){
  if(!data.job)return loadRun(data.id,true,data.token);
  const version=resultSession.invalidate(),result=await rpc('jobs.result_id',{job_id:data.job});
  if(version===resultSession.version)return loadRun(result.run_id,true,result.run_token);
  return;
 }
 if(name==='import-run'){const paths=await choosePath(null,'directory');if(paths.length){const result=await rpc('runs.import',{path:paths[0]});const id=result.imported?.[0];if(id)return loadRun(id,true,result.first_run_token);await navigate('archive')}return}
 if(name==='phase-resources'){
  const run=state.run,rev=modalRevision;
  const data=await rpc('runs.resources',runParams());
  if(state.view==='archive'&&state.run===run&&state.runTab==='parameters'&&rev===modalRevision)
   modal(t('phaseResources'),phaseResourceMarkup(data));
  return;
 }
 if(name==='run-tab'){state.runTab=data.tab;render();return}
 if(name==='result-module'){
  state.module=data.module||null;state.entry=0;
  if(state.module&&state.module!=='files')return loadEntry();
  resultSession.clearEntry();render();return;
 }
 if(name==='table-page')return loadTable(Number(data.offset));
 if(name==='open-file')return openFile(data.id);
 if(name==='export-file'){await rpc('files.export',{...runParams(),file_id:data.id});return}
 if(name==='export-curve'){
  if(currentGroup()?.module!=='cpi'||!state.curves.some(item=>item.file.id===data.id&&!item.error))return;
  const saved=await rpc('curves.export',{...runParams(),file_id:data.id});
  if(!saved.cancelled)toast(t('curveHtmlSaved'));
  return;
 }
 if(name==='choose-report')return chooseReport();
 if(name==='report-select'){
  for(const box of reportSelection())box.checked=data.scope==='all';
  updateReportCount();
  return;
 }
 if(name==='save-report')return saveReport(data);
 if(name==='export-run'){await rpc('runs.export',runParams());return}
 if(name==='open-run-directory'){await rpc('runs.open_directory',runParams(data.id));return}
 if(name==='open-demo'||name==='confirm-open-demo'){
  if(name==='open-demo'&&editedDraft()){
   showConfirmation(t('openDemo'),t('demoReplace'),'confirm-open-demo');return;
  }
  closeModal();
  const version=++draftLoadVersion,revision=draftRevision,page=resultSession.version;
  const current=()=>version===draftLoadVersion&&revision===draftRevision&&page===resultSession.version&&state.view==='environment';
  try{
   const {draft}=await rpc('examples.demo',{language:L.language});
   if(!current())return;
   const preview=await rpc('plan.preview',{draft});
   if(!current())return;
   applyDraft(draft);
   demoRevision=draftRevision;cleanDraft=JSON.stringify(state.draft);state.preview=preview;state.step=3;
   return navigate('new');
  }catch(error){if(current())throw error}
  return;
 }
 if(name==='save-example-data'){
  const result=await rpc('examples.save',{language:L.language});
  if(!result.cancelled&&result.path)modal(t('exampleSaved'),`<p class="path">${esc(result.path)}</p>`);
  return;
 }
 if(name==='export-diagnostics'){const result=await rpc('diagnostics.export',data.id?runParams(data.id):{});if(!result.cancelled&&result.path)toast(t('diagnosticsSaved'));return}
 if(name==='curve-mode'){if(['combined','separate'].includes(data.mode)&&state.curves.some(item=>item.file.id===data.id&&!item.error)){state.curveModes[data.id]=data.mode;render()}return}
 if(name==='curve-page'){const curve=state.curves.find(item=>item.file.id===data.id);if(curve&&!curve.error){state.curvePages[data.id]=Math.max(0,Math.min(Number(data.page)||0,Math.ceil(curve.rows.length/1000)-1));render()}return}
 if(name==='row-details')return openRowDetails(data.file,data.row);
 if(name==='modal-table-page')return openFile(state.modalTable.file.id,Number(data.offset));
 if(name==='remove-run'){showConfirmation(t('removeFromList'),t('removeRunConfirm'),'confirm-remove-run',{id:data.id||state.runId,token:data.token??state.run?.run_token??''});return}
 if(name==='confirm-remove-run'){await rpc('runs.remove',runParams(data.id,data.token));await refreshJobs();closeModal();forgetRunPages(data.id);if(state.runId===data.id){state.run=null;state.runId=null;state.module=null}await loadRuns();render();toast(t('removedFromList'));return}
 if(name==='run-igv')return openRunIgv(data.locus);
 if(name==='edit-defaults'){state.catalogDefaults=true;state.catalogType='parameters';state.catalogSearch='';return navigate('catalog')}
 if(name==='apply-profile'){
  const settings=profileSettings(state.profileChoice);
  settings.execution.performance_diagnostics=state.draft.execution.performance_diagnostics;
  Object.assign(state.draft,settings);
  invalidate();render();toast(t('profileApplied'));return;
 }
 if(name==='new-profile'){
  modal(t('saveAsProfile'),input(t('profileName'),'profile-name',state.profileChoice||'','maxlength="80" required',t('profileScope')),
   button(t('cancel'),'close-modal')+button(t('saveProfile'),'save-profile',{},'primary'));
  $('profile-name').focus();return;
 }
 if(name==='save-profile'){
  const entered=$('profile-name').value.trim(),name=profileNameKey(entered);
  if(!name){$('profile-name').value='';$('profile-name').reportValidity();return;}
  const matches=profileOptions(state.baseline).filter(([stored])=>profileNameKey(stored)===name);
  if(matches.length){
   const match=matches.length===1?matches[0]:matches.find(([stored])=>stored===entered);
   if(!match){closeModal();toast(t('ambiguousProfile'));return;}
   showConfirmation(t('replaceProfile'),t('replaceProfileQuestion')+' '+match[1],'confirm-save-profile',{name:match[0]});return;
  }
  return persistProfile(name);
 }
 if(name==='confirm-save-profile')return persistProfile(data.name);
 if(name==='remove-profile'){
  const label=profileOptions(state.baseline).find(([name])=>name===data.name)?.[1];
  showConfirmation(t('removeProfile'),t('removeProfileQuestion')+' '+(label||data.name),'confirm-remove-profile',{name:data.name});return;
 }
 if(name==='confirm-remove-profile')return persistProfile(data.name,true);
 if(name==='save-preferences')return savePreferences();
 if(name==='load-resources'){try{await reloadResources()}finally{render()}return}
 if(name==='check-environment')return checkEnvironment();
 if(name==='preview-resources'){state.resourcePreview=await rpc('resources.preview',{memory_mib:Number(state.runtimeMemory??state.environment.runtime.configured?.memory_mib??state.environment.runtime.effective?.memory_mib),cpus:Number(state.runtimeCpus??state.environment.runtime.configured?.cpus??state.environment.runtime.effective?.cpus)});const r=state.resourcePreview;modal(t('resourceConfirm'),`<dl class="review-list"><dt>RAM · MiB</dt><dd>${format(r.before?.memory_mib,0)} → ${format(r.after.memory_mib,0)}</dd><dt>CPU</dt><dd>${format(r.before?.cpus,0)} → ${format(r.after.cpus,0)}</dd></dl>${(r.warnings||[]).map(w=>notice(w,'warning')).join('')}${r.affected_running?.length?`${notice(t('resourceRestart'),'warning')}<p class="section-gap">${esc(r.affected_running.join(', '))}</p><label class="check-row"><input type="checkbox" id="confirm-resource-restart"><span>${L.language==='it'?'Confermo il riavvio degli ambienti indicati':'I confirm restarting the listed environments'}</span></label>`:''}`,button(t('cancel'),'close-modal')+button(t('applyResources'),'apply-resources',{},'primary'));return}
 if(name==='apply-resources'){
  const restart=!!$('confirm-resource-restart')?.checked;
  const preview=state.resourcePreview;
  if(!preview)return;
  state.resourcePreview=null;
  state.environmentCheck=null;
  ++resourceRead;
  closeModal();
  render();
  let result;
  try{
   result=await rpc('resources.apply',{preview_id:preview.preview_id,confirmed:true,restart_confirmed:restart});
  }finally{
   // A failed edit can still stop the VM. Never retain a previous green check.
   state.environmentCheck=null;
   delete state.runtimeMemory;delete state.runtimeCpus;
   try{await reloadResources()}catch(error){if(result)showError(error)}
   if(state.view==='environment')render();
  }
  const verification=result.status==='verification-required';
  const message=t(verification?'resourceVerification':result.status==='saved-restart-required'?'resourceRestart':'saved');
  const warnings=result.warnings||[];
  if(verification||warnings.length){
   modal(t('resourceSettings'),notice(message,'warning')+warnings.map(warning=>notice(warning,'warning')).join(''));
  }else toast(message);
  return
 }
 if(name==='check-updates')return checkUpdates();
 if(name==='download-update')return downloadUpdate();
 if(name==='reveal-update')return handoffUpdate(true);
 if(name==='install-update'){
  if(state.update?.status!=='verified')return;
  if(analysisBusy())return toast(t('error.update_after_run'));
  showConfirmation(L.language==='it'?'Installa aggiornamento':'Install update',L.language==='it'?`Installare NewPat ${state.update.offer.version} e chiudere l’app?`:`Install NewPat ${state.update.offer.version} and close the app?`,'confirm-install-update',{offer:state.update.offer_id});return;
 }
 if(name==='confirm-install-update')return handoffUpdate(false,data.offer);
 if(name==='maintain'){const item=[...(state.installation.runtimes||[]),...(state.installation.cache||[])].find(i=>i.id===data.target)||state.installation.recovery;showConfirmation(data.operation==='cleanup'?t('remove'):(L.language==='it'?'Ripara installazione':'Repair installation'),`${item.name||''} ${item.path||''}\n${item.reason||''}\n${L.language==='it'?'NewPat verrà chiuso per questa operazione.':'NewPat will close for this operation.'}`,'confirm-maintain',{operation:data.operation,target:data.target});return}
 if(name==='confirm-maintain'){const r=await rpc('installation.maintain',{operation:data.operation,target:data.target,confirmed:true});closeModal();if(r.close_required)await rpc('app.close');return}
 if(name==='igv-about'){
  const result=await rpc('igv.about');
  if(!result.opened)throw new Error(t('igvAboutFailed'));
  return;
 }
 if(name==='igv-add-track'||name==='igv-remove-track'){
  if(state.igv.loading)return;
  if(name==='igv-add-track')state.igv.tracks.push({name:'',path:'',index:''});
  else state.igv.tracks.splice(Number(data.index),1);
  render();return;
 }
 if(name==='igv-load')return loadIgvViewer();
 if(name==='igv-search'){
  const draft=state.igv.locusDraft;
  await window.NewPatIGV.search(draft?.value??state.igv.locus);
  // A new edit may have begun while this request was queued.
  if(draft&&state.igv.locusDraft===draft)resetIgvLocus();
  return;
 }
 if(name==='igv-all'){resetIgvLocus();await window.NewPatIGV.wholeGenome();return}
 if(name==='igv-back'){resetIgvLocus();await window.NewPatIGV.back();return}
 if(name==='igv-zoom-in'){resetIgvLocus();await window.NewPatIGV.zoomIn();return}
 if(name==='igv-zoom-out'){resetIgvLocus();await window.NewPatIGV.zoomOut();return}
 if(name==='igv-save'){const snapshot=await window.NewPatIGV.exportSession(),sources=state.igv.loadedSources||state.igv;await rpc('igv.session.save',{session:{schema_version:1,reference:sources.reference,tracks:sources.tracks,locus:snapshot.locus||state.igv.locus,view:snapshot}});return}
}
function onValue(target,typing=false){
 if(target===replacingInput)return;
 const value=target.type==='checkbox'?target.checked:target.value;
 if(target.dataset.indexMode!==undefined||target.dataset.indexSave!==undefined){
  const i=Number(target.dataset.indexMode??target.dataset.indexSave),sample=state.draft.samples[i];
  if(value==='external'||value===true)sample.bam_index={mode:value==='external'?'external':'export',path:''};
  else delete sample.bam_index;
  invalidate();render();
  if(target.dataset.indexMode!==undefined)$('bam-mode-'+i)?.focus({preventScroll:true});
  return;
 }
 if(target.dataset.igvBai!==undefined){
  const track=state.igv.tracks[Number(target.dataset.igvBai)];
  if(value)track.index_mode='external';else delete track.index_mode;
  track.index='';++igvLoadVersion;render();return;
 }
 if(target.dataset.panelChoice){
  const key=target.dataset.panelChoice,conflicts=markerPanels.presetConflicts(key,value);
  if(conflicts.length){
   render();
   return showConfirmation(t('changePreset'),t('presetConflict'),'confirm-panel-change',{key,value,revision:draftRevision},conflicts);
  }
  markerPanels.change(key,value);invalidate();render();return;
 }
 if(target.dataset.locusReason!==undefined&&locusEditor?.page){
  const key=locusEditor.page.rows[Number(target.dataset.locusReason)].locus;
  const row=locusEditor.selected.get(JSON.stringify(key));
  if(row){row.reason=value;++locusEditor.sequence}
  return;
 }
 if(target.dataset.locusIndex!==undefined&&locusEditor?.page){
  const index=Number(target.dataset.locusIndex),locus=locusEditor.page.rows[index].locus;
  const reason=$('locus-reason-'+index);
  reason.hidden=!value;
  if(value)locusEditor.selected.set(JSON.stringify(locus),{locus,reason:reason.value});else locusEditor.selected.delete(JSON.stringify(locus));
  ++locusEditor.sequence;
  $('locus-count').textContent=locusEditor.selected.size+' '+t('excludedLoci');return;
 }
 if(target.name==='report-case'){updateReportCount();return}
 if(target.dataset.referenceBuild)return chooseReferenceBuild(target.dataset.referenceBuild,value).catch(showError);
 if(target.dataset.referenceEntry)return selectReferenceEntry(target.dataset.referenceEntry,value).catch(showError);
 if(target.dataset.fetalMarker){
  if(target.dataset.fetalMarker!=='autosomes'||state.draft.caller!=='both'||!['DNP','SNP'].includes(value))return;
  alignFetalPanels(state.draft.fetal_sex.panels,value);
  syncPanelPresets();
  invalidate();render();return;
 }
 if(target.dataset.draft){state.draft[target.dataset.draft]=value;
  if(target.dataset.draft==='name'&&$('draft-name-summary'))$('draft-name-summary').textContent=value||'—';
  if(target.dataset.draft==='caller'&&state.draft.fetal_sex?.panels&&value!=='both'){
   alignFetalPanels(state.draft.fetal_sex.panels,value.toUpperCase());
  }
  if(target.dataset.draft==='caller')syncPanelPresets();
  invalidate();if(target.dataset.draft==='caller')render();return}
 if(target.dataset.fetalOption||target.dataset.fetalSource){
  removeFetalAnalysis();
  if(value){
   if(value==='bam'||target.dataset.fetalOption&&maternalBams().length)useFetalBam();
   else state.draft.fetal_sex=emptyFetalSample();
  }
  invalidate();render();
  $(target.dataset.fetalOption?'fetal-option':'fetal-input-source')?.focus({preventScroll:true});return;
 }
 if(target.dataset.fetalLayout){
  const {id,y}=state.draft.fetal_sex;
  state.draft.fetal_sex={source:'sample-tables',id,y,...(value==='combined'?{dnp:''}:{autosomes:'',x:''}),...(value==='regional'?{regional:true}:{})};
  clearMissingFetalInputs();reserveRegionalTables();invalidate();render();return;
 }
 if(target.dataset.fetalRole){
  const role=target.dataset.fetalRole,fetal=state.draft.fetal_sex,row=fetalTableRow(role,value);
  fetal[role]=row?row.path:'';
  if(fetal.regional&&role==='autosomes'&&!fetalTableRow('x',fetal.x))fetal.x='';
  if(role==='autosomes'||role==='x')delete fetal.downstream_dnp;
  reserveRegionalTables();invalidate();render();return;
 }
 if(target.dataset.fetalDownstream){const fetal=state.draft.fetal_sex;if(value)fetal.downstream_dnp=value;else delete fetal.downstream_dnp;invalidate();return}
 if(target.dataset.shareFetalTable!==undefined){
  const sample=state.draft.samples[Number(target.dataset.shareFetalTable)];
  unassignFamilySamples([sample.id]);
  sample.fetal_only=!value;
  clearMissingFetalInputs();invalidate();render();return;
 }
 if(target.dataset.fetalId){
  const fetal=state.draft.fetal_sex;
  if(fetal.source==='bam')selectMaternalBam(fetal,value);
  else fetal.id=value;
  clearMissingFetalInputs();invalidate();render();return;
 }
 if(target.dataset.sample!==undefined){
  const sample=state.draft.samples[Number(target.dataset.sample)],id=value.trim();
  // A prefix typed into one field can be another sample's complete ID.
  // Refresh the count immediately, but reconcile roles on the committed name.
  if(typing){
   const summary=$('draft-samples-summary');
   if(summary)summary.textContent=String(draftSampleNames(sample,id).length);
   if(sample.id!==id)invalidate();
   return;
  }
  if(sample.id!==id){
   if(!sample.fetal_only)unassignFamilySamples([sample.id,id]);
   sample.id=id;
   clearMissingFetalInputs();
   const summary=$('draft-samples-summary');
   if(summary)summary.textContent=String(draftSampleNames().length);
   invalidate();
  }
  return;
 }
 if(target.dataset.reviewAfterCalling){
  if(value)state.draft.review_after_calling=true;else delete state.draft.review_after_calling;
  invalidate();render();return;
 }
 if(target.dataset.family){const [m,index,key]=target.dataset.family.split('|');state.draft.families[m][Number(index)][key]=value;invalidate();return}
 if(target.dataset.branch){const [marker,module]=target.dataset.branch.split('|'),branch=state.draft.branches[marker];if(value&&!branch.includes(module))branch.push(module);if(!value)state.draft.branches[marker]=branch.filter(m=>m!==module);clearMissingFetalInputs();invalidate();render();return}
 if(target.dataset.cutoff){const [m,index]=target.dataset.cutoff.split('|');state.draft.resources[m].cpi_cutoffs[Number(index)].label=value;invalidate();return}
 if(target.dataset.parameter){const [module,key,scope]=target.dataset.parameter.split('|');
  const def=state.settings[module].parameters[key];
  const v=def.type==='boolean'?!!value:def.type==='string'?value:numericInput(target);
  setParameter(module,key,scope,v);return;
 }
 if(target.dataset.flag){
  const [module,bit,scope]=target.dataset.flag.split('|');
  const dest=scope==='defaults'?(state.preferences.scientific_settings[module]??={}):state.draft.scientific_settings[module];
  const current=Object.hasOwn(dest,'excluded_flags')?dest.excluded_flags:state.settings[module].parameters.excluded_flags.default;
  if(!validFlagMask(module,current))return;
  setParameter(module,'excluded_flags',scope,value?current|Number(bit):current&~Number(bit));
  render();return;
 }
 if(target.dataset.resourceMode){
  const dest=target.dataset.resourceMode==='defaults'?state.preferences.execution:state.draft.execution;
  switchResourceMode(dest,value==='manual');invalidate();redrawResourceEditor(target);return;
 }
 if(target.dataset.execution){
  const [key,scope]=target.dataset.execution.split('|'),dest=scope==='defaults'?state.preferences.execution:state.draft.execution;
  if(['execution_mode','input_hashes'].includes(key))dest[key]=value;
  else if(key==='performance_diagnostics')dest[key]=!!value;
  else dest[key]=numericInput(target,state.boot.execution_defaults?.[key]??null);
  invalidate();if(key==='execution_mode')redrawResourceEditor(target);return;
 }
 if(target.dataset.preference){
  const key=target.dataset.preference;
  if(key==='update_channel'&&state.preferences[key]!==value)state.update=null;
  state.preferences[key]=value;return;
 }
 if(target.dataset.trackName!==undefined){state.igv.tracks[Number(target.dataset.trackName)].name=value;return}
 if(target.dataset.field){const key=target.dataset.field;
  if(key==='source')return requestSource(target);
  if(key==='motion'){state.motion=value;return saveUi().catch(showError)}
  if(key==='igvLocus'){if(typing)state.igv.locusDraft={value};return}
  if(key==='igvChromosome'){resetIgvLocus();window.NewPatIGV.search(value).catch(showError);return}
  if(key==='runtimeMemory'||key==='runtimeCpus'){state[key]=value;state.resourcePreview=null}else{state[key]=value;if(key==='archiveStatus'||key==='archiveMarker')return requestArchivePage(0).catch(showError);render()}return}
 if(target.dataset.result){if(target.dataset.result==='module'){state.module=value;state.entry=0}else state.entry=Number(value);loadEntry().catch(showError);return}
}
let uiWrite=Promise.resolve(),languageWrite;
function saveUi(language){
 // Motion and Settings also store the language. Read the last successful
 // language only when this write reaches the front of the queue.
 const reduce_motion=!state.motion;
 uiWrite=uiWrite.catch(()=>{}).then(()=>rpc('ui.save',{preferences:{language:language??L.language,reduce_motion}}));
 return uiWrite;
}
async function changeLanguage(language){
 // Native radio arrows can change the selection again before the first save finishes.
 const write=saveUi(language);
 languageWrite=write;
 try{await write}catch(error){
  if(write===languageWrite)refreshWizard();
  throw error;
 }
 L.setLanguage(language);
 window.NewPatIGV?.setLanguage(L.language);
 if(write!==languageWrite)return;
 if(state.error&&state.errorSource){
  const source=state.errorSource;
  state.error=typeof source==='string'?wizardMessage(source):responseError(source,state.error).message;
 }
 if(state.view==='archive'&&state.run){
  await refreshOpenedRun({languageChanged:true});
 }else{
  if(state.view==='environment')await reloadResources();
  refreshWizard();
  await refreshVisibleRuns();
 }
}
function bind(){
 resultCurves.bind();
 document.addEventListener('click',async event=>{if(showCurvePoint(event.target,event))event.target.closest('[data-curve-point]').focus();const element=event.target.closest('[data-action]');if(!element||element.disabled)return;if(element.dataset.action==='modal-backdrop'){if(event.target===element)closeModal();return}event.preventDefault();const actionName=element.dataset.action;const longAction=['open-demo','confirm-open-demo','validate-plan','start-analysis','import-run','reuse-run','confirm-archive-draft','run-igv','confirm-remove-run','prepare-module','check-environment','check-updates','download-update','igv-load','export-diagnostics','reference-register','save-report'].includes(actionName);
  const restoreFocus=wizardFocusAfterAction(element);
  try{
   element.disabled=true;
   if(longAction){$('operation-indicator').textContent=t('loading');element.setAttribute?.('aria-busy','true')}
   await action(actionName,element.dataset,element);
  }catch(error){showError(error)}
  finally{
   element.disabled=false;
   if(longAction){$('operation-indicator').textContent='';element.removeAttribute?.('aria-busy')}
   restoreFocus?.();
  }
 });
 document.addEventListener('change',event=>{if(event.target.name==='language'&&event.target.checked){changeLanguage(event.target.value).catch(showError);return}onValue(event.target)});
 document.addEventListener('input',event=>{const el=event.target;if(el.dataset.search){const kind=el.dataset.search;const value=el.value;if(kind==='archive'){state.archiveSearch=value;requestArchivePage(0,true)}else if(kind==='catalog'){state.catalogSearch=value;refreshPreservingInput('catalog-search')}else resultSession.searchTable(value,showError);return}if(el.tagName==='INPUT'&&!['checkbox','radio'].includes(el.type))onValue(el,true)});
 document.addEventListener('keydown',event=>{if(curveKey(event))return;const dialog=$('modal-root').querySelector('[role=dialog]');if(dialog){if(event.key==='Escape'){closeModal();return}if(event.key==='Tab'){const nodes=[...dialog.querySelectorAll('button,input,select,summary,[tabindex="0"]')].filter(n=>!n.disabled);const first=nodes[0],last=nodes[nodes.length-1];if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus()}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus()}}}else if(event.target.id==='igv-locus'){
  if(event.key==='Enter'){event.preventDefault();action('igv-search',{}).catch(showError)}
  if(event.key==='Escape'){event.preventDefault();resetIgvLocus()}
 }});
}
async function poll(){
 try{
  await pollReferenceDownloads().catch(()=>{});
  const archiveKeys=rows=>JSON.stringify(rows.map(job=>[job.id,job.run_id,job.status]));
  const before=archiveKeys(state.jobs);
  await refreshJobs();
  if(state.view==='activity'&&visibleLogs.size){
   await Promise.all(state.jobs.filter(job=>visibleLogs.has(job.id)).map(refreshJobLog));
  }
  if(runListNeedsRefresh(before!==archiveKeys(state.jobs)))await refreshVisibleRuns();
  if(state.view==='archive'&&state.run&&(!terminal(state.run)||state.jobs.some(j=>!terminal(j)&&j.run_id===state.runId)))await refreshOpenedRun();
 }catch{/* A transient poll error must not replace work in progress. */}
 finally{pollTimer=setTimeout(poll,state.jobs.some(j=>!terminal(j))||[...referenceDownloads.values()].some(activeTransfer)?1500:5000)}
}
async function boot(){delete document.documentElement.dataset.newpatReady;try{const data=await rpc('bootstrap');state.view='home';state.boot=data;state.settings=data.settings?.workflows||data.settings||{};state.preferences=clone(data.preferences);state.preferences.scientific_settings??={};state.preferences.execution??={};state.baseline=clone(data.preferences);state.jobs=data.jobs||[];state.motion=!data.ui?.reduce_motion;L.setLanguage(data.ui?.language||'it');resetDraft();await loadRuns();render();document.documentElement.dataset.newpatReady='true';clearTimeout(pollTimer);pollTimer=setTimeout(poll,1500);if(state.preferences.check_updates_on_startup)checkUpdates(true).catch(()=>{})}catch(error){$('main').innerHTML=heading(t('loadingFailed'))+notice(humanError(error),'error')+`<div class="actions section-gap">${button(t('retry'),'retry-boot',{},'primary')}</div>`}}
window.NewPatApp={state,rpc,boot,render,navigate,action,onValue,activeMarkers,selectedModules,blankDraft,normalizeDraft,submittedDraft,loadRuns,parameterVisible,range,choiceLabel,metricValue,resultCell,shownColumns,curveChart,curvePointDetails,curveDefinition,combinedCurveScale,renderCurve,constantValue,genotypeBars,jobProgress,terminal,safeSampleId,missing:absent,number,esc,changeLanguage,loadRun,loadEntry,loadTable,renderRun,renderNew,renderActivity,updateActivity,elapsedTime,rowLocus,renderIGV,renderIgvNavigation,syncIgvNavigation,refreshOpenedRun,poll};
bind();boot();
})();
