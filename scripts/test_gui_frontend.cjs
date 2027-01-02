/* Contract and state tests for the desktop frontend. No browser layout claims. */
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),web=path.join(root,'src/newpat/desktop/web');
const settings=JSON.parse(fs.readFileSync(path.join(root,'src/newpat_scientific/settings_data.json'),'utf8'));
let clockMs=0;
const testClock={now:()=>clockMs};
const events={},elements=new Map(),requests=[],checks=[];let dialogPaths=[],jobs=[],navigationCallback=null;
function element(id){
 if(!elements.has(id))elements.set(id,{
  id,innerHTML:'',textContent:'',value:'',checked:false,style:{},dataset:{},classList:{add(){},remove(){}},
  attributes:{},setAttribute(key,value){this.attributes[key]=value},removeAttribute(key){delete this.attributes[key]},
  focus(){document.activeElement=this},querySelector(){return element('modal-button')},querySelectorAll(){return[]},
  setSelectionRange(){},replaceWith(){},appendChild(){},remove(){},
 });
 return elements.get(id);
}
const document={getElementById:element,documentElement:{lang:'it',dataset:{}},activeElement:null,querySelectorAll(){return[]},addEventListener(type,cb){(events[type]??=[]).push(cb)}};
const files=[{id:'calling',name:'SNPcall_output.txt',kind:'table',label:'Conteggi e genotipi',module:'snp-call',marker:'SNP',sample_id:'A',sample_label:'A',canonical:true,size_bytes:300,relative_path:'output/SNPcall_output.txt'},{id:'cpi-summary',name:'Summary_FetalFraction_CPI.csv',kind:'table',label:'CPI prenatale',module:'cpi',marker:'DNP',canonical:true,size_bytes:200,relative_path:'output/Summary_FetalFraction_CPI.csv'},{id:'curve',name:'curve.tsv',kind:'table',label:'Curva',module:'cpin',marker:'DNP',canonical:true,size_bytes:100,relative_path:'output/curve.tsv'},{id:'sites',name:'sites.tsv',kind:'table',label:'Siti',module:'cpin',marker:'DNP',canonical:true,size_bytes:200,relative_path:'output/sites.tsv'},{id:'plot',name:'plot.pdf',kind:'pdf',label:'Grafico',module:'cpin',marker:'DNP',canonical:true,size_bytes:400,relative_path:'output/plot.pdf'}];
const tables={calling:{columns:[{key:'chr',label:'Cromosoma'},{key:'pos',label:'Posizione'},{key:'GT',label:'Genotipo'},{key:'total_count',label:'Letture'}],rows:[{chr:'chr1',pos:'50',GT:'NA',total_count:'0'},{chr:'chr1',pos:'100',GT:'0/1',total_count:'12'}]},curve:{columns:[{key:'Min_child_reads',label:'Letture minime'},{key:'Through_min_child_reads',label:'Fino a'},{key:'Log10_CPI',label:'log₁₀(CPI)'},{key:'N_sites',label:'Siti'}],rows:[{Min_child_reads:'2',Through_min_child_reads:'5',Log10_CPI:'-3.33278849686833',N_sites:'3'},{Min_child_reads:'6',Through_min_child_reads:'6',Log10_CPI:'-3.42969850987639',N_sites:'2'},{Min_child_reads:'7',Through_min_child_reads:'10',Log10_CPI:'0.221848749616356',N_sites:'1'}]},sites:{columns:[{key:'chr',label:'Cromosoma'},{key:'pos1',label:'Posizione'},{key:'Status',label:'Ammissibilità',values:{eligible:'Ammissibile',father_unassigned:'Genotipo paterno non assegnato'}},{key:'GT_child',label:'Genotipo figlio'},{key:'Paternity_Index',label:'Indice del sito'}],rows:[{chr:'chr1',pos1:'100',Status:'eligible',GT_child:'0/1',Paternity_Index:'1.25'},{chr:'chr1',pos1:'200',Status:'father_unassigned',GT_child:'0/1',Paternity_Index:'NA'}]},'cpi-summary':{columns:[{key:'CPI_medianFF',label:'log₁₀(CPI) alla soglia mediana di letture fetali',unit:'log10'}],rows:[{CPI_medianFF:'0.602'}]}};
const run={id:'run-1',name:'Famiglia α <test>',status:'succeeded',workflow:'analysis',version:'0.8.99',started_at:'2026-11-15T10:00:00Z',finished_at:'2026-11-15T10:01:00Z',can_remove:true,has_igv_inputs:true,samples:[{id:'A',label:'A',filename:'a.bam',path:'C:\\samples\\a.bam'}],modules:['snp-call','cpi','cpin'],markers:['DNP','SNP'],settings:[{module:'snp-call',marker:'SNP',document:{parameters:{max_depth:0}}}],warnings:[]};
const overview={modules:[{module:'snp-call',marker:'SNP',status:'succeeded',files:files.filter(f=>f.module==='snp-call'),entries:[{label:'A',sample_id:'A',file_id:'calling',genotype_counts:{'0/1':1,unassigned:1},metrics:[{key:'assigned',label:'Genotipi assegnati',value:'1',available:true,scale:1}]}]},{module:'cpi',marker:'DNP',status:'succeeded',files:files.filter(f=>f.module==='cpi'),entries:[{family_id:'F',label:'Mother / Father',file_id:'cpi-summary',row_number:0,row:{CPI_medianFF:'0.602'},metrics:[{key:'Median_fetal_fraction_percent',label:'Frazione fetale mediana',value:'6',available:true,scale:1,unit:'%'},{key:'CPI_medianFF',label:'log₁₀(CPI) alla soglia mediana di letture fetali',value:'0.602',available:true,scale:1,unit:'log10'}],curve_file_ids:[]}]},{module:'cpin',marker:'DNP',status:'succeeded',files:files.filter(f=>f.module==='cpin'),entries:[{family_id:'F',label:'Mother / Father / Child',analysis:'all_compatible_sites',file_id:'cpi-summary',site_file_id:'sites',curve_file_ids:['curve'],metrics:[{key:'CPI',label:'CPI',value:'0.00046474155109453',available:true},{key:'N_sites',label:'Siti inclusi',value:'3',available:true}]}]}]};
const boot={version:'0.9.0',settings,execution_maxima:{cpus:92233.720368547,memory_mb:2**43-1,workers:2**31-1},execution_defaults:{cpus:null,memory_mb:null,max_workers:null,pids_limit:null,dnp_block_mib:32,dnp_block_loci:64,dnp_pileup_workers:null,dnp_r_workers:null},preferences:{data_dir:null,runs_dir:null,workflows:{},update_channel:'stable',check_updates_on_startup:false,execution:{},scientific_settings:{}},layout:{data_dir:'/data',runs_dir:'/runs',project_dir:'/project'},ui:{language:'it',reduce_motion:false},jobs:[]};
const handlers={bootstrap:()=>boot,'runs.list':p=>({runs:[run],offset:p.offset,total:1,archive_total:1}),'runs.get':()=>run,'runs.overview':()=>overview,'runs.files':()=>files,'runs.table':p=>{const base=tables[p.file_id];assert(base,'Unknown table fixture');const rows=base.rows.map((row,i)=>({row,i})).filter(x=>!p.query||JSON.stringify(x.row).toLowerCase().includes(p.query.toLowerCase()));const offset=p.offset||0,limit=p.limit||100,chosen=rows.slice(offset,offset+limit);return {file:files.find(f=>f.id===p.file_id),columns:base.columns,rows:chosen.map(x=>x.row),row_numbers:chosen.map(x=>x.i),total:base.rows.length,matched:rows.length,offset,limit,has_more:offset+limit<rows.length}},'dialog.open':()=>({paths:dialogPaths}),'plan.preview':p=>({preview_id:'preview-1',steps:[{id:'snp_0001',workflow:'snp-call'}],samples:p.draft.samples,effective_settings:p.draft.scientific_settings}),'analysis.start':()=>{const job={id:'job-1',name:'Analysis',status:'running',run_id:'run-1',progress:{phase:'pileup',workflow:'snp-call',completed:2,total:4,unit:'sites'},logs:[]};jobs.push(job);return job},'jobs.list':()=>jobs,'jobs.cancel':p=>{jobs[0].status='interrupted';return jobs[0]},'ui.save':p=>p.preferences,'preferences.save':p=>p.preferences,'files.url':()=>({url:'http://127.0.0.1:1234/token/result/plot',mime:'application/pdf'}),'files.export':()=>({saved:true}),'runs.export':()=>({saved:true}),'runs.import':()=>({imported:['run-1'],count:1}),'run.reuse':()=>({name:'Copy',caller:'snp',samples:[{id:'A',path:'/a.bam',kind:'bam'}],branches:{DNP:[],SNP:[]},reference:'/ref.fa',resources:{DNP:{},SNP:{panel:'/panel.tsv'}},families:{cpi:[],cpin:[]},scientific_settings:Object.fromEntries(Object.entries(settings.workflows).map(([m,w])=>[m,Object.fromEntries(Object.entries(w.parameters).map(([k,p])=>[k,p.default]))])),execution:{execution_mode:'auto'}}),'resources.get':()=>({automatic_analysis_budget:{cpu_limit:4,memory_capacity_mib:8192,worker_ceiling:4,reason:'assigned-capacity'},host:{memory_mib:16000,cpus:8},runtime:{configured:{memory_mib:8192,cpus:4},effective:{memory_mib:8192,cpus:4}},container:{},backend:'wsl',warnings:[]}),'resources.preview':p=>({preview_id:'resource-1',before:{memory_mib:8192,cpus:4},after:p,affected_running:[],warnings:[]}),'resources.apply':()=>({status:'saved'}),'installation.get':()=>({runtimes:[],cache:[],backups:[],warnings:[],recovery:{recoverable:false}}),'environment.check':()=>({status:'passed',logs:['ready']}),'updates.check':()=>({status:'available',offer_id:'offer-1',message:'0.9.1 available',offer:{version:'0.9.1',channel:'testing'}}),'updates.download':()=>({status:'verified'}),'updates.install':()=>({close_required:true}),'app.close':()=>({closing:true}),'runs.remove':p=>({removed:true,run_id:p.run_id,outputs_preserved:true}),'run.igv':p=>({reference:{fasta:'/ref.fa',index:''},tracks:[{name:'A',path:'/a.bam'}],locus:p.locus||'all'}),'igv.prepare':p=>({chromosomes:[{name:'chr1',length:1000000},{name:'X',length:100000}],sources:{reference:{...p.reference,index:p.reference.index||p.reference.fasta+'.fai'},tracks:p.tracks.map(track=>({...track,index:/\.bam$/i.test(track.path)?'':track.index}))},reference:{fastaURL:'http://127.0.0.1:1234/token/ref',indexURL:'http://127.0.0.1:1234/token/index'},tracks:[],locus:p.locus}),'igv.session.save':()=>({saved:true})};
boot.execution_minima={memory_mb:128};
boot.fetal_classification={combinations:[{autosomes:'DNP',x:'DNP',y:'SNP'},{autosomes:'SNP',x:'SNP',y:'SNP'}],
 thresholds:['a_threshold','b_female_max','b_male_min','c_female_max','c_male_min']};
let referenceTestEntries=[],transferTestState={status:'idle'};
handlers['references.list']=()=>({entries:referenceTestEntries});
handlers['references.download_status']=()=>transferTestState;
handlers['references.resolve']=({id})=>({entry:referenceTestEntries.find(e=>e.id===id)});
handlers['runs.open']=async p=>({
  run:await handlers['runs.get'](p), overview:await handlers['runs.overview'](p), files:await handlers['runs.files'](p),
});
handlers['runs.curve']=p=>handlers['runs.table']({...p,offset:0,limit:20000});
const env={console,document,performance:testClock,Intl,URL,AbortController,location:{href:'http://127.0.0.1:1234/token/web/index.html',origin:'http://127.0.0.1:1234'},setTimeout:()=>1,clearTimeout(){},fetch:async(url,options)=>{assert.equal(url,'../api');const body=JSON.parse(options.body);requests.push(body);const fn=handlers[body.method];assert(fn,'Unexpected RPC '+body.method);return{ok:true,json:async()=>({id:body.id,result:fn(body.params)})}},NewPatIGV:{dispose(){navigationCallback=null},getNavigation(){return {locus:env.locus||'all',chromosome:env.locus&&env.locus!=='all'?env.locus.split(':')[0]:'all',chromosomes:[{name:'chr1',length:1000000},{name:'X',length:100000}],canBack:!!env.locus,canZoom:!!env.locus&&env.locus!=='all',wholeGenome:!env.locus||env.locus==='all'}},onNavigation(callback){navigationCallback=callback;callback(this.getNavigation());return()=>{navigationCallback=null}},async wholeGenome(){await this.search('all')},async back(){await this.search('chr1:100-200')},async zoomIn(){await this.search('chr1:125-175')},async zoomOut(){await this.search('chr1:50-250')},setLanguage(){},resize(){},async mount(node,config){env.viewer={node,config}},async search(locus){env.locus=locus;navigationCallback?.(this.getNavigation())},async exportSession(){return {locus:'chr1:100-200',tracks:[]}}}};env.window=env;
env.crypto = require('node:crypto').webcrypto;
vm.createContext(env);
const htmlSource = fs.readFileSync(path.join(web,'index.html'),'utf8');
const localScripts = [...htmlSource.matchAll(/<script src="([^"]+)"/g)]
  .map(match => match[1]).filter(file => !file.startsWith('vendor/'));
const mockedScripts = ['igv-view.js','report-igv.js','reports.js'];
for (const file of localScripts) {
  assert.match(file, /^[a-z0-9-]+\.js$/);
  if (mockedScripts.includes(file)) continue;
  vm.runInContext(fs.readFileSync(path.join(web, file), 'utf8'), env, {filename: file});
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));const check=(condition,label)=>{assert(condition,label);checks.push(label)};
async function startFresh(app){
 await app.action('navigate',{view:'new'});
 if(element('modal-root').innerHTML.includes('data-action="new-experiment"'))await app.action('new-experiment',{});
}
// Follow the same confirmation as the browser, including the selected run and module.
function confirmationData(action){
 const button=element('modal-root').innerHTML.match(new RegExp('<button[^>]*data-action="'+action+'"[^>]*>'));
 return button&&Object.fromEntries([...button[0].matchAll(/data-(\w+)="([^"]*)"/g)].map(([,k,v])=>[k,v]));
}
function archiveConfirmation(){return confirmationData('confirm-archive-draft')}
async function selectSource(app,value){
 app.onValue({dataset:{field:'source'},type:'select-one',value});
 const confirm=confirmationData('confirm-source');
 if(confirm)await app.action(confirm.action,confirm);
}
async function checkBamIndexes(app){
 await app.action('new-experiment',{});
 const draft=app.state.draft;
 draft.samples=[{id:'Chosen',kind:'bam',path:'/A.bam'},{id:'Other',kind:'bam',path:'/B.bam'},{id:'C',kind:'bam',path:'/C.cram'}];
 app.render();
 const markup=()=>element('main').innerHTML;
 check(markup().includes('data-index-mode="0"')&&!markup().includes('data-index-mode="2"')&&!markup().includes('data-key="bam-index.0"'),'Only BAM offers opt-in options, with no BAI required');
 app.onValue({dataset:{indexSave:'1'},type:'checkbox',checked:true});
 dialogPaths=['/exports'];
 await app.action('choose-path',{key:'bam-index.1',filter:'directory'});
 check(requests.at(-1).params.directory&&draft.samples[1].bam_index.path==='/exports','A generated index can be saved to a directory');
 app.onValue({dataset:{indexMode:'0'},value:'external'});
 dialogPaths=['/selected.bai'];
 await app.action('choose-path',{key:'bam-index.0',filter:'bai'});
 check(requests.at(-1).params.filters[0].extensions.join(',')==='bai'&&!markup().includes('data-index-save="0"'),'No export or CSI option on an external BAI');
 const rows=app.submittedDraft().samples;
 check(rows[0].bam_index.path==='/selected.bai'&&rows[1].bam_index.mode==='export'&&!rows[2].bam_index,'Index choices follow individual samples');
 const preview=handlers['plan.preview'],start=handlers['analysis.start'];
 let launched=null;
 handlers['plan.preview']=p=>({...preview(p),alignment_indexes:[{sample_id:'Chosen',requested:'external',bam:'/A.bam',bai:'/selected.bai'}]});
 handlers['analysis.start']=p=>{launched=p;throw new Error('test launch stopped')};
 try{
  app.state.step=3;
  await app.action('start-analysis',{});
  const first=confirmationData('confirm-bai-start');
  check(first&&!launched&&element('modal-root').innerHTML.includes('/selected.bai'),'Review the association and confirm before launching');
  app.onValue({dataset:{indexSave:'1'},type:'checkbox',checked:false});
  await app.action('confirm-bai-start',first);
  check(!launched,'Editing invalidates an earlier BAI confirmation');
  await app.action('start-analysis',{});
  await assert.rejects(app.action('confirm-bai-start',confirmationData('confirm-bai-start')));
  check(launched?.confirm_external_bai===true,'Only an explicit confirmation reaches the job service');
 }finally{
  handlers['plan.preview']=preview;handlers['analysis.start']=start;
  dialogPaths=[];app.state.step=0;
 }
}
async function checkInputTransitions(app){
 await app.action('new-experiment',{});
 const draft=app.state.draft;
 draft.caller='dnp';
 draft.samples=[{id:'Chosen',kind:'bam',path:'/a.bam'}];
 draft.reference='/reference.fasta';
 draft.branches.DNP=['cpi'];
 draft.families.cpi=[{id:'p',mother:'Chosen',father:''}];
 const preview=app.state.preview={preview_id:'keep'};
 const initial=JSON.stringify(draft);
 const kind=value=>app.onValue({dataset:{field:'sampleKind'},type:'select-one',value});
 kind('snp-pileup');
 for(const paths of [[],['/a.bam']]){
  dialogPaths=paths;
  await app.action('add-samples',{});
  check(JSON.stringify(draft)===initial&&app.state.preview===preview,'No new pileup leaves the verified plan intact');
 }
 const original=handlers['dialog.open'];
 handlers['dialog.open']=()=>{throw new Error('dialog failed')};
 await assert.rejects(app.action('add-samples',{}),/servizio locale|local service/);
 handlers['dialog.open']=original;
 kind('bam');
 check(JSON.stringify(draft)===initial&&app.state.preview===preview,'Failed pileup selection retains DNP and family');
 const selector={dataset:{field:'source'},type:'select-one',value:'tables'};
 app.onValue(selector);
 check(selector.value==='bam'&&confirmationData('confirm-source')&&JSON.stringify(draft)===initial,'Restore selection before confirming loss of input files');
 const removals=element('modal-root').innerHTML;
 check(['/a.bam','/reference.fasta','p · '+env.NewPatI18n.t('maternalCfdna')+' · Chosen'].every(text=>removals.includes(text)),
       'The source change identifies each lost input, reference and family assignment');
 await app.action('close-modal',{});
 check(JSON.stringify(draft)===initial&&app.state.preview===preview,'Dismissing a source change preserves all draft inputs and preview');
 app.onValue({dataset:{field:'source'},value:'mixed'});
 check(app.state.source==='mixed'&&!confirmationData('confirm-source')&&draft.samples.length===1,'Non-destructive mixed input change is immediate');
 kind('snp-pileup');
 dialogPaths=['/new.pileup','/new.pileup'];
 await app.action('add-samples',{});
 check(draft.samples.length===2&&draft.caller==='both'&&app.selectedModules().includes('cpi')&&app.state.preview===null,
       'A new pileup activates SNP once while keeping the configured DNP analysis');
 await selectSource(app,'tables');
 check(draft.caller==='tables'&&!draft.samples.length&&!draft.reference&&!draft.families.cpi[0].mother,'Confirmed change clears only incompatible inputs and roles');
 await app.action('new-experiment',{});
 kind('snp-pileup');
 await app.action('add-samples',{});
 check(app.state.draft.caller==='snp'&&app.state.draft.samples.length===1,'Adding just a pileup selects SNP');
 await app.action('new-experiment',{});
 const calls=app.state.draft;
 calls.samples=[{id:'P',kind:'bam',path:'/p.bam'}];
 calls.reference='/ref.fa';
 calls.resources.DNP.panel='/dnp.tsv';
 calls.resources.SNP.panel='/snp.tsv';
 const dnpOnly=JSON.stringify(app.submittedDraft());
 app.state.preview={preview_id:'dnp-only'};
 kind('snp-pileup');
 dialogPaths=['/new.pileup','/additional.pileup'];
 await app.action('add-samples',{});
 const both=app.submittedDraft();
 check(!app.state.preview&&both.caller==='both'&&both.resources.DNP.panel==='/dnp.tsv'&&
       both.resources.SNP.panel==='/snp.tsv'&&app.selectedModules().join(',')==='dnp-call,snp-call',
       'A new pileup adds SNP without replacing standalone DNP calling on BAM');
 for(const index of [2,1]){
  await app.action('remove-sample',{index});
  check(calls.caller==='both'&&calls.samples.length===index&&calls.samples[0].kind==='bam',
        'Removing a pileup preserves both callers on the remaining BAM '+index);
 }
 app.onValue({dataset:{draft:'caller'},value:'dnp'});
 check(JSON.stringify(app.submittedDraft())===dnpOnly,'Returning to DNP after removing the last pileup restores the original inputs');
 app.onValue({dataset:{draft:'caller'},value:'snp'});
 await app.action('add-samples',{});
 check(calls.caller==='snp','Adding pileups to an SNP-only BAM experiment never activates DNP');
 await app.action('new-experiment',{});
 await selectSource(app,'mixed');
 const imported=app.state.draft;
 imported.samples=[{id:'P',kind:'dnp-table',path:'/p.tsv'}];
 imported.resources.DNP.panel='/unused.tsv';
 imported.branches.DNP=['cpi'];
 kind('snp-pileup');
 await app.action('add-samples',{});
 const mixed=app.submittedDraft();
 check(mixed.caller==='snp'&&mixed.branches.DNP.includes('cpi')&&!mixed.resources.DNP.panel,
       'DNP counts and an inactive panel are not raw alignments and cannot enable DNP calling');
 dialogPaths=[];
}
async function useArchiveDraft(app,operation,data){
 await app.action(operation,data);
 const confirm=archiveConfirmation();
 if(confirm)await app.action(confirm.action,confirm);
}
async function checkSampleAssignments(app) {
 await app.action('new-experiment',{});
 app.onValue({type:'select-one',value:'tables',dataset:{field:'source'}});
 const draft=app.state.draft;
 draft.name='Trio';
 draft.samples=['Mother','Father','Child'].map(id=>({id,kind:'dnp-table',path:'/first/'+id+'.txt'}));
 draft.branches.DNP=['cpi','cpin'];
 draft.families.cpi=[{id:'P',mother:'Mother',father:'Father'}];
 draft.families.cpin=[{id:'T',mother:'Mother',father:'Father',child:'Child'}];
 await app.action('step',{index:3});
 check(app.renderNew().includes('/first/Mother.txt'),'Family review shows the source file');
 const ref=sample=>({sample});
 const pair={id:'P',mother:ref('mx'),father:ref('f')};
 const verifiedTrio={id:'T',mother:ref('ma'),father:ref('f'),child:{step:'dnp',sample:'Child'}};
 app.state.preview={
  samples:[['ma','Mother','/auto.tsv'],['mx','Mother','/x.tsv'],['my','Mother','/y.tsv'],
           ['f','Father','/f.tsv'],['Child','Child','/child&1.bam']].map(([sample_id,biological_id,original_path])=>
             ({sample_id,biological_id,original_path})),
  steps:[{workflow:'cpi',parameters:{marker_type:'DNP'},inputs:{pairs:[pair]}},
         {workflow:'cpin',parameters:{marker_type:'DNP'},inputs:{trios:[verifiedTrio]}}]
 };
 const reviewed=app.renderNew();
 const pairStart=reviewed.indexOf(' · DNP · P</h3>'),trioStart=reviewed.indexOf(' · DNP · T</h3>');
 const pairBlock=reviewed.slice(pairStart,trioStart),trioBlock=reviewed.slice(trioStart);
 check(pairStart>0&&trioStart>pairStart&&pairBlock.includes('/x.tsv')&&!pairBlock.includes('/auto.tsv')&&
       trioBlock.includes('/auto.tsv')&&!trioBlock.includes('/x.tsv')&&trioBlock.includes('/child&amp;1.bam')&&
       !reviewed.includes('/y.tsv')&&!reviewed.includes('/first/Mother.txt'),
       'Each verified pair and trio resolves its own internal input references and escapes the original paths');
 await app.action('step',{index:0});
 await app.action('remove-sample',{index:0});
 dialogPaths=['/second/Mother.txt'];
 await app.action('add-samples',{});
 dialogPaths=[];
 check(draft.samples[2].id==='Mother','Replacement reuses the visible name');
 for(const module of ['cpi','cpin']){
  const row=draft.families[module][0];
  check(!row.mother&&row.father==='Father','Replacement needs a new mother in '+module);
  app.onValue({dataset:{family:module+'|0|mother'},value:'Mother'});
 }
 check(app.renderNew().includes('id="draft-samples-summary">3</dd>'),'Summary shows the initial sample count');
 draft.samples.push({id:'Plasma',kind:'dnp-table',path:'/first/Plasma.txt'});
 app.state.preview={preview_id:'old'};
 const field={tagName:'INPUT',type:'text',dataset:{sample:'3'}};
 const send=(type,value)=>{
  field.value=value;
  events[type].forEach(handler=>handler({target:field}));
 };
 for(const value of ['','Fa','Father'])send('input',value);
 check(!app.state.preview&&element('draft-samples-summary').textContent==='3'&&
       draft.families.cpi[0].father==='Father'&&draft.families.cpin[0].father==='Father',
       'Typing a temporary duplicate invalidates the plan and updates the count without losing roles');
 send('input','Father2');send('change','Father2');
 check(draft.samples[3].id==='Father2'&&element('draft-samples-summary').textContent==='4'&&
       draft.families.cpi[0].father==='Father'&&draft.families.cpin[0].father==='Father',
       'Committing Father2 keeps the original father in both family modules');
 await app.action('remove-sample',{index:3});
 app.onValue({dataset:{sample:'0'},value:' Child '});
 check(element('draft-samples-summary').textContent==='2'&&draft.samples[0].id==='Child','Outer spaces match the biological identifier used by the plan');
 app.onValue({dataset:{sample:'0'},value:'Child'});
 check(element('draft-samples-summary').textContent==='2','Matching sample names immediately count once');
 app.onValue({dataset:{sample:'1'},value:'Father'});
 check(element('draft-samples-summary').textContent==='3','Separating names immediately restores the count');
 const trio=draft.families.cpin[0];
 check(!trio.father&&!trio.child&&trio.mother==='Mother','Exchanging names cannot transfer family roles');
 app.onValue({type:'select-one',value:'bam',dataset:{field:'source'}});
 check(confirmationData('confirm-source')&&trio.mother==='Mother','Discarding table inputs requires confirmation');
 await app.action('confirm-source',confirmationData('confirm-source'));
 check(!trio.mother&&!draft.families.cpi[0].mother,'Filtering out the selected tables invalidates both families');
}
async function checkVerifiedSteps(app) {
 await app.action('new-experiment',{});
 const i18n=env.NewPatI18n,original=i18n.language;
 const samples=['Plasma','Mother','Father','Child'].map((biological_id,index)=>({sample_id:'s'+index,biological_id}));
 app.state.draft.caller='both';
 app.state.draft.branches={DNP:['contamination','cpi'],SNP:['contamination','cpin']};
 const contamination=(marker_type,ids)=>({workflow:'contamination',parameters:{marker_type},
  inputs:{samples:ids.map(sample=>({sample}))}});
 const settings={min_fetal_reads:2,min_fetal_percent:null};
 app.state.preview={samples,steps:[
  contamination('DNP',['s2']),
  {workflow:'cpi',parameters:{marker_type:'DNP',scientific_settings:settings}},
  contamination('SNP',['s1','s2','s3']),
  {workflow:'cpin',parameters:{marker_type:'SNP',scientific_settings:{log_cpi_upper:9}}}
 ]};
 for(const language of ['it','en']){
  i18n.setLanguage(language);
  app.state.step=1;
  const help=i18n.t('contaminationHelp');
  const roles=language==='it'?['Senza CPI','presunto padre','trio']:['Without CPI','alleged father','trio'];
  check(app.renderNew().includes(help)&&roles.every(role=>help.includes(role)),
        'Contamination help distinguishes standalone, prenatal and postnatal selection '+language);
  app.state.step=3;
  const summary=(marker,ids)=>'<li>'+i18n.t('contamination')+' · '+marker+'<br>'+i18n.t('samples')+' · '+ids+'</li>';
  const review=app.renderNew();
  check(review.includes(summary('DNP','Father'))&&review.includes(summary('SNP','Mother, Father, Child')),
        'Each contamination step lists only its verified biological IDs in plan order '+language);
  for(const upper of [3,4,8,4.25]){
   settings.log_cpi_upper=upper;
   const label=i18n.field('log_cpi_upper'),shown=String(upper).replace('.',language==='it'?',':'.');
   const html=app.renderNew();
   check(html.split(label).length===2&&html.includes(label+' · '+shown+'</li>'),
         'Only the prenatal step shows its verified upper bound '+language+' '+shown);
  }
 }
 i18n.setLanguage(original);
}
async function checkBundledPanels(app) {
 const rows=JSON.parse(fs.readFileSync(path.join(web,'../panel_data/catalog.json'),'utf8'));
 app.state.boot.marker_panels=rows.map(row=>({...row,path:'/offline/'+row.build+'/'+row.source}));
 const pick=(panelChoice,value)=>app.onValue({dataset:{panelChoice},value});
 const file=async(key,value)=>{
  dialogPaths=[value];
  await app.action('choose-path',{key,filter:'table'});
  dialogPaths=[];
 };
 await app.action('new-experiment',{});
 const draft=app.state.draft,{DNP,SNP}=draft.resources;
 draft.name='Offline';
 draft.samples=[{id:'P',kind:'bam',path:'/a.bam'}];
 app.onValue({dataset:{draft:'caller'},value:'both'});
 check(app.renderNew().includes('data-panel-choice="build"')&&!DNP.panel&&!SNP.panel,'No implicit panel assembly or cutoff');
 pick('build','grch37');
 check(!DNP.panel&&!SNP.panel&&app.renderNew().includes('798 loci'),'Assembly alone does not choose an autosomal cutoff');
 pick('DNP','0.3');pick('SNP','0.8');
 check(DNP.panel.includes('/grch37/')&&DNP.panel.includes('0.3')&&DNP.popfreq.includes('0.3')&&
       SNP.panel.includes('0.8')&&SNP.popfreq.includes('0.8'),'Marker-specific cutoffs pair autosomes with their own frequencies');
 await app.action('step',{index:1});
 app.onValue({type:'checkbox',dataset:{fetalOption:'true'},checked:true});
 const regional=draft.fetal_sex.panels;
 const x=regional.x.path,y=regional.y.path;
 check(x&&y&&x!==y&&regional.x.marker==='DNP'&&regional.y.marker==='SNP','Regional X and Y files are separate from autosomes');
 pick('DNP','0.5');
 check(x===regional.x.path&&y===regional.y.path,'Autosomal cutoff leaves both regional panels unchanged');
 app.onValue({dataset:{fetalMarker:'autosomes'},value:'SNP'});
 check(regional.x.marker==='SNP'&&regional.x.path&&x!==regional.x.path&&y===regional.y.path,'Changing marker type switches X and preserves the shared Y');
 app.onValue({type:'checkbox',dataset:{branch:'DNP|cpi'},checked:true});
 check(app.renderNew().includes('data-panel-choice="acknowledge"')&&app.renderNew().includes('54')&&app.renderNew().includes('41'),
       'DNP warning distinguishes all differences from those above tolerance in the active table');
 await app.action('step',{index:2});
 check(app.state.step===1&&app.state.error,'An unconfirmed DNP frequency table blocks the analysis');
 app.onValue({dataset:{panelChoice:'acknowledge'},type:'checkbox',checked:true});
 const submitted=app.submittedDraft();
 check(submitted.dnp_frequency_acknowledgement&&!app.normalizeDraft(submitted).dnp_frequency_acknowledgement,
       'A new experiment cannot inherit acceptance of bundled DNP frequencies');
 await file('fetal-panel.x.path','/my-X.tsv');
 check(app.renderNew().includes('id="custom-panel-assembly"')&&!app.submittedDraft().custom_panel_assembly,
       'A custom list has an explicit assembly control without guessing its build');
 pick('custom','grch37');
 check(app.normalizeDraft(app.submittedDraft()).custom_panel_assembly==='grch37',
       'An explicit declaration survives reopening the draft');
 await app.onValue({dataset:{referenceBuild:'new'},value:'grch38'});
 check(DNP.panel.includes('/grch38/')&&SNP.popfreq.includes('/grch38/')&&regional.y.path.includes('/grch38/')&&
       regional.x.path==='/my-X.tsv'&&!draft.dnp_frequency_acknowledgement,'Assembly changes update bundled files only and reset acknowledgement');
 check(app.submittedDraft().custom_panel_assembly==='grch37'&&
       app.renderNew().includes(env.NewPatI18n.t('customAssemblyConflict')),
       'Changing the reference does not silently relabel a custom list and warns on a mismatch');
 pick('custom','grch38');
 check(!app.renderNew().includes(env.NewPatI18n.t('customAssemblyConflict')),
       'A matching explicit declaration clears the assembly conflict');
 await file('resource.DNP.panel','/my-panel.tsv');
 check(!DNP.popfreq,'A custom panel cannot silently reuse the previous frequency table');
 await file('resource.DNP.popfreq','/my-frequencies.tsv');
 pick('DNP','0.8');
 check(DNP.panel==='/my-panel.tsv'&&DNP.popfreq==='/my-frequencies.tsv','Preset changes preserve custom files');
 await app.action('restore-marker-file',{key:'resource.DNP.panel'});
 check(DNP.panel.includes('0.8')&&DNP.popfreq==='/my-frequencies.tsv','Restore affects only the requested override');
 await app.action('restore-marker-file',{key:'resource.DNP.popfreq'});
 check(DNP.popfreq.includes('0.8')&&!draft.dnp_frequency_acknowledgement,'Restored DNP frequencies require a fresh confirmation');
 app.onValue({type:'checkbox',dataset:{fetalOption:'true'},checked:false});
 await selectSource(app,'tables');
 draft.samples=[{id:'P',kind:'snp-table',path:'/p.tsv'}];
 check(!SNP.panel&&SNP.cpi_cutoffs.length===1&&SNP.cpi_cutoffs[0].path===SNP.cpin_panel&&
       SNP.cpin_panel===SNP.contamination_panel,'Imported tables use the autosomal panel for downstream modules');
 await file('resource.SNP.cpin_panel','/my-cpin.tsv');
 pick('SNP','0.5');
 check(SNP.cpin_panel==='/my-cpin.tsv'&&SNP.cpi_cutoffs[0].path.includes('0.5')&&SNP.popfreq.includes('0.5'),
       'Changing the cutoff preserves an optional custom panel');
 await file('cutoff.SNP.0','/my-cpi.tsv');
 pick('SNP','0.8');
 check(SNP.cpi_cutoffs[0].path==='/my-cpi.tsv','A custom CPI list survives later preset changes');
 await app.action('restore-marker-file',{key:'cutoff.SNP.0'});
 check(SNP.cpi_cutoffs[0].path.includes('0.8')&&SNP.cpi_cutoffs[0].label==='Cutoff_0.8','Restore the active preset without discarding other files');
 check(!app.submittedDraft().custom_panel_assembly,'Inactive lists do not leave a stale assembly in the submitted draft');
 draft.calling_run='test-call';
 check(app.submittedDraft().custom_panel_assembly==='grch38','A post-calling review retains its declaration without a FASTA');
 await app.action('new-experiment',{});
 await selectSource(app,'tables');
 const tables=app.state.draft;
 tables.samples=[{id:'P',kind:'dnp-table',path:'/P.txt'}];
 tables.branches.DNP=['cpi'];
 pick('build','grch37');pick('DNP','0.3');
 pick('acknowledge',true);
 app.onValue({dataset:{cutoff:'DNP|0'},value:'Full'});
 await app.action('add-cutoff',{marker:'DNP'});
 app.onValue({dataset:{cutoff:'DNP|1'},value:'First'});
 await file('cutoff.DNP.1','/first.tsv');
 const cutoffs=()=>app.submittedDraft().resources.DNP.cpi_cutoffs;
 const expected=JSON.stringify(cutoffs()),accepted=tables.dnp_frequency_acknowledgement;
 check(accepted&&cutoffs().map(row=>row.label).join(',')==='Full,First','Bundled and custom cutoffs have explicit labels');
 await selectSource(app,'mixed');
 check(JSON.stringify(cutoffs())===expected,'Both compatible cutoffs are available to the mixed workflow');
 await selectSource(app,'tables');
 check(JSON.stringify(cutoffs())===expected&&tables.dnp_frequency_acknowledgement===accepted,
       'A reversible source change preserves the full ordered panel selection and its frequency confirmation');
 await selectSource(app,'mixed');
 app.onValue({dataset:{cutoff:'DNP|0'},value:'Caller'});
 await app.action('remove-cutoff',{marker:'DNP',index:'1'});
 await selectSource(app,'tables');
 check(JSON.stringify(cutoffs())===expected,'An edited caller list does not overwrite the table list');
 await selectSource(app,'mixed');
 check(cutoffs().length===1&&cutoffs()[0].label==='Caller','The caller keeps its own renamed selection');
 app.onValue({dataset:{draft:'caller'},value:'snp'});
 check(JSON.stringify(cutoffs())===expected,'An imported DNP branch in mixed mode restores its table selection');
 const bundled=cutoffs()[0].path;
 await app.action('new-experiment',{});
 await selectSource(app,'tables');
 const manual=app.state.draft;
 manual.samples=[{id:'P',kind:'dnp-table',path:'/P.txt'}];
 manual.branches.DNP=['cpi'];
 await app.action('add-cutoff',{marker:'DNP'});
 await file('cutoff.DNP.0',bundled);
 await selectSource(app,'mixed');
 await selectSource(app,'tables');
 check(cutoffs()?.[0].path===bundled,'A bundled file chosen manually survives without a selected preset');
 const savedLanguage=env.NewPatI18n.language,savedReuse=handlers['run.reuse'];
 const strict=app.state.boot.marker_panels.find(row=>row.marker==='DNP'&&row.role==='autosomes'&&
  row.build==='grch37'&&row.cutoff==='0.8').path;
 for(const language of ['it','en']){
  env.NewPatI18n.setLanguage(language);
  await app.action('new-experiment',{});
  await selectSource(app,'tables');
  const prepare=async()=>{
   const current=app.state.draft;
   current.name='Selection';current.samples=[{id:'P',kind:'dnp-table',path:'/P.txt'}];
   current.branches.DNP=['cpi','cpin'];
   await file('resource.DNP.cpin_panel',strict);
   await file('resource.DNP.popfreq','/local-frequency.tsv');
  };
  const selections=()=>app.submittedDraft().resources.DNP;
  await prepare();
  await selectSource(app,'mixed');
  await selectSource(app,'tables');
  check(selections().cpin_panel===strict,'Browse preserves a bundled postnatal panel without a preset '+language);
  await app.action('new-experiment',{});
  await selectSource(app,'tables');
  await prepare();
  pick('build','grch37');pick('DNP','0.3');
  app.onValue({dataset:{cutoff:'DNP|0'},value:'Wide'});
  await app.action('add-cutoff',{marker:'DNP'});
  app.onValue({dataset:{cutoff:'DNP|1'},value:'Strict'});
  await file('cutoff.DNP.1',strict);
  const before=app.submittedDraft();
  const samePanels=()=>JSON.stringify(cutoffs())===JSON.stringify([{label:'Wide',path:bundled},{label:'Strict',path:strict}])&&
    selections().cpin_panel===strict&&selections().popfreq==='/local-frequency.tsv';
  check(samePanels(),'Distinct automatic and explicit bundled panels before switching '+language);
  await selectSource(app,'mixed');
  check(samePanels(),'Mixed inputs retain the manually chosen bundled path and order '+language);
  await app.navigate('home');await app.action('resume-draft',{});
  await selectSource(app,'tables');
  check(samePanels(),'Resuming and returning to tables preserves both CPI selections '+language);
  pick('DNP','0.5');
  check(cutoffs()[0].path.includes('0.5')&&cutoffs()[1].path===strict&&selections().cpin_panel===strict,
        'Only the automatic panel follows a new preset '+language);
  await app.action('remove-cutoff',{marker:'DNP',index:0});
  pick('DNP','0.3');
  check(cutoffs().length===1&&cutoffs()[0].path===strict,'Removing another row does not change file provenance '+language);
  await app.action('step',{index:1});
  check(app.renderNew().includes('data-action="restore-marker-file" data-key="cutoff.DNP.0"')&&
        app.renderNew().includes('data-action="restore-marker-file" data-key="resource.DNP.cpin_panel"'),
        'A manually chosen bundled list can be reconnected to the preset '+language);
  await app.action('restore-marker-file',{key:'cutoff.DNP.0'});
  await app.action('restore-marker-file',{key:'resource.DNP.cpin_panel'});
  pick('DNP','0.5');
  check(cutoffs()[0].path.includes('0.5')&&cutoffs()[0].label==='Strict'&&selections().cpin_panel===cutoffs()[0].path,
        'Restoring the preset reconnects both files and retains a custom label '+language);
  handlers['run.reuse']=()=>before;
  await useArchiveDraft(app,'reuse-run',{id:run.id});
  await selectSource(app,'mixed');await selectSource(app,'tables');
  check(samePanels(),'Opening a saved mixed-cutoff configuration preserves every selected file '+language);
  const checked=app.state.preview={preview_id:'keep'};
  pick('build','grch38');
  check(confirmationData('confirm-panel-change')&&element('modal-root').innerHTML.includes(strict),
        'A conflicting assembly identifies the selected file before changing the preset '+language);
  await app.action('close-modal',{});
  check(samePanels()&&app.state.preview===checked,'Cancelling the change preserves the saved selection and plan '+language);
  pick('build','grch38');
  await app.action('confirm-panel-change',confirmationData('confirm-panel-change'));
  check(samePanels()&&!app.state.preview&&app.renderNew().includes('value="grch38" selected'),
        'A confirmed preset change keeps saved files and requires a new plan check '+language);
 }
 env.NewPatI18n.setLanguage(savedLanguage);
 handlers['run.reuse']=savedReuse;
 delete app.state.boot.marker_panels;
}
async function checkReusedTablePanels(app) {
 const rows=JSON.parse(fs.readFileSync(path.join(web,'../panel_data/catalog.json'),'utf8'));
 app.state.boot.marker_panels=rows.map(row=>({...row,path:'/offline/'+row.build+'/'+row.source}));
 const pick=(panelChoice,value)=>app.onValue({dataset:{panelChoice},value});
 const priorLanguage=env.NewPatI18n.language;
 const previous={...handlers};
 const choose=async(key,value)=>{
  dialogPaths=[value];
  await app.action('choose-path',{key,filter:'table'});
  dialogPaths=[];
 };
 for(const language of ['it','en']){
  env.NewPatI18n.setLanguage(language);
  const warning=language==='it'?'Le liste precedenti indicano GRCh37':'The previous lists indicate GRCh37';
  const frequency=app.state.boot.marker_panels.find(row=>row.marker==='SNP'&&row.role==='frequencies'&&
        row.build==='grch37'&&row.cutoff==='0.8').path;
  handlers['run.prepare']=()=>({
   name:'Continue',caller:'tables',calling_source:{run_id:run.id,module:'cpi',assembly:null,previous_panel_assembly:'grch37'},
   samples:['M','F','C'].map(id=>({id,kind:'snp-table',path:'/counts/'+id+'.txt'})),
   branches:{SNP:['cpi']},resources:{SNP:language==='it'?{popfreq:frequency}:{}},
   families:{cpi:[{id:'P',mother:'M',father:'F'}],cpin:[{id:'T',mother:'M',father:'F',child:'C'}]}
  });
  app.state.view='archive';app.state.runId=run.id;
  await useArchiveDraft(app,'prepare-module',{module:'cpi',counts:'true'});
  app.onValue({type:'checkbox',dataset:{branch:'SNP|cpin'},checked:true});
  await app.action('step',{index:0});
  check(app.renderNew().includes('GRCh37')&&!app.submittedDraft().custom_panel_assembly,
        'The prior assembly is a hint, not a declaration '+language);
  const unknown=language==='it'?'Verifica l’assembly dei conteggi alla fonte':'Check the original assembly of the counts';
  delete app.state.draft.calling_source.previous_panel_assembly;
  check(app.renderNew().includes(unknown)&&!app.submittedDraft().custom_panel_assembly,
        'Reused counts with no saved build require verification at the source '+language);
  app.state.draft.calling_source.previous_panel_assembly='grch37';
  if(language==='it'){
   check(/id="panel-cutoff-SNP"[^>]*><option value="" selected>/.test(app.renderNew()),
         'Inherited frequencies alone do not claim a site selection');
   pick('build','grch37');
   check(app.submittedDraft().resources.SNP.popfreq===frequency&&!app.submittedDraft().resources.SNP.cpi_cutoffs,
         'A standalone frequency file survives preset synchronization');
   pick('SNP','0.8');
   check(app.submittedDraft().resources.SNP.cpi_cutoffs[0].path.includes('/grch37/'),
         'Choosing the existing frequency cutoff adds the missing panel');
  }
  pick('build','grch38');pick('SNP','0.8');
  const selected=app.submittedDraft().resources.SNP;
  check(selected.cpi_cutoffs[0].label==='Cutoff_0.8'&&selected.cpi_cutoffs[0].path===selected.cpin_panel&&
        selected.popfreq.includes('/grch38/')&&selected.popfreq.includes('0.8'),
        'Both follow-up CPI panels and frequencies reach the submitted draft '+language);
  await app.action('step',{index:1});
  await choose('resource.SNP.cpin_panel','/local.tsv');
  pick('custom','grch37');
  await app.action('restore-marker-file',{key:'resource.SNP.cpin_panel'});
  for(const index of [1,0]){
   await app.action('step',{index});
   const selector=app.renderNew().match(/id="custom-panel-assembly".*?<\/select>/)?.[0];
   check(app.submittedDraft().custom_panel_assembly==='grch37'&&selector?.includes('value="grch37" selected'),
         'Restoring the last preset keeps a local declaration editable on step '+index+' '+language);
  }
  await app.action('step',{index:3});
  check(app.renderNew().includes(env.NewPatI18n.t('customPanelAssembly')+' · GRCh37'),
        'The review shows the declaration sent with the linked counts '+language);
  await app.action('step',{index:0});
  pick('custom','');
  check(!app.submittedDraft().custom_panel_assembly,'The user can withdraw a local declaration '+language);
  await app.action('step',{index:3});
  check(app.renderNew().includes(warning)&&app.renderNew().includes('GRCh38')&&app.renderNew().includes('Cutoff_0.8'),
        'The review names the active panel and explains the changed assembly '+language);
  pick('build','grch37');
  check(!app.renderNew().includes(warning),'Restoring the original assembly clears the warning '+language);
  await app.action('step',{index:1});
  await app.action('remove-cutoff',{marker:'SNP',index:'0'});
  await app.action('clear-path',{key:'resource.SNP.cpin_panel'});
  await choose('resource.SNP.popfreq','/my-frequencies.tsv');
  pick('build','grch38');pick('SNP','0.5');
  const cleared=app.submittedDraft().resources.SNP;
  check(cleared.cpi_cutoffs.length===0&&cleared.cpin_panel===null&&cleared.popfreq==='/my-frequencies.tsv',
        'Changing presets preserves deliberate removals and custom frequencies '+language);
  check(app.renderNew().includes('id="custom-panel-assembly"'),
        'Custom frequencies alone expose the assembly selector '+language);
  await app.action('step',{index:3});
  check(app.renderNew().includes(env.NewPatI18n.t('allEligibleSites'))&&!app.renderNew().includes(warning),
        'The review shows all sites when no filter is active and ignores inactive presets '+language);
  handlers['plan.preview']=params=>({preview_id:'changed',samples:params.draft.samples,steps:[],detected_panel_assembly:'grch38'});
  handlers['analysis.start']=()=>({id:'continued',status:'planned'});
  const offset=requests.length;
  await app.action('start-analysis',{});
  check(requests.slice(offset).map(r=>r.method).join(',')==='plan.preview'&&app.state.preview?.preview_id==='changed'&&
        app.renderNew().includes(warning),'A newly recognized custom list is reviewed before starting '+language);
  await app.action('start-analysis',{});
  const launches=requests.slice(offset).filter(r=>r.method==='analysis.start');
  check(launches.length===1&&launches[0].params.preview_id==='changed','The advisory allows the reviewed plan to run '+language);
  const inherited=handlers['run.prepare']();
  inherited.calling_source.assembly=inherited.custom_panel_assembly='grch37';
  handlers['run.prepare']=()=>inherited;
  app.state.view='archive';app.state.runId=run.id;
  await useArchiveDraft(app,'prepare-module',{module:'cpi',counts:'true'});
  await app.action('step',{index:0});
  pick('custom','');pick('build','grch38');
  check(app.submittedDraft().custom_panel_assembly==='grch37'&&!app.renderNew().includes('id="custom-panel-assembly"')&&
        app.renderNew().includes(env.NewPatI18n.t('callingAssembly')+' · GRCh37')&&!app.renderNew().includes(unknown),
        'A declaration inherited with linked counts stays visible and locked '+language);
 }
 env.NewPatI18n.setLanguage(priorLanguage);
 Object.assign(handlers,previous);
 delete app.state.boot.marker_panels;
}
async function checkFrequencyReview(app) {
 await app.action('new-experiment',{});
 const draft=app.state.draft;
 draft.name='Frequency review';
 draft.samples=[{id:'P',kind:'bam',path:'/a.bam'}];
 draft.resources.DNP.popfreq='/input/custom.tsv';
 await app.action('step',{index:1});
 check(!app.renderNew().includes('data-action="review-frequencies"'),'No DNP review for an inactive CPI');
 app.onValue({type:'checkbox',dataset:{branch:'DNP|cpin'},checked:true});
 check(app.renderNew().includes('data-action="review-frequencies"')&&!app.renderNew().includes('data-panel-choice="acknowledge"'),
       'Custom DNP frequencies can be reviewed without accepting a bundled file');
 const before=JSON.stringify(draft), lang=env.NewPatI18n.language;
 const modal=()=>element('modal-root').innerHTML;
 handlers['plan.dnp_frequencies']=({draft,mode,offset,source_sha256})=>{
  assert.equal(draft.resources.DNP.popfreq,'/input/custom.tsv');
  if(mode==='above')assert.equal(source_sha256,'abc');
  return {name:'<sample>.tsv',source_sha256:'abc',counts:{different:51,above:1,outside:2,all:52},offset,mode,limit:50,
          rows:[{line:2,chr:'chr<1>',pos1:'10',pos2:'11',ref:'0.3',alt:'0.70000001',sum:'1.00000001',delta:'+0.00000001',direction:'above'},
                {line:3,chr:'chr1',pos1:'12',pos2:'13',ref:'0.5',alt:'0.25',sum:'0.75',delta:'-0.25',direction:'below'},
                {line:4,chr:'chr1',pos1:'14',pos2:'15',ref:'0.5',alt:'0.5',sum:'1.0',delta:'0',direction:'equal'}]
                 .filter(row=>mode==='all'||mode==='different'&&row.direction!=='equal'||row.direction===mode)};
 };
 for(const [language,above,below] of [['it','Somma superiore a 1','Somma inferiore a 1'],['en','Sum above 1','Sum below 1']]){
  env.NewPatI18n.setLanguage(language);
  await app.action('review-frequencies',{});
  check(modal().includes('data-offset="50"')&&modal().includes(above)&&modal().includes(below)&&
        modal().includes('chr&lt;1&gt;')&&modal().includes('&lt;sample&gt;')&&modal().includes('+0.00000001'),
        'Review uses escaped labels, explicit directions and exact decimal strings in '+language);
  await app.action('review-frequencies',{mode:'above',digest:'abc'});
  check(modal().includes(above)&&!modal().includes('-0.25')&&!modal().includes('data-offset="50"'),
        'Filter to isolate only excess frequencies in '+language);
  await app.action('review-frequencies',{mode:'all',digest:'abc'});
  check((modal().match(/class="frequency-flag"/g)||[]).length===2&&modal().includes('chr1:14–15'),
        'Only rows with nonzero differences receive a red background in '+language);
  await app.action('close-modal',{});
 }
 env.NewPatI18n.setLanguage(lang);
 app.state.boot.marker_panels=[{path:draft.resources.DNP.popfreq,build:'grch37',sha256:'abc'}];
 await app.action('review-frequencies',{});
 check(modal().includes('GRCh37 / hg19'),'A preset review names the selected assembly');
 app.state.boot.marker_panels[0].sha256='changed';
 await app.action('review-frequencies',{});
 check(modal().includes('role="alert"')&&!modal().includes('<table'),'A changed preset cannot be reviewed as the bundled original');
 delete app.state.boot.marker_panels;
 await app.action('close-modal',{});
 const pending=app.action('review-frequencies',{});
 await app.action('close-modal',{});
 await pending;
 check(!modal()&&JSON.stringify(draft)===before,'A delayed frequency review cannot reopen the dialog or change the draft');
 delete handlers['plan.dnp_frequencies'];
}
function checkTranslations(app) {
  const {strings, fields} = env.NewPatI18n;
  const placeholders = text => (text.match(/\{\w+\}/g) || []).sort();
  for (const [name, entries] of Object.entries({strings, fields})) {
    for (const [key, pair] of Object.entries(entries)) {
      check(Array.isArray(pair) && pair.length === 2 && pair.every(s => typeof s === 'string' && s.trim()),
            'Nonempty Italian and English labels for ' + name + '.' + key);
      assert.deepEqual(placeholders(pair[0]), placeholders(pair[1]), 'Placeholders for ' + name + '.' + key);
    }
  }
  for (const [,key] of htmlSource.matchAll(/data-text="([^"]+)"/g)) {
    assert(Object.hasOwn(strings, key), 'Missing translation for the interface element ' + key);
  }
  for (const script of localScripts) {
    const source = fs.readFileSync(path.join(web, script), 'utf8');
    check(!source.includes('window.open('), 'Stays in the desktop window: ' + script);
    for (const [,key] of source.matchAll(/\bt\(\s*['"]([^'"]+)['"]\s*\)/g)) {
      assert(Object.hasOwn(strings, key), 'Missing translation in ' + script + ': ' + key);
    }
  }
  for (const bit of [1,2,4,8,16,32,64,128,256,512,1024,2048]) {
    assert(Object.hasOwn(strings, 'readFlag.' + bit), 'Read flag label ' + bit);
  }
  const i18n = env.NewPatI18n, original = i18n.language;
  for (const [language, points, percent, small, eligible] of [
    ['it', '1,25 punti %', '1,25 %', '1,20000e-7', 'Ammissibile'],
    ['en', '1.25 percentage points', '1.25 %', '1.20000e-7', 'Eligible'],
  ]) {
    i18n.setLanguage(language);
    for (const unit of ['percentage_points','punti %','percentage points','%']) {
      const field = {key: 'estimate', value: '0.0125', scale: 100, unit};
      const expected = unit === '%' ? percent : points;
      const cell = app.resultCell(field.value, field);
      check(app.metricValue(field) === expected && cell.includes('>' + expected + '</span>') &&
            cell.includes('0.0125'), 'Summary and table preserve the original and display unit ' + language + ' ' + unit);
    }
    check(app.metricValue({value:'0.00000012'}) === small &&
          app.resultCell('0.00000012',{key:'estimate'}).includes(small), 'Matching exponential display in ' + language);
    check(app.resultCell('eligible', {key:'Status'}) === eligible &&
          app.resultCell('eligible', {key:'Status', values:{eligible:'Recorded'}}) === 'Recorded' &&
          app.resultCell('raw <code>', {key:'Status'}) === 'raw &lt;code&gt;',
          'Prefer supplied status descriptions and preserve unknown values in ' + language);
  }
  i18n.setLanguage(original);
}

function checkCurveNavigation(markup) {
  const id = /data-curve-chart="([^"]+)"/.exec(markup)[1];
  const count = (markup.match(/data-curve-point="/g) || []).length;
  let scans = 0, writes = 0;
  const container = {
    dataset: {curveChart: id},
    querySelectorAll(selector) {
      assert.equal(selector, '[data-curve-point]');
      scans++;
      return points;
    },
  };
  const points = Array.from({length: count}, (_, i) => ({
    dataset: {curvePoint: String(i)},
    tab: i === 0 ? '0' : '-1',
    classList: {toggle() {}},
    setAttribute(key, value) {
      assert.equal(key, 'tabindex');
      this.tab = value;
      writes++;
    },
    closest(selector) {
      if (selector === '[data-curve-point]') return this;
      return selector === '[data-curve-chart]' ? container : null;
    },
    focus() {
      document.activeElement = this;
      events.focusin.forEach(listener => listener({target: this}));
    },
  }));
  const press = key => events.keydown.forEach(listener =>
    listener({key, target: document.activeElement, preventDefault() {}})
  );
  points[0].focus();
  scans = writes = 0;
  press('ArrowRight');
  press('End');
  press('ArrowLeft');
  check(count === 1000 && scans === 0 && writes === 6,
        'Three moves on a full chart update only the old and new tab stops without rescanning the plot');
  check(document.activeElement === points[998] && points[998].tab === '0' &&
        points.filter(point => point.tab === '0').length === 1,
        'A full plot retains exactly one tab stop at the keyboard selection');
  press('End');
  press('Escape');
  press('ArrowRight');
  check(!element(id + '-tooltip').hidden && document.activeElement === points[999],
        'At the last point an arrow key restores a dismissed tooltip without moving past the chart');
}

async function checkArchiveDraftChanges(app,defer){
 const {state}=app,prior={...handlers},language=env.NewPatI18n.language;
 await startFresh(app);
 const personal=state.draft;
 app.onValue({dataset:{draft:'name'},value:'Unfinished <study>'});
 check(element('draft-name-summary').textContent===personal.name,'The sidebar follows name edits as plain text');
 await app.loadRun(run.id);
 const cases=[
  ['reuse-run','run.reuse',{id:run.id}],
  ['prepare-module','run.reuse',{module:'snp-call'}],
  ['prepare-module','run.prepare',{module:'cpin'}],
  ['prepare-module','run.prepare',{module:'contamination',counts:'true'}],
  ['resume-calling','run.review_calling',{}],
 ];
 for(const [operation,method,data] of cases){
  const label=operation+' '+(data.module||'');
  for(const lang of ['en','it']){
   env.NewPatI18n.setLanguage(lang);
   const count=requests.length;
   if(data.counts)await app.action('choose-count-analysis',{});
   await app.action(operation,data);
   const prompt=archiveConfirmation();
   check(requests.length===count&&prompt?.operation===operation&&prompt.id===run.id&&
    element('modal-root').innerHTML.includes(lang==='en'?'Discard the current draft':'Vuoi scartare la bozza'),
    'Replacing a draft requires confirmation before '+label+' '+lang);
   await app.action('close-modal',{});
   check(state.draft===personal&&personal.name==='Unfinished <study>','Cancellation keeps the draft for '+label);
  }
  for(const fail of [false,true]){
   const pending=defer();
   handlers[method]=()=>pending.promise;
   await app.action(operation,data);
   const prompt=archiveConfirmation();
   const loading=app.action(prompt.action,prompt);
   await tick();
   const request=requests.at(-1);
   check(request.method===method&&request.params.run_id===run.id&&
         (method!=='run.prepare'||(request.params.module===data.module&&
           !!request.params.from_calling_tables===!!data.counts)),'Confirmed action preserves the choice for '+label);
   // The user can dismiss a pending confirmation, then open a different result.
   await app.action('close-modal',{});
   await app.loadRun('other');
   if(fail)pending.reject(new Error('Abandoned load'));else pending.resolve({name:'Old request'});
   await loading;
   check(state.view==='archive'&&state.runId==='other'&&state.draft===personal,
         'Abandoned archive action ignored for '+label+' failure='+fail);
   await app.loadRun(run.id);
  }
 }
 await startFresh(app);
 const pristine=state.draft;
 for(const [operation,method,data] of cases){
  await app.loadRun(run.id);
  if(data.counts)await app.action('choose-count-analysis',{});
  const waiting=defer();
  handlers[method]=()=>waiting.promise;
  const loading=app.action(operation,data);
  await tick();
  check(!archiveConfirmation()&&requests.at(-1).method===method,'No confirmation for an empty draft '+operation);
  if(data.counts)await app.action('close-modal',{});
  await app.loadRun('other');
  waiting.resolve({name:'Abandoned draft'});
  await loading;
  check(state.runId==='other'&&state.view==='archive'&&state.draft===pristine,
        'A late archive response cannot redirect a newer result '+operation+' '+(data.module||''));
 }
 Object.assign(handlers,prior);
 env.NewPatI18n.setLanguage(language);
}
async function checkReviewPlanChanges(app,defer){
 const {state}=app,original=handlers['plan.preview'];
 await startFresh(app);
 Object.assign(state.draft,{name:'Tables',caller:'tables',samples:[{id:'P',kind:'snp-table',path:'/p.tsv'}]});
 state.step=3;
 const preview={preview_id:'current',samples:[],steps:[],reviewable_tables:[]};
 const missing=()=>Promise.reject(new Error('Missing p.tsv'));
 for(const fail of [true,false]){
  const waiting=defer();
  handlers['plan.preview']=()=>waiting.promise;
  const validating=app.action('validate-plan',{});
  await tick();
  handlers['plan.preview']=fail?missing:()=>preview;
  if(fail){
   await assert.rejects(app.action('review-tables',{}),/Missing p.tsv/);
   waiting.resolve(preview);
  }else{
   state.error='Previous failure';
   await app.action('review-tables',{});
   await app.action('close-modal',{});
   waiting.reject(new Error('Old failure'));
  }
  await validating;
  check(fail?!state.preview:state.preview?.preview_id==='current'&&!state.error,
        'The most recent review controls the plan and error, failure='+fail);
  if(fail){
   const count=requests.length;
   await assert.rejects(app.action('start-analysis',{}),/Missing p.tsv/);
   check(requests.slice(count).map(r=>r.method).join(',')==='plan.preview',
         'Start validates again after a failed table review');
  }
 }
 app.onValue({dataset:{draft:'name'},value:'Changed'});
 const dismissed=defer();
 handlers['plan.preview']=()=>dismissed.promise;
 const opening=app.action('review-tables',{});
 await tick();
 await app.action('close-modal',{});
 handlers['plan.preview']=missing;
 await assert.rejects(app.action('validate-plan',{}),/Missing p.tsv/);
 dismissed.resolve(preview);
 await opening;
 check(!state.preview&&!element('modal-root').innerHTML,'Dismissing the review prevents late restoration');
 handlers['plan.preview']=original;
}
async function checkReviewScopes(app) {
  const {state} = app;
  const dialog = () => element('modal-root').innerHTML;
  const target = {sample: 'snp_Father', marker: 'SNP', biological_id: 'Father', name: 'F.tsv', regions: []};
  const targets = ['A', 'B', 'C'].map(family => ({
    ...target, step:'snp_cpi_' + family, module:'cpi', families:[family]
  }));
  const source = {source_sha256:'a'.repeat(64), loci:[['chr1', 2]], reasons:['<note>']};
  state.view = 'new';
  state.step = 3;
  Object.assign(state.draft, {caller:'tables', samples:[{id:'Father', kind:'snp-table', path:'F.tsv'}],
    locus_reviews:{snp_cpi_A:{snp_Father:source}, snp_cpi_C:{snp_Father:{...source, source_sha256:'b'.repeat(64)}}}});
  state.preview = {preview_id:'review', reviewable_tables:targets, steps:[]};
  handlers['plan.loci'] = () => ({source_sha256:source.source_sha256, matched:2, offset:0, limit:100,
                                rows:[{locus:['chr1',2]}, {locus:['chr1',3]}]});
  let applied;
  handlers['plan.review_loci'] = params => {
    applied = params;
    return {...state.preview, locus_review_families:{}, locus_reviews:{...state.draft.locus_reviews,
      snp_cpi_B:{snp_Father:params}}};
  };
  await app.action('review-table',{index:'1'});
  check(!dialog().includes('checked') && (dialog().match(/data-action="reuse-loci"/g)||[]).length === 1,
        'A shared father has no automatic exclusions and only the identical source is offered for reuse');
  app.onValue({type:'checkbox', checked:true, dataset:{locusIndex:'1'}});
  app.onValue({value:'own reason', dataset:{locusReason:'1'}});
  await app.action('reuse-loci',{index:'0'});
  check(dialog().includes('&lt;note&gt;') && dialog().includes('own reason') && !dialog().includes('<note>'),
        'Explicit reuse retains and escapes per-site explanations');
  await app.action('apply-loci',{});
  check(applied.step === 'snp_cpi_B' && JSON.stringify(applied.loci) === '[["chr1",3],["chr1",2]]' &&
        JSON.stringify(applied.reasons) === '["own reason","<note>"]' && source.loci.length === 1,
        'Only the chosen family receives the combined coordinates and their aligned reasons');
  await app.action('review-table',{index:'1'});
  let release;
  handlers['plan.review_loci']=()=>new Promise(resolve=>{release=resolve});
  const reviewing=app.action('apply-loci',{});
  await tick();
  const previous=handlers['plan.preview'];
  handlers['plan.preview']=()=>({preview_id:'replacement',samples:[],steps:[]});
  await app.action('validate-plan',{});
  release({preview_id:'abandoned',locus_reviews:{},locus_review_families:{},steps:[]});
  await reviewing;
  check(state.preview.preview_id==='replacement'&&state.draft.locus_reviews?.snp_cpi_B,
        'An obsolete review cannot overwrite the more recent validation or its exclusions');
  await app.action('close-modal',{});
  handlers['plan.preview']=previous;
}

const prenatal={file:{id:'prenatal',module:'cpi',name:'family_panel_1.tsv',kind:'table',cutoff:'A'},columns:[{key:'Iteration',label:'Minimum fetal reads'},{key:'log_CPI',label:'log₁₀(CPI)'},{key:'CPI',label:'CPI'},{key:'NotMismatch',label:'Matching sites'},{key:'Mismatch',label:'Mismatching sites'}],rows:[{Iteration:'2',log_CPI:'-3.123456789012345',CPI:'0.0007525631256789',NotMismatch:'12',Mismatch:'2'},{Iteration:'3',log_CPI:'0',CPI:'1',NotMismatch:'10',Mismatch:'0'},{Iteration:'4',log_CPI:'NA',CPI:'Inf',NotMismatch:'8',Mismatch:'1'}],total:3,has_more:false};

async function checkUiWrites(app) {
 const initial=env.NewPatI18n.language,other=initial==='en'?'it':'en',motion=app.state.motion;
 const save=handlers['ui.save'],writes=[];
 let release;
 handlers['ui.save']=({preferences})=>{
  writes.push(preferences);
  if(writes.length===1)return new Promise(resolve=>{release=()=>resolve(preferences)});
  return preferences;
 };
 const switching=app.changeLanguage(other);
 await tick();
 const toggling=app.onValue({dataset:{field:'motion'},type:'checkbox',checked:!motion});
 const saving=app.action('save-preferences',{});
 await tick();
 check(writes.length===1,'Motion and Settings wait for an outstanding language write');
 release();
 await Promise.all([switching,toggling,saving]);
 check(writes.length===3&&writes.every(p=>p.language===other)&&writes.slice(1).every(p=>p.reduce_motion===motion),
       'All queued writes keep the newly saved language and the selected motion preference');
 handlers['ui.save']=save;
 app.state.motion=motion;
 await app.changeLanguage(initial);
}

async function checkResultReads(app) {
  const prior = {...handlers};
  // Drive the production debounce without relying on timers or the host clock.
  const timers = new Map(), queries = [];
  const schedule = env.setTimeout, cancel = env.clearTimeout;
  try {
    env.setTimeout = (fn, delay) => { timers.set(fn, delay); return fn };
    env.clearTimeout = id => timers.delete(id);
    const filterState = {runId:'one', tableFile:'one', tableOffset:100,
      module:'dnp-call|DNP', entry:0, curves:[], table:{appliedQuery:''},
      overview:{modules:[{module:'dnp-call',marker:'DNP',entries:[{file_id:'one'}]}]}};
    const filter = env.NewPatResultSession({
      state: filterState, render() {}, dialogOpen:()=>false,
      rpc: async (method, params) => { queries.push([method, params.query, params.offset]); return {} },
    });
    for (const q of ['a','ab','abc']) filter.searchTable(q, assert.fail);
    await filter.loadTable(100);
    check(!queries.length && filter.selection().offset === 0,
          'An old Next button cannot apply a new search to the second page');
    assert.deepEqual([...timers.values()], [150]);
    const [last] = timers.keys();
    timers.delete(last);
    await last();
    filter.searchTable('pending', assert.fail);
    await filter.searchTable('', assert.fail);
    assert.deepEqual(queries, [['runs.table','abc',0], ['runs.table','',0]]);
    await filter.loadTable(100);
    check(filter.selection().offset === 100, 'Paging resumes once the cleared filter is displayed');
    filter.searchTable('153', assert.fail);
    await filter.loadEntry(filter.selection(), true);
    assert.deepEqual(queries.slice(2), [['runs.table','',100], ['runs.table','153',0]]);
    check(!timers.size && filterState.table.appliedQuery === '153' && filter.selection().offset === 0,
          'A translated refresh during a pending search loads its first page exactly once');
    filter.searchTable('other', assert.fail);
    filter.clearEntry();
    check(timers.size === 0, 'Search coalesces typing, clears immediately and never runs after leaving a table');
  } finally { env.setTimeout = schedule; env.clearTimeout = cancel }
  const {state} = app;
  const dialog = () => element('modal-root').innerHTML;
  const open = id => app.action('open-file', {id});
  const close = () => app.action('close-modal', {});
  const pause = method => {
    let finish, fail;
    const original = handlers[method];
    handlers[method] = params => new Promise((resolve, reject) => {
      handlers[method] = original;
      finish = () => resolve(original(params));
      fail = () => reject(new Error('Superseded request'));
    });
    return {finish: () => finish(), fail: () => fail()};
  };
  handlers['runs.get'] = () => run;
  handlers['runs.files'] = () => files;
  const selected = {...overview.modules[0].entries[0], step_id: 'sample-A'};
  const other = {...selected, step_id: 'sample-B', sample_id: 'B', label: 'B', file_id: 'sites'};
  const snapshot = entries => ({...overview, modules: [{...overview.modules[0], entries}]});
  handlers['runs.overview'] = () => snapshot([selected]);
  await app.loadRun('run-1');
  await app.action('result-module', {module: 'snp-call|SNP'});
  state.tableSearch = '0/1';
  await app.loadTable();
  handlers['runs.overview'] = () => snapshot([other, selected]);
  await app.refreshOpenedRun();
  check(state.entry === 1 && state.tableFile === 'calling' && state.table.matched === 1 &&
        state.table.rows[0].GT === '0/1', 'A newly completed sample cannot displace the selected filtered genotype table');

  handlers['runs.overview'] = () => snapshot([selected, other]);
  await app.changeLanguage('en');
  check(state.entry === 0 && state.tableFile === 'calling' && state.tableSearch === '0/1' &&
        state.table.matched === 1, 'Changing language follows the selected sample across a reordered overview');
  handlers['runs.overview'] = () => snapshot([other, selected]);
  const delayed = pause('runs.table');
  const refresh = app.refreshOpenedRun();
  await tick();
  check(state.table?.matched === 1, 'An active search stays usable while refreshing the same sample');
  state.tableSearch = '';
  await app.loadTable();
  delayed.finish();
  await refresh;
  check(state.tableSearch === '' && state.table.matched > 1,
        'A background refresh cannot undo a more recent search');
  const delayedLanguage = pause('runs.overview');
  const language = app.changeLanguage('it');
  await tick();
  await app.action('result-module', {module: ''});
  delayedLanguage.finish();
  await language;
  check(state.module === null && !state.table, 'Changing language does not undo a later return to the overview');
  handlers['runs.overview'] = () => snapshot([selected, other]);
  await app.refreshOpenedRun();
  await app.action('result-module', {module: 'snp-call|SNP'});
  handlers['runs.overview'] = () => snapshot([other]);
  await app.refreshOpenedRun();
  check(!state.module && !state.table && !state.tableFile && !state.curves.length,
        'If a selected sample disappears, return to the overview without presenting another sample');

  const family = {...overview.modules[1].entries[0], step_id: 'prenatal', family_id: 'same', curve_file_ids: ['prenatal']};
  handlers['runs.curve'] = params => params.file_id === 'prenatal' ? prenatal : prior['runs.curve'](params);
  const another = {...family, step_id: 'elsewhere', site_file_id: 'calling', curve_file_ids: []};
  const familySnapshot = entries => ({...overview, modules: [{...overview.modules[1], entries}]});
  handlers['runs.overview'] = () => familySnapshot([family]);
  await app.loadRun('run-1');
  await app.action('result-module', {module: 'cpi|DNP'});
  const delayedCurve = pause('runs.curve');
  const previousCurve = state.curves[0];
  const translate = app.changeLanguage('en');
  await tick();
  check(previousCurve && state.curves[0] === previousCurve && element('main').innerHTML.includes('interactive-curve'),
        'The current chart remains available until the translated result and curves can appear together');
  delayedCurve.finish();
  await translate;
  state.curveModes.prenatal = 'separate';
  const updated = {...family, row_number: 1, site_file_id: 'calling', curve_file_ids: []};
  handlers['runs.overview'] = () => familySnapshot([another, updated]);
  await app.refreshOpenedRun();
  check(state.entry === 1 && state.table.file.id === 'calling' && !state.curves.length,
        'Repeated family IDs use their own step and refresh both table and curves');
  handlers['runs.overview'] = () => familySnapshot([family, {...family, row_number: 3}]);
  await app.refreshOpenedRun();
  check(state.module === null && !state.table, 'Ambiguous family matches never select an arbitrary row');

  handlers['runs.overview'] = () => overview;
  await app.loadRun('run-1');
  await app.action('result-module', {module: 'snp-call|SNP'});
  let wait = pause('runs.table');
  const older = open('calling');
  await tick();
  await open('sites');
  wait.finish();
  await older;
  check(state.modalTable?.file.id === 'sites', 'A slow preview cannot replace the last requested file');
  wait = pause('runs.table');
  const next = app.action('modal-table-page', {offset: '100'});
  await tick();
  await close();
  wait.finish();
  await next;
  check(!dialog() && !state.modalTable, 'Closing a table while paging prevents reopening it');
  await open('calling');
  wait = pause('runs.table');
  const detail = app.action('row-details', {file: 'calling', row: '1'});
  await tick();
  await close();
  wait.finish();
  await detail;
  check(!dialog(), 'An outstanding row detail cannot reopen a closed dialog');
  wait = pause('files.url');
  const pdf = open('plot');
  await tick();
  await open('sites');
  wait.finish();
  await pdf;
  check(state.modalTable?.file.id === 'sites' && !dialog().includes('pdf-preview'),
        'A late PDF cannot replace a more recent table');
  await close();

  wait = pause('runs.table');
  const staleSearch = app.loadTable();
  await tick();
  state.tableSearch = 'changed before the next request';
  const before = state.table;
  wait.finish();
  await staleSearch;
  check(state.table === before, 'A response cannot overwrite a query still in the debounce interval');
  wait = pause('runs.table');
  const failed = app.loadTable();
  await tick();
  await app.action('result-module', {module: 'cpin|DNP'});
  wait.fail();
  await failed;
  check(state.table.file.id === 'sites', 'A superseded failed table cannot report an error for the new selection');
  wait = pause('runs.table');
  const current = app.loadTable();
  await tick();
  wait.fail();
  await assert.rejects(current, /Superseded request/);
  const token = 'a'.repeat(64), start = requests.length;
  handlers['runs.get'] = () => ({...run, run_token:token});
  await app.action('open-run', {id:run.id, token});
  await app.action('result-module', {module:'snp-call|SNP'});
  await app.action('export-file', {id:'calling'});
  await app.action('export-run', {});
  await app.refreshOpenedRun();
  const linked = requests.slice(start).filter(r => r.params.run_id);
  check(linked.filter(r => r.method === 'runs.open').length === 2 &&
        !linked.some(r => ['runs.get', 'runs.overview', 'runs.files'].includes(r.method)),
        'Opening and refreshing each request one coherent archive view');
  check(linked.length >= 5 && linked.every(r => r.params.run_token === token),
        'The archive row, detail, table, exports and refresh share one experiment selection');
  const savedFetch = env.fetch;
  try {
    env.fetch = async (url, options) => JSON.parse(options.body).method === 'runs.table'
      ? {ok:false, json:async () => ({error:{code:'archive_changed'}})}
      : savedFetch(url, options);
    await app.loadTable();
    await tick();
    check(state.view === 'archive' && !state.run && !state.table && !state.overview && !state.files.length,
          'A stale table request closes the previous experiment instead of displaying a namesake');
    const missing = {id:'imported-'+'a'.repeat(32), token:''};
    await app.action('remove-run', missing);
    check(dialog().includes('confirm-remove-run'), 'Offer to forget a missing import');
    const beforeRefresh = requests.length;
    env.fetch = async (url, options) => JSON.parse(options.body).method === 'runs.remove'
      ? {ok:false, json:async () => ({error:{code:'archive_changed'}})}
      : savedFetch(url, options);
    await assert.rejects(app.action('confirm-remove-run', missing), {code:'archive_changed'});
    await tick();
    check(!dialog() && requests.slice(beforeRefresh).some(r => r.method === 'runs.list'),
          'A returned import closes its stale dismissal dialog and refreshes the archive');
  } finally {env.fetch = savedFetch}
  Object.assign(handlers, prior);
  await app.navigate('home');
  await app.changeLanguage('it');
}

(async()=>{
 await tick();await tick();const app=env.NewPatApp;
 const initialTransport=env.fetch;
 for(const [language,code,expected] of [
  ['en','update_confirmation','Confirm installation of the verified update.'],
  ['it','pdf_incomplete','Il PDF è incompleto. Ripetere l’esportazione.'],
  ['en','pdf_incomplete','The PDF is incomplete. Export it again.'],
  ['it','resources_expired','Ripetere l’anteprima delle risorse prima di applicare la modifica.'],
  ['en','scientific.cpi_bounds','The lower log₁₀(CPI) threshold must be below the upper threshold.'],
  ['en','execution.execution_mode','Select automatic or serial execution mode.'],
  ['en','execution.performance_diagnostics','Enable or disable performance diagnostics.'],
  ['en','execution.input_hashes','Select automatic or full input verification.'],
  ['en','preferences_conflict','Another session changed the same setting. Changes were not saved. Reopen NewPat and retry with the updated values.'],
  ['it','preferences_conflict','Un’altra sessione ha modificato la stessa impostazione. Modifiche non salvate. Riapri NewPat e riprova con i valori aggiornati.'],
  ['en','preferences_locked','Another session is saving settings. Try again shortly.'],
  ['en','diagnostics_zip','Save the diagnostics in a .zip archive.'],
  ['en','maintenance_busy','Wait for the analysis to finish before performing maintenance.'],
  ['en','reuse_missing','The previous configuration is missing file locations. Start a new experiment.'],
  ['it','unknown_vendor_error','verbatim tool output']
 ]){
  env.NewPatI18n.setLanguage(language);
  env.fetch=async()=>({ok:true,json:async()=>({error:{code,message:'verbatim tool output'}})});
  await assert.rejects(env.newpatRpc('updates.install'),error=>error.message===expected);
 }
 for(const [field,label,min,max] of [
  ['cpus','cpuLimit','0.000000001',boot.execution_maxima.cpus],
  ['memory_mb','memoryLimit',boot.execution_minima.memory_mb,boot.execution_maxima.memory_mb],
  ['max_workers','maxWorkers',1,boot.execution_maxima.workers],
  ['dnp_r_workers','dnpRWorkers',1,boot.execution_maxima.workers],
  ['dnp_pileup_workers','dnpPileupWorkers',1,boot.execution_maxima.workers],
  ['pids_limit','processLimit',16,1048576],['dnp_block_mib','blockSize',1,4096],['dnp_block_loci','blockLoci',1,1000000],
 ]){
  env.fetch=async()=>({ok:true,json:async()=>({error:{code:'execution.'+field,message:'original diagnostic'}})});
  for(const language of ['it','en']){
   env.NewPatI18n.setLanguage(language);
   const phrase=field==='cpus'?(language==='en'?'a number':'un numero'):(language==='en'?'an integer':'un intero');
   const range=language==='en'?min+' and '+max:min+' e '+max;
   await assert.rejects(env.newpatRpc('plan.preview'),error=>error.localized&&
     error.message.includes(env.NewPatI18n.t(label))&&error.message.includes(phrase)&&error.message.includes(range));
  }
 }
 const inputName='cpi $& <file>.tsv';
 for(const [language,code,expected] of [
  ['en','input_changed','The file “'+inputName+'” has changed.'],
  ['it','input_unavailable','Il file «'+inputName+'» non è disponibile.']
 ]){
  env.NewPatI18n.setLanguage(language);
  env.fetch=async()=>({ok:true,json:async()=>({error:{code,filename:inputName,message:'original diagnostic'}})});
  await assert.rejects(env.newpatRpc('analysis.start'),error=>error.message.startsWith(expected));
 }
 env.NewPatI18n.setLanguage('it');env.fetch=initialTransport;
 const recent=app.state.recentRuns;
 const emptyActivity=app.renderActivity();
 check(emptyActivity.includes('Nessuna analisi avviata in questa sessione')&&emptyActivity.includes('data-view="archive"'),'Empty Activity identifies its session and opens the archive');
 for(const [status,reason,label] of [
  ['unknown','checking','Verifica in corso'],['unknown','unavailable','Da verificare'],
  ['running','external_active','In esecuzione fuori da questa sessione'],
 ]){
  app.state.recentRuns=[{...run,status,status_reason:reason}];app.render();
  check(element('main').innerHTML.includes(label),'Overview labels observed run status: '+reason);
 }

 for(const entries of [recent,[]]){
  app.state.recentRuns=entries;app.render();
  check((element('main').innerHTML.match(/data-view="new"/g)||[]).length===1,'Populated and empty overview have one primary creation action');
 }
 app.state.recentRuns=recent;app.render();
 check(app.state.boot.version==='0.9.0','Bootstrap uses actual version');check(element('main').innerHTML.includes('Famiglia α &lt;test&gt;'),'Archive name HTML escaped');check(app.state.draft.samples.length===0,'No embedded demonstration samples');
 for(const view of ['home','new','activity','archive','catalog','settings','environment','igv']){await app.navigate(view);check(element('main').innerHTML.length>300,'Render '+view)}
 await app.navigate('settings');
 await checkUiWrites(app);
 await app.navigate('environment');
 const priorEnvironment=app.state.environment,priorResourceLanguage=env.NewPatI18n.language;
 const originalCheck=handlers['environment.check'];
 handlers['environment.check']=()=>({status:'passed',runtime_checked:true,logs:['first success']});
 await app.action('check-environment',{});
 check(element('main').innerHTML.includes('first success'),'A completed runtime check exposes its own log');
 let finishCheck;
 const pendingCheck=new Promise(resolve=>{finishCheck=resolve});
 handlers['environment.check']=()=>pendingCheck;
 const checking=app.action('check-environment',{});
 await tick();
 check(!element('main').innerHTML.includes('first success'),'A retry immediately clears the previous success');
 const beforeRepeat=requests.length;
 await app.action('check-environment',{});
 check(requests.length===beforeRepeat,'Only one environment check can run at a time');
 finishCheck({status:'passed',runtime_checked:false,logs:['no validation']});
 await checking;
 check(element('main').innerHTML.includes('role="alert"'),'A partial reply cannot confirm the runtime');
 for(const [code,it,en] of [
  ['runtime_unavailable','ambiente di analisi non è disponibile','analysis environment is unavailable'],
  ['runtime_timeout','superato il tempo previsto','timed out'],
  ['runtime_check_failed','Verifica dell’ambiente non riuscita','Environment check failed']
 ]){
  env.fetch=async()=>({ok:true,json:async()=>({error:{code,message:'engine <check> & output'}})});
  await app.action('check-environment',{});
  for(const [language,label] of [['it',it],['en',en]]){
   env.NewPatI18n.setLanguage(language);app.render();
   const html=element('main').innerHTML;
   check(html.includes('role="alert"')&&html.includes(label)&&html.includes('engine &lt;check&gt; &amp; output'),
         'Persistent environment guidance and escaped diagnostic for '+code+' '+language);
  }
 }
 env.fetch=initialTransport;
 handlers['environment.check']=()=>({status:'passed',runtime_checked:true,logs:['recovered']});
 await app.action('check-environment',{});
 check(element('main').innerHTML.includes('recovered')&&!element('main').innerHTML.includes('role="alert"'),
       'A successful retry clears the previous runtime error');
 handlers['environment.check']=originalCheck;
 env.NewPatI18n.setLanguage(priorResourceLanguage);
 const priorResourceWrites=requests.filter(r=>r.method==='resources.apply').length;
 for(const [backend,language,label] of [['wsl','it','Allocazione suggerita per la VM'],['lima','en','Suggested VM allocation']]){
  env.NewPatI18n.setLanguage(language);
  app.state.environment={...priorEnvironment,backend,suggested:{cpus:2,memory_mib:768}};app.render();
  const html=element('main').innerHTML;
  check(html.includes(`<tr><td>${label}</td><td>2</td><td>768</td></tr>`),'Environment displays the complete VM suggestion as read-only values');
  check(/id="runtime-memory"[^>]*value="8192"/.test(html)&&/id="runtime-cpus"[^>]*value="4"/.test(html),'Suggested VM settings leave the editable saved values intact');
 }
 for(const [backend,suggested] of [['native',{cpus:2,memory_mib:768}],['lima',{cpus:2,memory_mib:null}]]){
  app.state.environment={...priorEnvironment,backend,suggested};app.render();
  check(!element('main').innerHTML.includes('Suggested VM allocation'),'No VM suggestion is presented for a native runtime or an unavailable allocation');
 }
 check(requests.filter(r=>r.method==='resources.apply').length===priorResourceWrites,'Displaying the VM suggestion does not apply resource changes');
 env.NewPatI18n.setLanguage(priorResourceLanguage);app.state.environment=priorEnvironment;app.render();
 check(/id="defaults-resource-mode"/.test(element('main').innerHTML)&&/id="defaults-memory_mb"[^>]+value="8192" readonly/.test(element('main').innerHTML),'Environment exposes the effective profile editor');
 await app.navigate('settings');
 const resourceMarkup=()=>element('main').innerHTML;
 const resourceMode=value=>app.onValue({dataset:{resourceMode:'defaults'},type:'select-one',value});
 const setLimit=(key,value)=>app.onValue({dataset:{execution:key+'|defaults'},type:'number',value});
 check(/id="defaults-cpus"[^>]+value="4" readonly/.test(resourceMarkup())&&/id="defaults-memory_mb"[^>]+value="8192" readonly/.test(resourceMarkup()),'Automatic shows the actual guest ceilings read-only');
 check(/id="defaults-dnp_r_workers"[^>]+value="" readonly/.test(resourceMarkup()),'Per-phase planning waits for the actual inputs');
 resourceMode('manual');
 check(app.state.preferences.execution.max_workers===4&&app.state.preferences.execution.memory_mb===8192,'Manual starts from effective automatic resources');
 for(const [key,limit] of Object.entries({cpus:boot.execution_maxima.cpus,memory_mb:boot.execution_maxima.memory_mb,
     max_workers:boot.execution_maxima.workers,dnp_r_workers:boot.execution_maxima.workers,dnp_pileup_workers:boot.execution_maxima.workers})){
  check(new RegExp(`id="defaults-${key}"[^>]+max="${limit}"`).test(resourceMarkup()),'Manual editor uses backend limit for '+key);
  setLimit(key,String(limit));
  check(app.state.preferences.execution[key]===limit,'Maximum survives numeric input for '+key);
 }
 setLimit('cpus','1e500');
 check(JSON.parse(JSON.stringify(app.state.preferences.execution)).cpus==='1e500','Out-of-range input cannot serialize to automatic');
 app.onValue({dataset:{execution:'cpus|defaults'},type:'number',value:'',validity:{badInput:true}});
 check(app.state.preferences.execution.cpus==='','A browser number error stays distinguishable from clearing the field');
 setLimit('cpus','4');setLimit('memory_mb','8192');setLimit('max_workers','4');
 setLimit('dnp_pileup_workers','1');setLimit('dnp_r_workers','2');
 check(app.state.preferences.execution.dnp_pileup_workers===1&&app.state.preferences.execution.dnp_r_workers===2,'Two independent DNP phase ceilings');
 setLimit('dnp_block_loci','');
 check(app.state.preferences.execution.dnp_block_loci===64,'Clearing a required block field restores the execution default');
 resourceMode('auto');
 check(app.state.preferences.execution.dnp_pileup_workers===null&&app.state.preferences.execution.dnp_r_workers===null&&app.state.preferences.execution.cpus===null,'Automatic clears explicit caps for the next run');
 await checkBamIndexes(app);
 await checkInputTransitions(app);
 await checkSampleAssignments(app);
 await checkVerifiedSteps(app);
 await checkBundledPanels(app);
 await checkFrequencyReview(app);
 await app.action('new-experiment',{});
 app.state.draft.name='Maternal';
 const fetal=()=>app.state.draft.fetal_sex;
 const chooseSex=checked=>app.onValue({type:'checkbox',checked,dataset:{fetalOption:'true'}});
 const setRole=(role,path)=>app.onValue({type:'select-one',value:path,dataset:{fetalRole:role}});
 app.onValue({type:'select-one',value:'tables',dataset:{field:'source'}});
 app.state.draft.samples=[
  {kind:'dnp-table',id:'Mother',path:'/counts/dnp.txt'},
  {kind:'snp-table',id:'Mother',path:'/counts/y.txt'}
 ];
 await app.action('step',{index:1});chooseSex(true);
 app.onValue({value:'Mother',dataset:{fetalId:'true'}});
 check(fetal().source==='sample-tables'&&app.renderNew().includes('data-fetal-role="dnp"')&&!app.renderNew().includes('data-fetal-role="x"'),
       'Maternal counts default to roles for one DNP table and one Y SNP table');
 setRole('dnp','/counts/dnp.txt');setRole('y','/counts/y.txt');
 await app.action('step',{index:2});
 check(app.state.step===2&&app.submittedDraft().fetal_sex.dnp==='/counts/dnp.txt','The two registered maternal tables pass validation');
 await app.action('step',{index:1});
 app.onValue({type:'select-one',value:'separate',dataset:{fetalLayout:'true'}});
 check(fetal().id==='Mother'&&fetal().y==='/counts/y.txt'&&!Object.hasOwn(fetal(),'dnp')&&app.renderNew().includes('data-fetal-role="autosomes"')&&app.renderNew().includes('data-fetal-role="x"'),
       'Switching to separate DNP files preserves the maternal ID and Y assignment');
 await app.action('step',{index:2});
 check(app.state.step===1&&app.state.error,'Split mode requires two different registered DNP tables');
 app.onValue({type:'select-one',value:'combined',dataset:{fetalLayout:'true'}});
 check(fetal().y==='/counts/y.txt'&&!Object.hasOwn(fetal(),'x')&&!Object.hasOwn(fetal(),'autosomes'),
       'Switching back keeps Y and removes the unused split-table roles');
 app.state.draft.branches.DNP=['cpi'];
 app.onValue({type:'select-one',value:'regional',dataset:{fetalLayout:'true'}});
 setRole('autosomes','/counts/dnp.txt');
 await app.action('step',{index:2});
 check(app.state.step===1&&app.state.error.includes('X')&&app.renderNew().includes('data-action="skip-fetal"'),
       'A missing imported X table is identified without blocking the independent CPI');
 const draftBeforeSwitch=JSON.stringify(app.state.draft),initialWizardLanguage=env.NewPatI18n.language;
 for(const language of ['en','it']){
  await app.changeLanguage(language);
  check(app.state.error.startsWith(env.NewPatI18n.t('fetalRegionalPanels'))&&app.state.error.includes('X')&&
        JSON.stringify(app.state.draft)===draftBeforeSwitch,'The missing region follows the language without changing selections in '+language);
 }
 await app.changeLanguage(initialWizardLanguage);
 await app.action('skip-fetal',{});
 const withoutFetal=app.submittedDraft();
 check(!withoutFetal.fetal_sex&&withoutFetal.branches.DNP.includes('cpi')&&withoutFetal.samples.length===1&&
       withoutFetal.samples[0].path==='/counts/dnp.txt','Skipping the incomplete module leaves regional Y out of downstream tables');
 for(const lang of ['it','en'])for(const action of ['uncheck','skip','rename','switch']){
  env.NewPatI18n.setLanguage(lang);
  await app.action('new-experiment',{});
  await selectSource(app,'tables');
  const draft=app.state.draft;
  draft.name='External';
  draft.samples=['a','x','y','other'].map((key,i)=>({kind:i<2?'dnp-table':'snp-table',
   id:i<3?'Plasma':'Other',path:'/qa/'+key+'.tsv'}));
  draft.branches.SNP=['contamination'];
  await app.action('step',{index:1});chooseSex(true);
  app.onValue({value:'Plasma',dataset:{fetalId:'true'}});
  app.onValue({value:'regional',dataset:{fetalLayout:'true'}});
  setRole('autosomes','/qa/a.tsv');setRole('x','/qa/x.tsv');setRole('y','/qa/y.tsv');
  if(action==='rename')app.onValue({value:'OtherID',dataset:{sample:'2'}});
  if(action==='switch')app.onValue({value:'Other',dataset:{fetalId:'true'}});
  if(action==='skip'){
   await app.action('remove-sample',{index:1});
   await app.action('skip-fetal',{});
  }else chooseSex(false);
  const snpInputs=()=>app.submittedDraft().samples.filter(s=>s.kind==='snp-table').map(s=>s.path);
  const context=lang+' '+action;
  check(!draft.fetal_sex&&snpInputs().join()==='/qa/other.tsv','Contamination keeps only Other '+context);
  const index=draft.samples.findIndex(s=>s.path==='/qa/y.tsv');
  check(draft.samples[index].fetal_only,'Y remains available for explicit reassignment '+context);
  app.onValue({type:'checkbox',checked:true,dataset:{shareFetalTable:String(index)}});
  check(snpInputs().join()==='/qa/y.tsv,/qa/other.tsv','Reassignment requires explicit sharing '+context);
 }
 env.NewPatI18n.setLanguage(initialWizardLanguage);
 await app.action('new-experiment',{});
 app.state.draft.name='Maternal BAM';
 app.state.draft.samples=[{id:'Plasma',kind:'bam',path:'/mother.bam'}];
 await app.action('step',{index:1});chooseSex(true);
 check(fetal().source==='bam'&&fetal().id==='Plasma'&&app.state.draft.caller==='dnp','Selecting fetal sex preserves the autosomal caller');
 check(!app.renderNew().includes('data-key="fetal.y"')&&app.renderNew().includes('fetal-maternal-bam')&&app.renderNew().includes('data-key="fetal-panel.y.path"'),'BAM mode presents the maternal input and panel controls without count table uploads');
 await app.action('step',{index:2});check(app.state.step===1&&app.state.error,'Missing panels block the BAM route');
 app.state.draft.resources={DNP:{panel:'/autosomes.tsv'},SNP:{}};
 fetal().panels.x.path='/X.tsv';fetal().panels.y.path='/Y.tsv';
 app.onValue({value:'snp',dataset:{draft:'caller'}});
 check(fetal().panels.autosomes==='SNP'&&fetal().panels.x.marker==='SNP'&&!fetal().panels.x.path&&fetal().panels.y.path==='/Y.tsv',
       'Changing the autosomal marker updates X, clears the incompatible panel and preserves Y');
 fetal().panels.x.path='/X-SNP.tsv';
 app.state.draft.resources.SNP.panel='/autosomal-snps.tsv';
 await app.action('step',{index:2});check(app.state.step===2&&app.submittedDraft().samples.length===1,'A configured BAM route advances without imported tables');
 await app.action('step',{index:0});chooseSex(false);
 app.state.draft.samples.push({id:'Father',kind:'bam',path:'/father.bam'});
 await app.action('step',{index:1});chooseSex(true);
 check(!fetal().id,'Two BAMs require an explicit maternal assignment');
 await app.action('step',{index:2});check(app.state.step===1&&app.state.error,'Missing maternal assignment blocks the BAM route');
 app.onValue({value:'Plasma',dataset:{fetalId:'true'}});
 for(const name of ['', 'P','Plasma','Plasma2']){
  app.onValue({value:name,dataset:{sample:'1'}});
  check(fetal().id==='Plasma','A temporary ID collision cannot move the maternal selection');
 }
 app.onValue({value:'Father',dataset:{sample:'1'}});
 app.onValue({value:'Maternal',dataset:{sample:'0'}});
 check(fetal().id==='Maternal','Renaming the selected BAM preserves the maternal assignment');
 app.onValue({value:'Maternal',dataset:{sample:'1'}});
 await app.action('remove-sample',{index:0});
 check(!fetal().id,'Removing the selected BAM never assigns a different sample as maternal');
 app.onValue({value:'',dataset:{sample:'0'}});
 app.onValue({value:'Father',dataset:{sample:'0'}});
 check(!fetal().id,'An empty field cannot adopt an unassigned maternal role');
 app.onValue({type:'select-one',value:'mixed',dataset:{field:'source'}});
 app.state.draft.samples.push({kind:'dnp-table',id:'Mother',path:'/counts/dnp.txt'},
                              {kind:'snp-table',id:'Mother',path:'/counts/y.txt'});
 await app.action('step',{index:1});
 app.onValue({value:'tables',dataset:{fetalSource:'true'}});
 check(fetal().source==='sample-tables'&&app.renderNew().includes('data-fetal-role="y"'),
       'Mixed experiments can explicitly choose registered maternal tables');
 // Exercise both archived regional tables and BAM panels, including homogeneous sets.
 const savedReuse=handlers['run.reuse'],savedProfiles=app.state.baseline.parameter_profiles;
 const thresholds=['a_threshold','b_female_max','b_male_min','c_female_max','c_male_min'];
 const fractions=['min_dnp_fraction_percent','min_snp_fraction_percent'];
 const filters=[...fractions,'min_autosomal_sites','min_x_sites','min_y_sites','max_other_fraction','maternal_hom_threshold','include_zero_coverage_y','min_fetal_reads','min_fetal_percent'];
 const fetalValue=key=>app.state.draft.scientific_settings['fetal-sex'][key];
 const setFetalValue=(key,value)=>app.onValue({type:'number',dataset:{parameter:'fetal-sex|'+key+'|draft'},value});
 const controls=html=>new Map([...html.matchAll(/<input [^>]*data-parameter="fetal-sex\|([^|]+)\|draft"[^>]*>/g)]
  .map(match=>[match[1],match[0]]));
 app.state.baseline.parameter_profiles={study:{scientific_settings:{'fetal-sex':{b_female_max:0.07}},execution:{}}};
 for(const [language,label] of [['it','Marcatori'],['en','Markers']]){
  env.NewPatI18n.setLanguage(language);
  for(const a of ['DNP','SNP'])for(const x of ['DNP','SNP'])for(const y of ['DNP','SNP']){
   const types={autosomes:a,x,y},id='Mother',qualified=a===x&&y==='SNP';
   const paths={autosomes:'/a.tsv',x:'/x.tsv',y:'/y.tsv'};
   for(const tables of [true,false]){
    const context=[language,tables?'archive':'bam',a,x,y].join(' ');
    const rows=Object.entries(types).map(([role,marker])=>({id,path:paths[role],kind:marker.toLowerCase()+'-table',fetal_only:true}));
    handlers['run.reuse']=()=>({name:'Regional',caller:tables?'tables':a.toLowerCase(),
     samples:tables?rows.reverse():[{kind:'bam',id,path:'/maternal.bam'}],
     resources:{[a]:{panel:paths.autosomes}},
     fetal_sex:tables?{id,source:'sample-tables',regional:true,...paths}:
      {id,source:'bam',panels:{autosomes:a,x:{marker:x,path:paths.x},y:{marker:y,path:paths.y}}}});
    await useArchiveDraft(app,'reuse-run',{id:'regional'});
    if(tables&&qualified){
     app.state.draft.calling_source={run_id:'maternal',module:'fetal-sex'};
     const shareControls=()=>[...app.renderNew().matchAll(/data-share-fetal-table="(\d+)"/g)].map(m=>m[1]);
     check(shareControls().join(',')==='2','Only the archived autosomal table can be shared '+context);
     app.onValue({type:'checkbox',checked:true,dataset:{shareFetalTable:'2'}});
     check(app.state.draft.samples.every(row=>row.fetal_only===(row.path!==paths.autosomes)),
           'Sharing the archived autosomal counts leaves X and Y reserved '+context);
     app.onValue({type:'checkbox',checked:false,dataset:{shareFetalTable:'2'}});
     const original=fetal();
     delete app.state.draft.fetal_sex;
     check(!shareControls().length,'Removing fetal sex does not expose archived X or Y counts '+context);
     app.state.draft.fetal_sex=original;
     delete app.state.draft.calling_source;
    }
    await app.action('step',{index:2});
    if(!qualified){
     check(app.state.step===1&&app.state.error,'Reusing an unsupported combination requires a new selection '+context);
     if(!tables){
      check(app.renderNew().includes('data-action="skip-fetal"'),'An incomplete panel can be skipped '+context);
      await app.action('skip-fetal',{});
      check(!fetal()&&app.state.draft.samples.length===1,'Skipping fetal sex retains the BAM '+context);
     }
     continue;
    }
    app.state.profileChoice='study';await app.action('apply-profile',{});
    const html=app.renderNew(),inputs=controls(html);
    check(app.state.step===2&&inputs.size===thresholds.length+filters.length&&fetalValue('b_female_max')===0.07,'All filters and profile values survive reopening '+context);
    check(thresholds.every(key=>!inputs.get(key).includes('disabled')),'Both supported combinations can edit thresholds '+context);
    check(filters.every(key=>!inputs.get(key).includes('disabled')),'All effective filters stay editable '+context);
    check(fetalValue('min_autosomal_sites')===30&&fetalValue('min_x_sites')===10&&fetalValue('min_y_sites')===10,
          'The minimum counts default to 30/10/10 '+context);
    check(fetalValue(fractions[0])===0.5&&fetalValue(fractions[1])===2&&
          fractions.every(key=>['min="0"','max="100"','step="any"'].every(attr=>inputs.get(key).includes(attr))),
          'Autosomal fetal fraction thresholds are percentages from 0 to 100 '+context);
    check(html.includes(language==='it'?'0,5%':'0.5%')&&html.includes('2%'),
          'The two thresholds explain percentage units '+context);
    setFetalValue(fractions[0],'0.75');setFetalValue(fractions[1],'2.25');
    const changed=app.submittedDraft().scientific_settings['fetal-sex'];
    check(changed[fractions[0]]===0.75&&changed[fractions[1]]===2.25&&changed.a_threshold===0.5&&changed.min_fetal_percent===null,
          'Both thresholds are independent of regional ratios and individual site filters '+context);
    await app.action('reset-param',{scope:'draft',module:'fetal-sex',key:fractions[0]});
    check(fetalValue(fractions[0])===0.5&&fetalValue(fractions[1])===2.25,
          'The DNP threshold can be reset independently '+context);
    await app.action('step',{index:3});
    const expected=[...new Set([a,x,y])].join(' / ');
    const previousPreview=app.state.preview;
    app.state.preview={steps:[
     {workflow:'fetal-sex',parameters:{scientific_settings:{min_fetal_reads:null,min_fetal_percent:2.5}}},
     {workflow:'cpi',parameters:{scientific_settings:{min_fetal_reads:2,min_fetal_percent:null}}}
    ]};
    const filterReview=app.renderNew();
    const readLabel=env.NewPatI18n.field('min_fetal_reads'),percentLabel=env.NewPatI18n.field('min_fetal_percent');
    const off=env.NewPatI18n.t('disabled');
    check(filterReview.includes(readLabel+' · '+off+' / '+percentLabel+' · '+(language==='it'?'2,5%':'2.5%'))&&
          filterReview.includes(readLabel+' · 2 / '+percentLabel+' · '+off),'Verified plan exposes each active fetal filter '+context);
    app.state.preview=previousPreview;
    const countsOnly=language==='it'?'senza classificazione del sesso fetale':'without classifying fetal sex';
    check(!app.renderNew().includes(countsOnly),'Review describes the available result '+context);
    check(app.renderNew().split('<dt>'+label+'</dt><dd>'+expected+'</dd>').length===3,
          'Both summaries list only the actual marker types '+context);
   }
  }
 }
 // The last BAM is all-SNP. Returning to the classified combination preserves the selected profile.
 await app.action('step',{index:1});
 app.onValue({value:'dnp',dataset:{draft:'caller'}});
 app.onValue({value:'DNP',dataset:{fetalMarker:'x'}});
 app.state.draft.resources.DNP.panel='/a-dnp.tsv';fetal().panels.x.path='/x-dnp.tsv';
 await app.action('step',{index:2});
 check(!controls(app.renderNew()).get('b_female_max').includes('disabled')&&fetalValue('b_female_max')===0.07,
       'Returning to DNP/DNP/SNP restores the profile threshold');
 setFetalValue('b_female_max','0.06');
 check(fetalValue('b_female_max')===0.06&&app.state.baseline.parameter_profiles.study.scientific_settings['fetal-sex'].b_female_max===0.07,
       'Editing a restored threshold does not change the stored profile');
 setFetalValue('b_female_max','3');
 setFetalValue('a_threshold','');
 setFetalValue('max_other_fraction','0.05');
 await app.action('step',{index:1});
 app.onValue({value:'DNP',dataset:{fetalMarker:'y'}});
 check(fetal().panels.y.marker==='SNP'&&!app.renderNew().includes('data-fetal-marker="y"'),
       'A stale event cannot select DNP on Y');
 app.onValue({value:'both',dataset:{draft:'caller'}});
 app.onValue({value:'SNP',dataset:{fetalMarker:'autosomes'}});
 check(fetal().panels.x.marker==='SNP'&&!fetal().panels.x.path,'Both callers allow switching to all-SNP');
 fetal().panels.x.path='/X-SNP.tsv';
 await app.action('step',{index:2});
 const activeSettings=app.submittedDraft().scientific_settings['fetal-sex'];
 check(activeSettings.b_female_max===3&&activeSettings.a_threshold===null&&
       controls(app.renderNew()).get('a_threshold').includes('value=""'),
       'Unfinished edits return for correction and normal validation when classification is available again');
 await app.action('apply-profile',{});
 check(app.submittedDraft().scientific_settings['fetal-sex'].b_female_max===0.07,'Applying the profile clears pending edits');
 handlers['run.reuse']=savedReuse;app.state.baseline.parameter_profiles=savedProfiles;
 env.NewPatI18n.setLanguage('it');
 const savedResources=handlers['resources.get'];
 let finishResources;
 handlers['resources.get']=()=>new Promise(resolve=>{finishResources=resolve});
 const opening=app.action('new-experiment',{});
 await tick();
 const firstForm=element('main').innerHTML;
 app.onValue({dataset:{draft:'name'},type:'text',value:'Typing while CPU and RAM load'});
 finishResources(savedResources());await opening;
 check(app.state.draft.name==='Typing while CPU and RAM load'&&element('main').innerHTML===firstForm,
       'A delayed resource snapshot leaves the sample form in place while the user is typing');
 handlers['resources.get']=savedResources;
 await app.action('new-experiment',{});
 const pickBuild=(scope,value)=>app.onValue({dataset:{referenceBuild:scope},type:'select-one',value});
 const pickEntry=(scope,value)=>app.onValue({dataset:{referenceEntry:scope},type:'select-one',value});
 const reference=(build,label)=>({id:build+'-'+label,build,label,fasta:'/ref/'+label+'.fa',index:'/ref/'+label+'.fa.fai',index_sha256:'a'.repeat(64),naming:'chr',available:true});
 const hg19=reference('grch37','hg19'),hg38=reference('grch38','hg38'),b37=reference('grch37','b37');
 await app.navigate('new');app.state.draft.samples=[{kind:'bam',id:'test',path:'/samples/test.bam'}];
 check(app.renderNew().includes('GRCh37 / hg19')&&app.renderNew().includes('GRCh38 / hg38'),'New experiments offer both assemblies on a fresh install');
 await pickBuild('new','grch37');
 check(!app.state.draft.reference&&app.renderNew().includes('Scarica da UCSC hg19')&&!requests.some(r=>r.method==='references.download'),'Choosing an unavailable assembly offers a local FASTA or explicit download');
 handlers['references.register']=()=>({cancelled:true});await app.action('reference-register',{scope:'new',build:'grch37'});
 check(!app.state.draft.reference,'Cancelling the assembly picker preserves the empty selection');
 handlers['references.register']=()=>{referenceTestEntries.push(hg19);return {entry:hg19}};
 await app.action('reference-register',{scope:'new',build:'grch37'});
 check(app.submittedDraft().reference===hg19.fasta&&app.submittedDraft().reference_id===hg19.id,'A registered reference applies its file identity and actual FASTA to the experiment');
 await pickBuild('new','grch38');
 check(app.renderNew().includes('Scarica da UCSC hg38')&&app.renderNew().includes('data-action="reference-register"'),
       'GRCh38 offers both a local FASTA and the explicit hg38 download');
 handlers['references.download']=()=>transferTestState={status:'downloading',received_bytes:64,total_bytes:100};
 await app.action('reference-download',{scope:'new',build:'grch38'});
 check(app.renderNew().includes('data-action="reference-cancel"')&&requests.at(-1).params.build==='grch38','Explicit transfer has progress and cancellation for the correct assembly');
 handlers['references.download_cancel']=()=>transferTestState={status:'cancelled'};
 await app.action('reference-cancel',{scope:'new',build:'grch38'});
 check(!app.state.draft.reference&&!app.renderNew().includes('data-action="reference-cancel"'),'Cancelled transfer does not attach a partial reference');
 await app.action('reference-download',{scope:'new',build:'grch38'});
 handlers['references.download_cancel']=()=>transferTestState={status:'registering'};
 await app.action('reference-cancel',{scope:'new',build:'grch38'});
 check(app.renderNew().includes('Registrazione del riferimento')&&!app.renderNew().includes('data-action="reference-cancel"'),'Publication already started: show registration and retain original receiver');
 referenceTestEntries.push(hg38);transferTestState={status:'ready',entry:hg38};await app.poll();
 check(app.state.draft.reference===hg38.fasta&&app.state.draft.reference_id===hg38.id,'Completed explicit transfer applies to its still-current choice');
 referenceTestEntries.push(b37);await app.navigate('igv');await pickBuild('igv','grch37');
 check(!app.state.igv.reference.fasta&&app.renderIGV().includes(b37.fasta)&&app.renderIGV().includes(hg19.fasta),'Multiple FASTA variants for one assembly require choosing a concrete file');
 await pickEntry('igv',b37.id);await app.action('igv-load',{});
 check(requests.findLast(r=>r.method==='igv.prepare').params.reference.build==='grch37'&&app.state.igv.reference.index_sha256===b37.index_sha256&&app.state.igv.reference.fasta===b37.fasta,'IGV loads the chosen exact variant with assembly, file and index');
 handlers['references.register']=()=>({paths:dialogPaths});
 await pickBuild('igv','file');dialogPaths=['/manual.fa'];await app.action('choose-path',{key:'igv-reference.fasta',filter:'igv-reference'});
 check(!app.state.igv.reference.build&&!app.state.igv.reference.index_sha256&&app.state.igv.reference.fasta==='/manual.fa','A direct user file clears the previous registered build');
 await app.action('new-experiment',{});check(!app.state.draft.reference&&!app.state.draft.reference_id,'New experiments have no silently preselected file');
 app.state.draft.samples=[{kind:'bam',id:'test',path:'/samples/test.bam'}];
 const packedReference=reference('custom','genome.fa.gz');
 handlers['references.register']=()=>{referenceTestEntries.push(packedReference);return {entry:packedReference}};
 await app.action('choose-path',{key:'reference',filter:'reference'});
 check(app.submittedDraft().reference===packedReference.fasta&&app.submittedDraft().reference_id===packedReference.id,'Direct reference picker attaches prepared archive with its catalog identity');
 await pickBuild('new','file');
 let finishFirst,finishSecond;
 handlers['references.register']=()=>new Promise(resolve=>{finishFirst=resolve});
 const firstArchive=app.action('choose-path',{key:'reference',filter:'reference'});await tick();
 handlers['references.register']=()=>new Promise(resolve=>{finishSecond=resolve});
 const secondArchive=app.action('choose-path',{key:'reference',filter:'reference'});await tick();
 finishFirst({entry:packedReference});await firstArchive;
 check(!app.state.draft.reference,'Earlier archive import cannot override a newer pending selection');
 finishSecond({paths:['/second.fa']});await secondArchive;
 check(app.state.draft.reference==='/second.fa','Latest reference selection applies');

 await app.action('new-experiment',{});
 const expectedCounts=Object.values(settings.workflows).reduce((a,w)=>a+Object.keys(w.parameters).length,0);app.state.catalogModule='all';app.state.catalogType='parameters';await app.navigate('catalog');check((element('main').innerHTML.match(/class="parameter-row"/g)||[]).length===expectedCounts,'Every scientific parameter is accessible');check(!element('main').innerHTML.includes('<h3>other_fraction_max'),'No implementation key as parameter heading');app.state.catalogType='constants';app.render();check((element('main').innerHTML.match(/class="parameter-row"/g)||[]).length===Object.values(settings.workflows).reduce((n,w)=>n+Object.keys(w.constants).length,0),'Every model constant is accessible');check(element('main').innerHTML.includes('<mfrac>')&&!element('main').innerHTML.includes('<mo><</mo>'),'Formulae rendered as valid escaped MathML fragments');
 check(element('main').innerHTML.includes('Vincolo sui dati di ingresso')&&element('main').innerHTML.includes('zero è escluso'),'Population frequency domain identifies the table constraint and its reason');
 for(const [language,label,description] of [
  ['it','Risultato non disponibile (NA)','Nelle tabelle, NA indica che il programma non ha potuto determinare il valore.'],
  ['en','Unavailable result (NA)','In the tables, NA means the program could not determine the value.'],
 ]){
  env.NewPatI18n.setLanguage(language);
  app.state.catalogModule='fetal-sex';app.state.catalogSearch='SNP/SNP/SNP';app.render();
  const rule=element('main').innerHTML;
  check(rule.includes(language==='it'?'DNP/DNP/SNP e SNP/SNP/SNP':'DNP/DNP/SNP and SNP/SNP/SNP')&&
        rule.includes(language==='it'?'Le altre combinazioni non sono valutabili':'Other combinations are not assessable')&&
        rule.includes(language==='it'?'R classifica solo DNP/DNP/SNP':'R summary classifies only DNP/DNP/SNP'),
        'The glossary distinguishes the desktop combinations from the native R classification '+language);
  app.state.catalogModule='dnp-call';app.state.catalogSearch='(NA)';app.render();
  const glossary=element('main').innerHTML;
  check(glossary.includes(`<h3>${label}</h3><p>${description}</p></div>`),'The DNP glossary explains the literal table marker once in '+language);
  check((glossary.match(/class="parameter-row"/g)||[]).length===1,'The literal marker can be searched in '+language);
 }
 env.NewPatI18n.setLanguage('it');app.state.catalogModule='all';app.state.catalogSearch='';app.render();
 check(app.constantValue('cpi','population_frequencies',{}).includes('<mn>0</mn><mo>&lt;</mo><mi>p</mi><mo>≤</mo><mn>1</mn>'),'CPI domain excludes zero and includes one');
 const prenatalFilter={dataset:{parameter:'cpi|min_fetal_percent|draft'},type:'number',value:'2.5'};
 app.onValue(prenatalFilter);
 check(app.state.draft.scientific_settings.cpi.min_fetal_reads===null&&app.state.draft.scientific_settings.cpi.min_fetal_percent===2.5,'A percentage-only prenatal filter leaves the absolute field unset');
 await app.action('new-experiment',{});
 check(app.choiceLabel('both')==='Entrambe le selezioni di siti'&&app.choiceLabel('other_allele')==='Siti con figlio eterozigote','Postnatal selection describes sites independently of caller markers');
 check(app.range({minimum:0,maximum:1,exclusive_minimum:true})==='> 0 · ≤ 1','Parameter bounds distinguish exclusive and inclusive limits');
 await app.navigate('new');app.onValue({dataset:{draft:'name'},type:'text',value:'My experiment'});dialogPaths=['/samples/Ion Sample.cram'];await app.action('add-samples',{});check(requests.filter(r=>r.method==='dialog.open').at(-1).params.filters[0].extensions.join(',')==='bam,cram'&&app.state.draft.samples[0].path.endsWith('.cram'),'Experiment alignment picker accepts CRAM and keeps the selected path');check(app.state.draft.samples[0].id==='Ion_Sample','Sample IDs derived safely');app.onValue({dataset:{draft:'caller'},type:'radio',value:'snp'});check(app.selectedModules().join(',')==='snp-call','Only requested SNP caller selected');app.onValue({dataset:{branch:'SNP|contamination'},type:'checkbox',checked:true});check(app.selectedModules().join(',')==='snp-call,contamination','Independent downstream analysis selection');app.onValue({dataset:{branch:'SNP|contamination'},type:'checkbox',checked:false});check(!app.selectedModules().includes('contamination'),'Unselected analysis removed');
 await app.action('step',{index:'3'});await app.action('validate-plan',{});const previewRequest=requests.filter(r=>r.method==='plan.preview').at(-1);check(previewRequest.params.draft.caller==='snp'&&previewRequest.params.draft.branches.SNP.length===0,'Preview passes exact independent plan');app.onValue({dataset:{parameter:'snp-call|max_depth|draft'},type:'number',value:'123'});check(!app.state.preview,'Changing a parameter invalidates reviewed plan');const previewOnStart=handlers['plan.preview'];
 await app.action('validate-plan',{});
 check(app.state.preview?.preview_id==='preview-1'&&app.renderNew().includes('plan-list'),'Successful validation shows the reviewed steps');
 let finishOldCheck;
 handlers['plan.preview']=params=>new Promise(resolve=>{finishOldCheck=()=>resolve(previewOnStart(params))});
 const rechecking=app.action('validate-plan',{});await tick();
 check(!app.state.preview&&!app.renderNew().includes('plan-list'),'A pending recheck retires the previous plan');
 handlers['plan.preview']=()=>Promise.reject(new Error('Missing panel.tsv'));
 await assert.rejects(app.action('validate-plan',{}),/Missing panel.tsv/);
 finishOldCheck();await rechecking;
 check(!app.state.preview&&!app.renderNew().includes('plan-list'),'A late success cannot restore a plan after a failed recheck');
 const beforeRetry=requests.length;
 await assert.rejects(app.action('start-analysis',{}),/Missing panel.tsv/);
 check(requests.slice(beforeRetry).map(r=>r.method).join(',')==='plan.preview','Start after a failed recheck must request a fresh preview');
 check(!requests.slice(beforeRetry).some(r=>r.method==='analysis.start')&&!app.renderNew().includes('aria-busy="true"'),'Invalid inputs prevent launch and allow retry');
 let passPreflight;handlers['plan.preview']=params=>new Promise(resolve=>{passPreflight=()=>resolve(previewOnStart(params))});
 const beforeStart=requests.length,launch=app.action('start-analysis',{});await tick();
 check(app.renderNew().includes('aria-busy="true"')&&app.renderNew().includes('check-spinner'),'Single-click start immediately shows its pending check');
 await app.action('review-tables',{});
 check(!element('modal-root').innerHTML,'Table review does not compete with an active launch');
 await app.action('start-analysis',{});passPreflight();await launch;handlers['plan.preview']=previewOnStart;
 check(requests.slice(beforeStart).map(r=>r.method).filter(m=>m==='plan.preview'||m==='analysis.start').join(',')==='plan.preview,analysis.start','Repeated clicks share one validated launch');
 check(app.state.view==='activity'&&requests.some(r=>r.method==='analysis.start'&&r.params.preview_id==='preview-1'),'Execution requires reviewed preview token');check(app.jobProgress(jobs[0])===50,'Observed phase progress, no fabricated overall completion');
 check(app.renderNew().includes('condividono CPU, memoria e disco')&&app.renderNew().includes('Il calcolo attende'),'Additional launches explain shared resources and waiting');
 const assigned={method:'private-alignment-index',planned_workers:3,workers:3,reason:'indexed-chromosomes'};
 const reduced={method:'sequential-scan',planned_workers:3,workers:1,reason:'target-index-unavailable'};
 jobs[0].dnp_acquisitions=[assigned];
 check(!app.renderActivity().includes('processi ridotti'),'Full DNP allocation shows no warning');
 jobs[0].dnp_acquisitions=[reduced];
 check(app.renderActivity().includes('processi ridotti da 3 a 1')&&app.renderActivity().includes('indici temporanei'),
       'Activity identifies the actual DNP reduction and its cause');
 for(const [language,explanation,unavailable,route] of [
  ['it','sovrapposizioni di queste letture appaiate','non può verificare','Lettura sequenziale delle regioni'],
  ['en','correct overlaps between these paired reads','cannot verify','Sequential scan of reads selected']
 ]){
  env.NewPatI18n.setLanguage(language);
  jobs[0].dnp_acquisitions=[{...reduced,method:'private-target-scan',reason:'paired-read-overlap'}];
  const known=app.renderActivity();
  check(known.includes(explanation)&&known.includes(route),'Read-overlap fallback explains why paired reads stay together in '+language);
  jobs[0].dnp_acquisitions[0].reason='overlap-check-unavailable';
  const unknown=app.renderActivity();
  check(unknown.includes(unavailable)&&unknown.includes(route),'An unavailable overlap check explains the conservative choice in '+language);
 }
 env.NewPatI18n.setLanguage('it');
 delete jobs[0].dnp_acquisitions;
 const previousJobs=app.state.jobs;
 const savedArchive={run:app.state.run,runTab:app.state.runTab};
 const diagnostic='vendor: cpi <file> & max_depth';
 for(const [code,italian,english] of [
  ['oom_confirmed','ha esaurito la memoria','ran out of memory'],
  ['cgroup_oom_kill','almeno un processo','at least one process'],
  ['sigkill_unconfirmed','La causa è incerta','The cause is uncertain'],
  ['lima_vm_stopped','risultava spenta','was stopped when checked'],
  ['lima_execution_unverified','Controlla gli esperimenti attivi','Check active experiments'],
  ['runtime_unavailable','«Ambiente e guida» scegli «Verifica ambiente»','“Environment and help”, select “Check environment”'],
  ['runtime_timeout','ha superato il tempo previsto','check timed out'],
  ['runtime_check_failed','verifica dell’ambiente di analisi è fallita','environment check failed'],
  ['input_unavailable','«cpi $&amp; &lt;file&gt;.tsv» non è disponibile','“cpi $&amp; &lt;file&gt;.tsv” is unavailable'],
  ['input_changed','«cpi $&amp; &lt;file&gt;.tsv» è cambiato','“cpi $&amp; &lt;file&gt;.tsv” has changed'],
  ['interrupted','L’analisi è stata interrotta','The analysis was interrupted']
 ]){
  const status=['interrupted','lima_vm_stopped'].includes(code)?'interrupted':'failed';
  app.state.jobs=[{id:'diagnostic',status,error:diagnostic,error_code:code,error_filename:inputName}];
  app.state.run={...run,status,error:{code,message:diagnostic,filename:inputName}};
  app.state.runTab='provenance';
  for(const [language,label] of [['it',italian],['en',english]]){
   env.NewPatI18n.setLanguage(language);
   for(const markup of [app.renderActivity(),app.renderRun()]){
    check(markup.includes(label)&&markup.includes('vendor: cpi &lt;file&gt; &amp; max_depth')&&!markup.includes('<file>'),
          'Translated experiment guidance retains the original diagnostic as escaped text: '+code+' '+language);
    if(code==='sigkill_unconfirmed')check(!markup.includes('ran out of memory')&&!markup.includes('esaurito la memoria'),
         'An unconfirmed forced stop does not claim a memory failure');
   }
  }
 }
 app.state.jobs=[{id:'storage',status:'interrupted',error:diagnostic,error_code:'interrupted',
                  persistence_error:'run.json: disk full'}];
 const failedSave=app.renderActivity();
 check(failedSave.includes('The analysis was interrupted')&&failedSave.includes('could not save the final status')&&
       failedSave.includes('run.json: disk full'),'A failed save and an interruption remain visible together');
 for(const [language,label] of [['it','rilascio delle risorse'],['en','release of reserved resources']]){
  env.NewPatI18n.setLanguage(language);
  app.state.jobs=[{id:'release',status:'succeeded',admission_warning:true}];
  const released=app.renderActivity();
  check(released.includes(label)&&released.includes('data-job-status="succeeded"')&&
        !released.includes(env.NewPatI18n.t('experimentSaveFailed')),'A reservation warning preserves success');
  app.state.jobs=[{id:'release',status:'failed',error:diagnostic,admission_warning:true}];
  const failed=app.renderActivity();
  check(failed.includes(label)&&failed.includes('vendor: cpi &lt;file&gt;'),'A release warning keeps the original error');
 }
 for(const [language,label] of [['it','registro tecnico è incompleto'],['en','technical log is incomplete']]){
  env.NewPatI18n.setLanguage(language);
  const completed={status:'succeeded',log_error:'execution.log (OSError)'};
  app.state.jobs=[{id:'logs',...completed}];
  app.state.run={...run,...completed};
  for(const markup of [app.renderActivity(),app.renderRun()]){
   check(markup.includes(label)&&markup.includes('execution.log (OSError)')&&
      !markup.includes(env.NewPatI18n.t('experimentSaveFailed')),'A final log warning is distinct from a status write failure');
  }
 }
 app.state.run={...run,status:'failed',error:diagnostic};
 check(app.renderRun().includes('vendor: cpi &lt;file&gt; &amp; max_depth'),'Uncoded legacy diagnostics remain readable');
 Object.assign(app.state,savedArchive);
 env.NewPatI18n.setLanguage('it');
 app.state.jobs=[...Array.from({length:5},(_,i)=>({id:'queued-'+i,name:'Pending '+i,status:'queued'})),
  {id:'capacity',name:'Waiting for capacity',status:'running',progress:{phase:'waiting-for-resources'}},jobs[0]];
 const activityWithQueue=app.renderActivity();
 check((activityWithQueue.match(/data-job-status="queued"/g)||[]).length===6&&activityWithQueue.includes('Esperimenti in attesa'),'Activity groups queued experiments and capacity waiters');
 check((activityWithQueue.match(/role="progressbar"/g)||[]).length===1&&activityWithQueue.includes('In attesa della verifica degli input'),'Only calculating experiments show a progress bar');
 check((activityWithQueue.match(/data-action="cancel-job"/g)||[]).length===7,'Every queued or running experiment has its own stop control');
 app.state.jobs=previousJobs;
 await app.action('confirm-cancel-job',{id:'job-1'});check(jobs[0].status==='interrupted','Cancel reaches actual job service');
 check(app.renderActivity().includes('Terminati in questa sessione')&&app.renderActivity().includes('data-action="remove-job"')&&!app.renderActivity().includes('data-action="cancel-job"'),'Interrupted card is dismissible in finished activity');
 await app.loadRun('run-1');check(element('main').innerHTML.includes('Analisi non eseguita'),'Unexecuted modules explicitly identified');await app.action('result-module',{module:'snp-call|SNP'});check(element('main').innerHTML.includes('Non disponibile')&&element('main').innerHTML.includes('0'),'NA and zero remain distinct');check(app.metricValue({value:'0.025',scale:100,unit:'%'})==='2,5 %','Percent conversion occurs once');check(app.metricValue({value:'0.0353553390593274',scale:100,unit:'punti %'}).includes('punti %'),'SD carries percentage-point unit');check(app.metricValue({value:null,scale:100})==='Non disponibile','Missing metric not coerced to zero');
 await app.action('result-module',{module:'cpi|DNP'});check(element('main').innerHTML.includes('log₁₀(CPI) alla soglia mediana di letture fetali')&&element('main').innerHTML.includes('0,602'),'Prenatal CPI field remains logarithmic');
 const beforePostnatal=requests.length;
 await app.action('result-module',{module:'cpin|DNP'});
 await app.action('export-curve',{id:'curve'});
 check(!requests.slice(beforePostnatal).some(call=>['runs.curve','curves.export'].includes(call.method))&&
       !element('main').innerHTML.includes('interactive-curve')&&!element('main').innerHTML.includes('data-action="export-curve"'),
       'A legacy postnatal result never loads the interactive viewer or invokes HTML export');
 await app.action('open-file',{id:'curve'});
 check(app.state.modalTable?.file.id==='curve'&&app.state.modalTable.rows[0].Through_min_child_reads==='5'&&
       app.state.modalTable.rows[0].Log10_CPI==='-3.33278849686833','Postnatal historical thresholds open as ordinary original tables');
 await app.action('close-modal',{});
 check(element('main').innerHTML.includes('Genotipo paterno non assegnato'),'Site exclusion reasons human-readable');
 app.state.tableSearch='father_unassigned';await app.loadTable(0);check(app.state.table.matched===1&&app.state.table.row_numbers[0]===1,'Search pagination preserves original row identity');await app.action('row-details',{file:'sites',row:'1'});check(element('modal-root').innerHTML.includes('Genotipo paterno non assegnato'),'Row details use original row offset');await app.action('open-file',{id:'plot'});check(element('modal-root').innerHTML.includes('<iframe class="pdf-preview"'),'PDF stays inside app dialog');await app.action('export-file',{id:'plot'});check(requests.at(-1).method==='files.export','Export handled by native scoped service');await app.action('export-run',{});check(requests.at(-1).method==='runs.export','Complete original output export available');
 app.state.run.dnp_acquisitions=[assigned];
 check(app.renderRun().includes('Lettura diretta del BAM originale')&&!app.renderRun().includes('processi ridotti'),
       'Archive explains verified input access without warning when the full allocation ran');
 app.state.run.dnp_acquisitions=[{...assigned,method:'private-target-index'}];
 check(app.renderRun().includes('copia indicizzata')&&!app.renderRun().includes('Lettura diretta del BAM originale'),
       'The archive distinguishes an indexed selection from direct BAM access');
 app.state.run.dnp_acquisitions=[reduced];
 check(app.renderRun().includes('processi ridotti da 3 a 1')&&app.renderRun().includes('Lettura sequenziale dei file originali'),
       'A saved DNP reduction names both the worker counts and the chosen access path');
 app.state.run.dnp_worker_reductions=[{phase:'pileup',requested:4,planned:3,assigned:1,reason:'target-index-unavailable'},
     {phase:'r',requested:4,assigned:2,reason:'task-count'}];
 const priorWarnings=app.state.run.warnings;
 const priorFiles=app.state.files;
 app.state.files=[{is_read_identity:true,id:'wrong-scope',step_id:'earlier',recorded_sha256:'a'.repeat(64)},
                  {is_read_identity:true,id:'right-scope',step_id:'step2',recorded_sha256:'b'.repeat(64)}];
 app.state.run.warnings=[{code:'output.repeated_qname',sample:'A<1>',rows:7,message:'duplicate warning'},
  {code:'output.read_identity',step_id:'step2',marker:'SNP',sample:'B<2>',excluded_markers:3,partial_markers:1,missing_names:2}];
 const itLimits=app.renderRun();
 check(itLimits.includes('SNP · B&lt;2&gt;')&&itLimits.includes('ambigua · 3 (di cui 2 con nome mancante)')&&
       itLimits.includes('gruppi incompleti esclusi · 1'),'IT scoped marker decisions are separate from archived warnings');
 check(itLimits.includes('A&lt;1&gt;')&&itLimits.includes('Righe del pileup coinvolte · 7')&&
       !itLimits.includes('duplicate warning'),'IT ambiguity warning is prominent, scoped and escaped');
 check(itLimits.includes('Pileup DNP · Processi richiesti: 4. Assegnati: 1. Piano intermedio: 3.')&&
   itLimits.includes('Calcolo R DNP · Processi richiesti: 4. Assegnati: 2.')&&!itLimits.includes('processi ridotti da 3 a 1')&&
   itLimits.includes('class="notice warning"'),'Archived IT warnings name the phase, requested and assigned counts without a duplicate fallback');
 env.NewPatI18n.setLanguage('en');
 const enLimits=app.renderRun();
 check(enLimits.includes('ambiguous read identity · 3 (including 2 with missing names)')&&
       enLimits.includes('incomplete groups omitted · 1'),'EN marker decisions report both outcomes');
 check(enLimits.includes('Affected pileup rows · 7')&&!enLimits.includes('duplicate warning'),
       'EN ambiguity warning remains visible for the same sample');
 check([itLimits,enLimits].every(html=>html.includes('data-id="right-scope"')&&!html.includes('data-id="wrong-scope"')),
       'Read identity links resolve the audited producer in the same step only');
 app.state.files=priorFiles;
 app.state.run.warnings=priorWarnings;
 check(enLimits.includes('DNP R calculation · Requested workers: 4. Assigned: 2.')&&enLimits.includes('independent tasks'),
       'Archived EN phase allocation reports the same counts and genuine task limit');
 env.NewPatI18n.setLanguage('it');
 delete app.state.run.dnp_worker_reductions;
 delete app.state.run.dnp_acquisitions;
 handlers['runs.resources']=()=>({budget:{cpu_limit:2.5,worker_ceiling:2},incomplete:true,
  phases:[{step:'<step>',phase:'dnp-blocks',reason:'workload-memory-budget',kind:'tasks',workers:2,observed:1,lower_bound:true},
          {step:'snp',phase:'SNPcall',kind:'samtools',workers:2,observed:2,access:'private-alignment-index'},
          {step:'snp_02',phase:'SNPcall',kind:'samtools',workers:1,observed:2,access:'sequential-scan',reason:'regional-read-failed'}]});
 await app.action('run-tab',{tab:'parameters'});
 check(app.renderRun().includes('data-action="phase-resources"')&&!requests.some(r=>r.method==='runs.resources'),
       'Archive does not open worker logs before resource details are requested');
 for(const [lang,heading,lower] of [['it','Risorse per fase','Almeno 1'],['en','Resources by phase','At least 1']]){
  env.NewPatI18n.setLanguage(lang);
  await app.action('phase-resources',{});
  const body=element('modal-root').innerHTML;
  check(body.includes(lang==='it'?'Lettura diretta del BAM originale':'Direct chromosome access to the original BAM'),
        'The SNP phase identifies direct indexed access in '+lang);
  check(body.includes(lang==='it'?'La lettura per cromosoma non è riuscita.':'Chromosome access failed.'),
        'The SNP phase explains a sequential retry after direct access failed in '+lang);
  check(body.includes(heading)&&body.includes(lower)&&body.includes('&lt;step&gt;')&&!body.includes('<step>'),
        'Phase dialog localizes lower bounds and escapes untrusted labels '+lang);
  await app.action('close-modal',{});
 }
 env.NewPatI18n.setLanguage('it');
 await app.action('run-tab',{tab:'results'});
 const reportChoices=[
  {id:'a',label:'Prenatal CPI · DNP · Family 1',module:'cpi',marker:'DNP',file_id:'cpi-summary',row_number:0},
  {id:'b',label:'Postnatal CPI · SNP · Family <2>',module:'cpin',marker:'SNP',file_id:'other-summary',row_number:7}
 ];
 const reportBoxes=reportChoices.map(item=>({value:item.id,checked:true,focus(){}}));
 element('report-cases').querySelectorAll=()=>reportBoxes;
 handlers['reports.cases']=()=>({cases:reportChoices,notes:['Limite <DNP>']});
 handlers['reports.prepare']=p=>({kind:p.kind,verification:'test-selection',results:p.case_ids.map(id=>({case_id:id}))});
 handlers['reports.igv']=()=>({views:{a:{available:true,site:'chr1:105',build:'hg38'},b:{available:false,reason:'Unverified BAM'}}});
 env.NewPatReportIGV={capture:async()=>({image:'data:image/png;base64,IgV',locus:'chr1:100-150'})};
 let reportModel;
 env.NewPatReports={render:async(model,kind)=>{reportModel=model;return model.results.map(item=>item.case_id).join('-')+'-'+kind}};
 handlers['reports.save']=()=>({cancelled:true});
 await app.action('result-module',{module:''});
 check(element('main').innerHTML.includes('data-action="choose-report"'),'Archive overview offers PDF export');
 await app.action('choose-report',{});
 const reportDialog=element('modal-root'),reportRevision=reportDialog.innerHTML.match(/data-revision="(\d+)"/)[1];
 const reportData={run:'run-1',language:'it',revision:reportRevision};
 check((reportDialog.innerHTML.match(/name="report-case" value="\w+" checked/g)||[]).length===2&&reportDialog.innerHTML.includes('Family &lt;2&gt;')&&
       reportDialog.innerHTML.includes('Limite &lt;DNP&gt;')&&
       reportDialog.innerHTML.includes('Una pagina per ogni risultato selezionato.')&&reportDialog.innerHTML.includes('Dati di supporto e grafici disponibili.')&&
       reportDialog.innerHTML.includes('Sintesi e dettagli'),'Overview selects all eligible module results and identifies three report formats');
 await app.action('report-select',{scope:'none'});const prior=requests.length;await app.action('save-report',reportData);
 check(requests.length===prior&&element('report-status').textContent.includes('Seleziona almeno'),'Empty selection asks for an explicit result');
 await app.action('report-select',{scope:'all'});element('report-combined').checked=true;
 await app.action('save-report',reportData);
 check(requests.at(-3).method==='reports.prepare'&&requests.at(-3).params.case_ids.join(',')==='a,b'&&requests.at(-3).params.language==='it'&&
       requests.at(-2).method==='reports.igv'&&requests.at(-1).method==='reports.save'&&requests.at(-1).params.data_base64==='a-b-combined'&&
       requests.at(-1).params.verification==='test-selection'&&
       reportModel.results[0].igv.site==='chr1:105'&&reportModel.results[1].igv.reason==='Unverified BAM'&&
       reportDialog.innerHTML.includes('report-kind'),'Single-save combined PDF keeps each case and IGV view associated after native cancellation');
 const reportTransport=env.fetch;
 env.fetch=async(url,options)=>JSON.parse(options.body).method==='reports.save'
  ?{ok:true,json:async()=>({error:{code:'pdf_incomplete',message:'Incomplete PDF.'}})}:reportTransport(url,options);
 await app.action('save-report',reportData);
 check(element('report-error').textContent==='Il PDF è incompleto. Ripetere l’esportazione.'&&
       reportDialog.innerHTML.includes('id="report-error"')&&!element('report-cases').disabled&&
       !element('report-kind').disabled&&element('report-combined').checked,'Failed export keeps the localized reason and enables a retry');
 env.fetch=reportTransport;
 await app.action('save-report',reportData);
 check(!element('report-error').textContent&&requests.at(-1).params.case_ids.join(',')==='a,b','Retry clears the failure and keeps the selected results');
 const reportDiagnostic='Unexpected file cpi $& <file>.tsv, cpin.csv';
 env.fetch=async()=>({ok:true,json:async()=>({error:{code:'other',message:reportDiagnostic}})});
 await app.action('save-report',reportData);
 check(element('report-error').textContent===reportDiagnostic,'External diagnostics preserve filenames, punctuation and module names verbatim');
 env.fetch=reportTransport;
 element('report-combined').checked=false;
 const fetchApi=env.fetch;
 Object.assign(env,{Blob,atob,btoa,TextEncoder});
 const largePdf=Buffer.from('%PDF-1.4\n'+' '.repeat(960000)+'\n%%EOF','utf8');
 let binarySaveCount=0;
 env.NewPatReports.render=async()=>largePdf.toString('base64');
 env.fetch=async(url,options)=>url==='../report-pdf'?{ok:false,json:async()=>{throw new Error('Bad response')}}:fetchApi(url,options);
 await app.action('save-report',reportData);
 check(element('report-error').textContent===env.NewPatI18n.t('connectionError')&&!element('report-cases').disabled,
       'A broken binary transfer can be retried in the same report dialog');
 env.fetch=async(url,options)=>{
  if(url!=='../report-pdf')return fetchApi(url,options);
  binarySaveCount++;
  assert.equal(options.headers['Content-Type'],'application/pdf');
  assert.deepEqual(JSON.parse(atob(options.headers['X-NewPat-Report'])),{run_id:'run-1',language:'it',kind:'summary',selection:'combined',verification:'test-selection'});
  assert.deepEqual(Buffer.from(await options.body.arrayBuffer()),largePdf);
  return {ok:true,json:async()=>({result:{cancelled:true}})};
 };
 await app.action('save-report',reportData);
 check(binarySaveCount===1,'Large multi-result PDF uses one binary upload without splitting the document');
 env.fetch=fetchApi;
 let finishRendering;
 env.NewPatReports.render=()=>new Promise(resolve=>{finishRendering=resolve});
 const pendingReport=app.action('save-report',reportData);await tick();
 const callsBefore=requests.length;await app.action('save-report',reportData);
 check(requests.length===callsBefore,'A repeated export cannot prepare a second PDF');
 await app.action('close-modal',{});finishRendering('abandoned');await pendingReport;
 check(requests.length===callsBefore&&!reportDialog.innerHTML,'Closing the chooser while rendering cannot open the native save dialog');
 handlers['reports.cases']=()=>({cases:[],notes:['Limite <SNP>']});await app.action('choose-report',{});
 check(!reportDialog.innerHTML.includes('data-action="save-report"')&&reportDialog.innerHTML.includes('Nessun risultato')&&
       reportDialog.innerHTML.includes('Limite &lt;SNP&gt;'),
       'An archived experiment without reportable results cannot save an empty report');
 await app.action('close-modal',{});
 handlers['reports.cases']=()=>({cases:reportChoices});
 await app.action('result-module',{module:'cpi|DNP'});await app.action('choose-report',{});
 check(reportDialog.innerHTML.includes('value="a" checked')&&!reportDialog.innerHTML.includes('value="b" checked'),'A report opened from a module preselects only the displayed result');
 await app.action('close-modal',{});
 // A shared father's estimate has one source row but a separate case for each family.
 const previousModule=app.state.module,previousEntry=app.state.entry,previousOverview=app.state.overview;
 const sharedFamilyScope={module:'cpi',step_id:'prenatal',id:'FamilyA',role:'father'};
 const otherFamilyScope={...sharedFamilyScope,id:'FamilyB'};
 const sharedResult={...reportChoices[0],file_id:'contamination-summary',row_number:1};
 app.state.module='contamination|DNP';app.state.entry=0;
 app.state.overview={modules:[{module:'contamination',marker:'DNP',entries:[{...sharedResult,family_context:otherFamilyScope}]}]};
 handlers['reports.cases']=()=>({cases:[{...sharedResult,id:'a',family_context:sharedFamilyScope},
   {...sharedResult,id:'b',family_context:otherFamilyScope}]});
 await app.action('choose-report',{});
 check(reportDialog.innerHTML.includes('value="b" checked')&&!reportDialog.innerHTML.includes('value="a" checked'),
   'Contamination PDF preselects the displayed family for a shared sample and source row');
 await app.action('close-modal',{});
 app.state.module=previousModule;app.state.entry=previousEntry;app.state.overview=previousOverview;
 handlers['reports.cases']=()=>({cases:[reportChoices[1]]});await app.action('choose-report',{});
 check(!reportDialog.innerHTML.includes('value="b" checked')&&reportDialog.innerHTML.includes('value="b"'),
       'An unavailable selected result requires an explicit switch to another eligible result');
 await app.action('close-modal',{});
 handlers['igv.about']=()=>({opened:true});
 await app.navigate('igv');
 check(/class="igv-title"><h1>Visualizzatore IGV<\/h1><button[^>]+data-action="igv-about"/.test(element('main').innerHTML),'IGV guide button sits next to viewer heading');
 await app.action('igv-about',{});
 check(app.state.view==='igv'&&requests.some(r=>r.method==='igv.about'&&Object.keys(r.params).length===0),'Guide action sends no file or session parameters and preserves the viewer');
 handlers['igv.about']=()=>({opened:false});
 await assert.rejects(app.action('igv-about',{}),/browser predefinito/);
 await app.changeLanguage('en');check(env.NewPatI18n.language==='en'&&requests.some(r=>r.method==='ui.save'&&r.params.preferences.language==='en'),'Language choice persisted');await app.navigate('new');check(element('main').innerHTML.includes('Add samples')&&!element('main').innerHTML.includes('Aggiungi campioni'),'Main workflow translated to English');
 check(app.choiceLabel('both')==='Both site selections'&&env.NewPatI18n.t('frequencyDomain').includes('zero is excluded'),'English scientific labels carry the same meaning');
 await selectSource(app,'tables');check(app.state.draft.caller==='tables'&&app.state.draft.samples.length===0,'Tables path excludes raw input calling');app.state.sampleKind='dnp-table';dialogPaths=['/counts/A.txt'];await app.action('add-samples',{});app.onValue({dataset:{branch:'DNP|cpin'},type:'checkbox',checked:true});check(app.selectedModules().join(',')==='cpin','Tables-only CPIN does not run DNP or SNP');
 await app.navigate('settings');await app.action('save-preferences',{});check(requests.some(r=>r.method==='preferences.save'&&r.params.baseline),'Preferences save uses concurrency baseline');await app.navigate('environment');app.state.runtimeMemory=4096;app.state.runtimeCpus=2;await app.action('preview-resources',{});check(!requests.some(r=>r.method==='resources.apply'),'Resource preview makes no mutation');await app.action('apply-resources',{});check(requests.at(-2).method==='resources.apply'&&requests.at(-2).params.confirmed,'Resources apply only confirmed preview');
 const previousCheck=handlers['updates.check'],previousDownload=handlers['updates.download'],previousLanguage=env.NewPatI18n.language;
 const originalChannel=app.state.preferences.update_channel;
 for(const status of ['up_to_date','no_eligible_release','rate_limited','offline','incomplete','invalid_metadata','unsupported_platform','unsupported_updater','unrecognized']){
  handlers['updates.check']=()=>({status,message:'Original <diagnostic>'});
  await app.action('check-updates',{});
  for(const language of ['it','en']){
   env.NewPatI18n.setLanguage(language);app.render();
   const html=element('main').innerHTML,key='updateStatus.'+(status==='unrecognized'?'failed':status);
   check(Object.hasOwn(env.NewPatI18n.strings,key)&&html.includes(env.NewPatI18n.t(key))&&!html.includes('Original <diagnostic>')&&
         (['up_to_date','no_eligible_release'].includes(status)?!html.includes('Original'):html.includes('Original &lt;diagnostic&gt;')),
         'Update status follows the selected language and escapes technical details '+status+' / '+language);
  }
 }
 const defer=()=>{let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no});return{promise,resolve,reject}};
 const delayedCheck=defer();
 handlers['updates.check']=()=>delayedCheck.promise;
 const oldCheck=app.action('check-updates',{});await tick();
 app.onValue({dataset:{preference:'update_channel'},value:originalChannel==='stable'?'testing':'stable'});
 handlers['updates.check']=()=>({status:'up_to_date'});
 await app.action('check-updates',{});
 delayedCheck.resolve({status:'available',offer_id:'old',offer:{version:'0.0.1',channel:originalChannel}});
 await oldCheck;
 check(app.state.update.status==='up_to_date'&&!element('main').innerHTML.includes('data-action="download-update"'),
       'A late check cannot restore the previous channel or its download button');
 app.onValue({dataset:{preference:'update_channel'},value:originalChannel});
 handlers['updates.check']=()=>({status:'available',offer_id:'current',offer:{version:'0.9.11',channel:'stable'}});
 await app.action('check-updates',{});
 const updateTransport=env.fetch;
 env.fetch=async()=>({ok:true,json:async()=>({error:{code:'UpdateError',message:'Broken <file>'}})});
 await app.action('download-update',{});
 check(element('main').innerHTML.includes(env.NewPatI18n.t('updateStatus.download_failed'))&&element('main').innerHTML.includes('Broken &lt;file&gt;')&&
       !element('main').innerHTML.includes('data-action="install-update"'),'A failed download never offers installation');
 await app.action('check-updates',{});
 check(!app.state.update.offer&&!element('main').innerHTML.includes('data-action="download-update"'),'A failed check clears stale update controls');
 env.fetch=updateTransport;env.NewPatI18n.setLanguage(previousLanguage);
 for(const [status, warnings, wantsDialog] of [
  ['applied', [], false],
  ['saved-restart-required', [], false],
  ['saved-restart-required', ['Running environments changed'], true],
  ['verification-required', ['Could not restart fixture <VM>'], true],
  ['verification-required', [], true],
 ]){
  handlers['resources.apply']=()=>({status,warnings});
  await app.action('preview-resources',{});
  await app.action('apply-resources',{});
  const message=env.NewPatI18n.t(status==='applied'?'saved':status==='verification-required'?'resourceVerification':'resourceRestart');
  if(wantsDialog){
   const dialog=element('modal-root').innerHTML;
   check(dialog.includes(message)&&warnings.every(w=>dialog.includes(w.replace('<','&lt;').replace('>','&gt;'))),
     'Resource confirmation shows the actual outcome and its warnings: '+status);
   await app.action('close-modal',{});
  }else{
   check(!element('modal-root').innerHTML&&element('toast').textContent===message,
     'Resource confirmation distinguishes verified success from pending restart: '+status);
  }
 }

 app.state.environmentCheck={status:'passed',runtime_checked:true,logs:[]};
 env.fetch=async(url,options)=>JSON.parse(options.body).method==='resources.apply'
  ?{ok:true,json:async()=>({error:{code:'vm_stopped',message:'VM stopped'}})}:updateTransport(url,options);
 await app.action('preview-resources',{});
 const beforeFailure=requests.length;
 try{await app.action('apply-resources',{});check(false,'Failed VM edit should reject')}
 catch(error){check(error.message==='VM stopped','The original VM error remains visible')}
 env.fetch=updateTransport;
 check(!app.state.environmentCheck&&!app.state.resourcePreview&&requests.slice(beforeFailure).some(r=>r.method==='resources.get'),
       'A failed VM change invalidates both preview and previous check and refreshes the snapshot');
 await app.action('save-preferences',{});
 check(requests.at(-1).method==='resources.get','Saving limits refreshes the environment summary');
 for(const [language,architecture,caption] of [['it','arm64','Mostra nel Finder'],['en','x86_64','Show in Finder']]){
  env.NewPatI18n.setLanguage(language);
  handlers['updates.check']=()=>({status:'available',offer_id:architecture,offer:{version:'0.9.11',channel:'stable',asset:{platform:'darwin-'+architecture}}});
  handlers['updates.download']=()=>({status:'verified',path:'/Users/A & B/Library/Caches/NewPat-'+architecture+'.pkg'});
  handlers['updates.reveal']=()=>({status:'revealed'});
  const before=requests.length;
  await app.action('check-updates',{});await app.action('download-update',{});
  const update=element('main').innerHTML;
  check(update.includes(env.NewPatI18n.t('updateStatus.verified'))&&update.includes(env.NewPatI18n.t('stable')),'Verified state and channel in '+language);
  check(update.includes('A &amp; B/Library/Caches/NewPat-'+architecture+'.pkg')&&update.includes(caption)&&!update.includes('data-action="install-update"'),'Verified Mac package and manual action in '+language);
  await app.action('reveal-update',{});
  check(requests.at(-1).method==='updates.reveal'&&requests.at(-1).params.offer_id===architecture,'Finder receives only the selected offer');
  check(!requests.slice(before).some(r=>r.method==='updates.install'||r.method==='app.close'),'Mac manual installation keeps the application open');
  env.fetch=async()=>({ok:true,json:async()=>({error:{code:'update_package'}})});
  try{await app.action('reveal-update',{});check(false,'Changed package must be refused')}
  catch(error){check(error.message===env.NewPatI18n.t('error.update_package'),'Localized changed package warning')}
  finally{env.fetch=updateTransport}
  const invalid=element('main').innerHTML;
  check(!app.state.update.downloaded&&!invalid.includes(caption)&&invalid.includes('data-action="download-update"'),
        'A changed package loses verified state and offers a new download');
 }
 handlers['updates.check']=previousCheck;handlers['updates.download']=previousDownload;delete handlers['updates.reveal'];env.NewPatI18n.setLanguage(previousLanguage);
 await app.navigate('igv');app.state.igv.reference={fasta:'/ref.fa',index:'/ref.fa.fai'};app.state.igv.tracks=[{name:'Sample',path:'/a.bam',index:'/a.bam.bai'}];await app.action('igv-load',{});check(env.viewer&&requests.some(r=>r.method==='igv.prepare'&&r.params.reference.fasta==='/ref.fa'),'IGV registers real local source paths');app.state.igv.locus='chr1:100-200';await app.action('igv-search',{});check(env.locus==='chr1:100-200','Locus search reaches embedded IGV');app.state.igv.reference.fasta='/unapplied.fa';await app.action('igv-save',{});check(!JSON.stringify(requests.at(-1).params).includes('/token/'),'Saved IGV session contains no ephemeral capability URL');check(requests.at(-1).params.session.reference.fasta==='/ref.fa','IGV session saves the displayed sources, not unapplied form edits');

 // Regression coverage for real service contracts and stale asynchronous responses.
 check(document.documentElement.dataset.newpatReady==='true','Native readiness set only after successful boot');
 const sparse=app.normalizeDraft({caller:'snp',samples:[{id:'A',path:'/a.pileup',kind:'snp-pileup'}],branches:{SNP:[]},scientific_settings:{'snp-call':{max_depth:7}}});
 check(Array.isArray(sparse.branches.DNP)&&sparse.scientific_settings.cpin.min_coverage===null&&sparse.scientific_settings['snp-call'].max_depth===7,'Legacy reuse normalized without losing recorded overrides');
 app.state.draft=sparse;app.state.draft.reference='/hidden.fa';app.state.draft.branches.DNP=['cpin'];app.state.draft.families.cpin=[{id:'hidden'}];const clean=app.submittedDraft();check(clean.reference===null&&clean.branches.DNP.length===0&&clean.families.cpin.length===0,'Hidden reference branches and families omitted from submitted plan');
 check(app.resultCell('123456789',{key:'pos'})==='123456789'&&app.resultCell('00123',{key:'sample_id'})==='00123','Genomic coordinates and identifiers retain exact original digits');
 const malformed={...prenatal,rows:[{Iteration:'</title><foreignObject>injected',log_CPI:'1'}]};check(!app.curveChart(malformed).includes('foreignObject'),'Malformed prenatal threshold cannot inject SVG markup');
 const originalList=handlers['runs.list'];
 const manyRuns=Array.from({length:1003},(_,i)=>({
  ...run,id:'archive-'+i,name:'Archived '+i,status:i%2?'failed':'succeeded',
  markers:[i%3?'DNP':'SNP'],samples:[{id:'sample-'+i,label:i===1002?'Oldest sample':'Sample '+i}]
 }));
 const listCalls=[];
 const listPage=params=>{
  listCalls.push(params);
  const matches=manyRuns.filter(row=>(!params.run_id||row.id===params.run_id)&&(!params.status||row.status===params.status)
   &&(!params.marker||row.markers.includes(params.marker))
   &&(!params.query||[row.id,row.name,row.started_at,row.samples[0].label,row.samples[0].id].join(' ').toLowerCase().includes(params.query.toLowerCase())));
  return {runs:matches.slice(params.offset,params.offset+params.limit),offset:params.offset,limit:params.limit,
   total:matches.length,archive_total:manyRuns.length,has_more:params.offset+params.limit<matches.length};
 };
 handlers['runs.list']=listPage;
 await app.navigate('home');
 check(listCalls.length===1&&listCalls[0].limit===5&&app.state.recentRuns.length===5,'Home requests exactly five recent cards in one call');
 await app.navigate('archive');
 check(listCalls.length===2&&listCalls[1].limit===25&&app.state.archiveListing.total===1003,'Archive requests a single 25-card page with the full result count');
 await app.action('archive-page',{page:40});
 check(listCalls.at(-1).offset===1000&&app.state.archiveListing.runs.length===3&&element('archive-results').innerHTML.includes('1,001–1,003 / 1,003'),'Last archive page reports its actual range and total');
 const originalTimer=env.setTimeout,originalClear=env.clearTimeout;
 let pendingSearch;
 env.setTimeout=(fn,ms)=>{if(ms===200){pendingSearch=fn;return 42}return 1};
 env.clearTimeout=id=>{if(id===42)pendingSearch=null};
 const typeQuery=value=>events.input[0]({target:{value,dataset:{search:'archive'}}});
 typeQuery('Old');typeQuery('Oldest sample');
 check(listCalls.length===3,'Typing a search does not request intermediate pages');
 await pendingSearch();await tick();
 check(listCalls.length===4&&listCalls.at(-1).offset===0&&listCalls.at(-1).query==='Oldest sample'&&element('archive-results').innerHTML.includes('Archived 1002'),'Search resets the page and finds an old sample across the entire archive');
 const setFilter=(field,value)=>app.onValue({dataset:{field},value,type:'select-one'});
 await setFilter('archiveMarker','DNP');
 check(listCalls.at(-1).marker==='DNP'&&element('archive-results').innerHTML.includes('No experiments match'),'No matches with an active filter is distinct from an empty archive');
 await setFilter('archiveMarker','SNP');await setFilter('archiveStatus','succeeded');
 check(listCalls.at(-1).query==='Oldest sample'&&listCalls.at(-1).status==='succeeded'&&listCalls.at(-1).marker==='SNP'&&app.state.archiveListing.runs[0].id==='archive-1002','Marker and status filters combine with the sample query on the server');
 const filterBeforeLanguage=listCalls.length;
 await app.changeLanguage('it');await app.changeLanguage('en');
 check(listCalls.length===filterBeforeLanguage+2&&listCalls.at(-1).query==='Oldest sample'&&app.state.archiveListing.runs[0].id==='archive-1002','A language change reloads the visible page under the existing filters');
 handlers['runs.list']=p=>({...listPage(p),checking_status:true});
 await setFilter('archiveStatus','interrupted');
 handlers['runs.list']=listPage;manyRuns[1002].status='interrupted';
 await app.poll();
 check(app.state.archiveListing.runs[0]?.id==='archive-1002','An invisible run that becomes interrupted can enter an initially empty status-filtered page');
 manyRuns[1002].status='succeeded';await setFilter('archiveStatus','succeeded');
 let resolveOldArchive;
 handlers['runs.list']=p=>p.query==='delayed'?new Promise(resolve=>{resolveOldArchive=()=>resolve(listPage(p))}):listPage(p);
 typeQuery('delayed');const delayedSearch=pendingSearch();await tick();
 typeQuery('sample-1002');await pendingSearch();
 resolveOldArchive();await delayedSearch;
 check(app.state.archiveListing.runs[0].id==='archive-1002','A late search response cannot replace a more recent match');
 typeQuery('delayed');const leavingSearch=pendingSearch();await tick();
 await app.navigate('home');resolveOldArchive();await leavingSearch;
 check(app.state.recentRuns.length===5&&app.state.recentRuns[0].id==='archive-0'&&element('main').innerHTML.includes('Archived 0'),'A stale archive response cannot overwrite recent Home cards');
 handlers['runs.list']=listPage;env.setTimeout=originalTimer;env.clearTimeout=originalClear;
 app.state.archiveSearch='';app.state.archiveMarker='all';app.state.archiveStatus='all';
 const savedJobs=jobs;
 let releaseFirstList;
 handlers['runs.list']=p=>{
  const snapshot=listPage(p);
  return new Promise(resolve=>{releaseFirstList=()=>resolve(snapshot)});
 };
 const oldHome=app.navigate('home');await tick();
 const originalRow=manyRuns[0];
 manyRuns[0]={...originalRow,status:'failed'};
 jobs=[{id:'late-job',status:'failed',run_id:originalRow.id}];
 handlers['runs.list']=listPage;
 await app.poll();releaseFirstList();await oldHome;
 check(app.state.recentRuns[0].status==='failed','A local job transition supersedes an older in-flight listing');
 jobs=savedJobs;manyRuns[0]=originalRow;await app.poll();
 const setObserved=(status,reason,recorded)=>{manyRuns[0]={...manyRuns[0],status,status_reason:reason,recorded_status:recorded}};
 setObserved('running','external_active','running');
 await app.navigate('home');
 let previousLists=listCalls.length;
 setObserved('succeeded',null,'succeeded');
 await app.poll();
 check(listCalls.length===previousLists,'An unchanged external run does not cause an archive scan every poll');
 clockMs+=30000;await app.poll();
 check(listCalls.length===previousLists+1&&app.state.recentRuns[0].status==='succeeded','Home observes completion of an external run without a local job transition');
 clockMs+=60000;await app.poll();
 check(listCalls.length===previousLists+1,'Terminal Home cards do not trigger further status scans');

 setObserved('unknown','unavailable','running');
 await app.navigate('archive');
 setObserved('running','external_active','running');
 clockMs+=30000;await app.poll();
 check(app.state.archiveListing.runs[0].status==='running','Archive retries an unavailable runtime and displays a confirmed running experiment');
 setObserved('interrupted','abandoned','running');
 clockMs+=30000;await app.poll();
 previousLists=listCalls.length;clockMs+=30000;await app.poll();
 check(app.state.archiveListing.runs[0].status==='interrupted'&&listCalls.length===previousLists,'A confirmed interruption stops automatic rechecking of the unfiltered list');

 await setFilter('archiveStatus','running');
 previousLists=listCalls.length;
 setObserved('running','external_active','running');
 await app.poll();
 check(!app.state.archiveListing.runs.length&&listCalls.length===previousLists,'An empty status filter does not rescan before the observation interval');
 clockMs+=30000;await app.poll();
 check(app.state.archiveListing.runs[0]?.id==='archive-0','An external run can enter an empty status filter after the pending check has ended');
 setObserved('succeeded',null,'succeeded');await setFilter('archiveStatus','all');
 await app.navigate('archive');
 const getHistory=handlers['runs.get'];handlers['runs.get']=p=>({...run,id:p.run_id});
 await app.loadRun('archive-1002');await app.loadRun('archive-0');await app.action('page-back',{});
 check(listCalls.at(-1).limit===1&&listCalls.at(-1).run_id==='archive-1002'&&app.state.run?.id==='archive-1002','Back restores an older run by exact archive ID without fetching intervening pages');
 await app.loadRun('archive-0');
 const hiddenHistory=manyRuns.pop();
 await app.action('page-back',{});
 check(listCalls.at(-1).run_id==='archive-1002'&&!app.state.run,'A run removed from the archive by another window stays hidden on Back');
 manyRuns.push(hiddenHistory);handlers['runs.get']=getHistory;
 await app.action('archive-page',{page:40});
 manyRuns.splice(1000);const beforeShrink=listCalls.length;
 await app.loadRuns();app.render();
 check(listCalls.length===beforeShrink+2&&listCalls.at(-1).offset===975&&app.state.archivePage===39&&element('main').innerHTML.includes('976–1,000 / 1,000'),'Removing the last page returns the archive to its new last page');
 manyRuns.splice(0);await app.loadRuns();app.render();
 check(app.state.archivePage===0&&element('main').innerHTML.includes('No experiments yet'),'Removing every record resets pagination and shows the empty archive');
 handlers['runs.list']=()=>Promise.reject(new Error('Try again'));
 await assert.rejects(app.action('archive-page',{page:0}));
 check(element('archive-results').innerHTML.includes('data-action="archive-page"')&&element('archive-results').innerHTML.includes('role="alert"'),'A failed archive request provides an in-place retry');
 handlers['runs.list']=originalList;await app.action('archive-page',{page:0});
 check(app.state.archiveListing.runs[0].id==='run-1','Retry reloads the same archive page');
 await app.loadRun('run-1');await app.action('result-module',{module:'snp-call|SNP'});const originalTable=handlers['runs.table'];let resolveOld;handlers['runs.table']=p=>p.query==='delayed'?new Promise(resolve=>{resolveOld=()=>resolve(originalTable({...p,query:''}))}):originalTable(p);app.state.tableSearch='delayed';const oldTable=app.loadTable(0);await tick();await app.action('result-module',{module:'cpin|DNP'});resolveOld();await oldTable;check(app.state.table.file.id==='sites','Delayed previous sample table cannot overwrite current module');handlers['runs.table']=originalTable;
 const originalReuse=handlers['run.reuse'];handlers['run.reuse']=()=>({name:'Historical',caller:'snp',samples:[{id:'A',path:'/a.pileup',kind:'snp-pileup'}],branches:{SNP:[]},scientific_settings:{'snp-call':{max_depth:7}}});await useArchiveDraft(app,'reuse-run',{});check(app.state.draft.branches.DNP.length===0&&app.state.draft.scientific_settings.cpin.min_coverage===null,'Reuse action normalizes sparse actual legacy response');handlers['run.reuse']=originalReuse;

 const savedRun=app.state.run,savedOverview=app.state.overview;app.state.run={...run,execution:{cpus:2,memory_mb:4096,execution_mode:'serial'},settings:[{module:'snp-call',marker:'SNP',document:{parameters:{excluded_flags:1796,max_depth:0},constants:{ploidy:3,phred_error_probability:settings.workflows['snp-call'].constants.phred_error_probability.value}}}]};app.state.runTab='parameters';const recorded=app.renderRun();check(recorded.includes('Unmapped')&&recorded.includes('Secondary alignments')&&!recorded.includes('1796'),'Historical excluded read categories are human-readable');check(recorded.includes('4096')&&recorded.includes('Memory limit')&&recorded.includes('>3</div>'),'Archived execution and historical constant values displayed unchanged');check(recorded.includes('<math'),'Unchanged historical scientific formula uses mathematical typesetting');
 app.state.runTab='results';app.state.module=null;app.state.overview={modules:[{module:'cpin',marker:'DNP',status:'running',entries:[],files:[]}]};const pending=app.renderRun();check(!pending.includes('Results available')&&pending.includes('Running'),'Pending declared module does not imply available results');app.state.run=savedRun;app.state.overview=savedOverview;
 check(app.curveChart({...prenatal,has_more:true,total:2000}).includes('first 3'),'Partial scientific chart explicitly identifies truncation');
 const originalPreview=handlers['plan.preview'];let resolvePreview;handlers['plan.preview']=p=>new Promise(resolve=>{resolvePreview=()=>resolve(originalPreview(p))});const stalePreview=app.action('validate-plan',{});await tick();app.onValue({dataset:{draft:'name'},type:'text',value:'Changed while checking'});resolvePreview();await stalePreview;check(app.state.preview===null,'Editing during validation cannot activate a stale plan');handlers['plan.preview']=originalPreview;

 handlers['run.prepare']=p=>({name:'Additional analysis',caller:'tables',samples:[{id:'A',path:'/completed/counts.txt',kind:'dnp-table'}],branches:{DNP:[p.module]},families:{cpin:[{id:'F',mother:'A',father:'B',child:'C'}]},scientific_settings:{cpin:{min_coverage:6}}});await useArchiveDraft(app,'prepare-module',{module:'cpin'});check(app.state.draft.caller==='tables'&&app.selectedModules().join(',')==='cpin'&&app.state.step===1,'Additional analysis consumes existing counts without rerunning callers or prior modules');check(app.state.draft.scientific_settings.cpin.min_coverage===6&&app.state.source==='tables','Additional analysis preserves recorded settings and exposes family assignments');

 const previousPrepare=handlers['run.prepare'];
 for(const [dnpId,snpId,step] of [['Mother','Father',0],['Mother','Mother',1]]){
  handlers['run.prepare']=()=>({name:'Prepare fetal sex',caller:'tables',
   samples:[{kind:'dnp-table',id:dnpId,path:'/counts/dnp.txt'},{kind:'snp-table',id:snpId,path:'/counts/y.txt'}],
   fetal_sex:{source:'sample-tables',id:'',dnp:'',y:''}});
  await useArchiveDraft(app,'prepare-module',{module:'fetal-sex'});
  check(app.state.source==='tables'&&app.state.step===step,
        'Preparing fetal sex opens '+(step?'Analyses when one individual has both tables':'Inputs when table types belong to different people'));
 }
 handlers['run.prepare']=previousPrepare;

 // Activity updates preserve progress indicators and fetch logs only while they are open.
 const noProgress={id:'initial',name:'Initial',status:'running',created_at:'2026-11-15T12:00:00Z',finished_at:'2026-11-15T12:02:03Z',progress:null,logs:[]};
 app.state.jobs=[noProgress];const initialProgress=app.renderActivity();
 check(/progress-track indeterminate/.test(initialProgress)&&!/<span style="width:0%"><\/span>/.test(initialProgress),'Unknown progress renders a visible indeterminate band without inline zero width');
 check((initialProgress.match(/class="dna-rung"/g)||[]).length===10,'Activity uses a recognizable multi-rung DNA helix');
 check(app.elapsedTime(noProgress).includes('2 min 3 s'),'Elapsed time uses recorded timestamps');
 app.state.motion=false;check(app.renderActivity().includes('helix paused'),'Application reduced-motion preference pauses DNA');app.state.motion=true;
 const nodes={},dna={classList:{toggle(){}}};
 const domNode=key=>nodes[key]??=(key==='.dna-loader'?dna:{textContent:'',dataset:{eventRevision:'0'},style:{width:'0%',removeProperty(key){delete this[key]}},classList:{toggle(){}},setAttribute(){},removeAttribute(){},querySelector:selector=>domNode(selector),scrollHeight:100,scrollTop:0,clientHeight:100});
 const card={dataset:{jobCard:'initial',jobStatus:'running',jobRun:''},querySelector:domNode};
 const queryBefore=document.querySelectorAll;document.querySelectorAll=selector=>selector==='[data-job-card]'?[card]:[];
 check(app.updateActivity()&&card.querySelector('.dna-loader')===dna&&domNode('span').style.width===undefined,'Polling preserves the existing DNA node and clears zero-width inline progress');
 noProgress.progress={phase:'pileup',completed:1,total:4};check(app.updateActivity()&&domNode('span').style.width==='25%','Same progress card receives measured phase progress without remounting');
 document.querySelectorAll=queryBefore;
 app.state.view='activity';
 const savedJobList=handlers['jobs.list'],logCursors=[];
 let finishOldJobs;
 handlers['jobs.list']=()=>new Promise(resolve=>{finishOldJobs=resolve});
 const olderRequest=app.action('refresh-jobs',{});
 await tick();
 handlers['jobs.list']=()=>[{...noProgress,status:'interrupted'}];
 await app.poll();
 finishOldJobs([noProgress]);
 await olderRequest;
 check(app.state.jobs[0].status==='interrupted'&&!element('main').innerHTML.includes('dna-loader'),
       'An earlier manual refresh cannot restore a running job after polling confirmed interruption');
 handlers['jobs.list']=()=>[noProgress];
 handlers['jobs.logs']=p=>{
  logCursors.push(p.after);
  return {limit:250,revision:noProgress.log_revision,reset:false,lines:p.after===0?['first']:['second']};
 };
 noProgress.log_revision=1;
 await app.poll();
 check(!logCursors.length&&!app.renderActivity().includes('first'),'Collapsed technical logs are not transferred by status polling');
 await app.action('job-log',{id:'initial'});await app.poll();
 noProgress.log_revision=2;await app.poll();
 check(logCursors.join(',')==='0,1'&&element('job-log-initial').textContent==='first\nsecond','Open technical logs get only newly observed lines');
 await app.action('job-log',{id:'initial'});noProgress.log_revision=3;await app.poll();
 check(logCursors.length===2,'Closing the technical log stops detail requests');
 check(requests.filter(r=>r.method==='jobs.list').every(r=>r.params.include_logs===false),'Regular activity requests always exclude buffered logs');
 handlers['jobs.list']=savedJobList;
 check(app.rowLocus({chr:'chr1',pos1:'100',pos2:'102'})==='chr1:100-102','DNP site keeps both exact one-based positions before reference-aware display padding');
 check(app.rowLocus({chr:'1',start:'0',end:'100'})===null&&app.rowLocus({chr:'1',pos:'0'})===null,'Unknown coordinate conventions and invalid zero positions are not guessed');
 await app.loadRun('run-1');check(element('main').innerHTML.includes('Run again')&&element('main').innerHTML.includes('Remove from list'),'Run actions are immediately visible');
 await app.action('result-module',{module:'snp-call|SNP'});check(element('main').innerHTML.includes('data-action="run-igv"'),'Coordinate-bearing result rows link to IGV when source inputs are recorded');
 handlers['jobs.result_id']=params=>{check(params.job_id==='old-job','Activity resolves the selected session job');return {run_id:'imported-original'}};
 await app.action('open-run',{job:'old-job',id:'same-basename'});
 check(requests.some(r=>r.method==='runs.open'&&r.params.run_id==='imported-original')&&!requests.some(r=>r.method==='runs.open'&&r.params.run_id==='same-basename'),'Opening an Activity card uses its registered archive ID after switching result folders');
 await app.loadRun('run-1');
 const originalGet=handlers['runs.get'],originalOverview=handlers['runs.overview'];app.state.run={...run,status:'running'};app.state.runTab='provenance';app.state.module=null;
 handlers['runs.get']=()=>({...run,status:'interrupted',status_note:'Previous process ended.'});handlers['runs.overview']=()=>({...overview});await app.refreshOpenedRun();
 check(app.state.run.status==='interrupted'&&app.state.runTab==='provenance'&&element('main').innerHTML.includes('Previous process ended.'),'Open result view refreshes stale status without resetting its selected tab');
 app.state.run={...run,status:'running'};app.render();
 await app.action('row-details',{file:'sites',row:'1'});
 const openDetails=element('modal-root').innerHTML;
 await app.poll();
 check(openDetails.includes('role="dialog"')&&element('modal-root').innerHTML===openDetails,'The live result dialog stays open when its experiment finishes');
 await app.action('close-modal',{});await app.poll();
 check(app.state.run.status==='interrupted'&&app.state.runTab==='provenance'&&element('main').innerHTML.includes('Previous process ended.'),'Closing details after completion shows the terminal result in the selected tab');handlers['runs.get']=originalGet;handlers['runs.overview']=originalOverview;
 await app.action('remove-run',{id:'run-1'});check(element('modal-root').innerHTML.includes('input files will remain'),'Removal confirmation clearly preserves results and source files');await app.action('confirm-remove-run',{id:'run-1'});check(requests.some(r=>r.method==='runs.remove'&&r.params.run_id==='run-1')&&app.state.run===null,'Confirmed removal reaches backend and clears selected experiment');
 await app.loadRun('run-1');await app.action('run-igv',{locus:'chr1:100-102'});check(app.state.view==='igv'&&app.state.igv.loaded&&requests.some(r=>r.method==='run.igv'&&r.params.locus==='chr1:100-102'),'Result action opens existing reference/sample in embedded viewer');
 check(env.viewer.config.locus==='chr1:50-152','Result display margin is applied after reference coordinates are validated');
 check(app.state.igv.reference.index==='/ref.fa.fai'&&app.state.igv.tracks[0].index==='','The FASTA index and original BAM paths are retained for reopening');
 await app.action('igv-all',{});check(app.state.igv.locus==='all'&&app.state.igv.navigation.wholeGenome,'Whole-genome button synchronizes actual navigation state');await app.action('igv-back',{});check(app.state.igv.locus==='chr1:100-200','Previous-region control synchronizes the displayed locus');await app.action('igv-zoom-in',{});check(app.state.igv.locus==='chr1:125-175','Zoom updates the same region control');
 dialogPaths=['/correct.fa.fai'];await app.action('choose-path',{key:'igv-reference.index',filter:'fai'});check(requests.at(-1).params.filters[0].extensions.join(',')==='fai','FASTA index picker excludes binary BAM indices');
 check(!element('main').innerHTML.includes('data-key="igv-track.0.index"'),'A BAM track does not ask the researcher to supply an index');
 app.onValue({dataset:{igvBai:'0'},type:'checkbox',checked:true});
 check(element('main').innerHTML.includes('data-key="igv-track.0.index"'),'External BAI selection is explicit in the viewer');
 dialogPaths=['/track.bai'];await app.action('choose-path',{key:'igv-track.0.index',filter:'bai'});
 check(app.state.igv.tracks[0].index==='/track.bai'&&app.state.igv.tracks[0].index_mode==='external','Viewer retains explicit source choice');
 app.onValue({dataset:{igvBai:'0'},type:'checkbox',checked:false});
 check(!app.state.igv.tracks[0].index&&!app.state.igv.tracks[0].index_mode,'Returning to automatic navigation removes external binding');
 const viewedAlignment=app.state.igv.tracks[0].path;
 app.state.igv.tracks[0].path='/sample.cram';app.render();
 check(!element('main').innerHTML.includes('data-key="igv-track.0.index"'),'A CRAM track uses a private CRAI without asking for a sidecar');
 app.state.igv.tracks[0].path=viewedAlignment;app.render();
 check(!/(?:src|href)=["']https?:/.test(htmlSource),'All frontend scripts/styles packaged offline');

 await app.action('new-experiment',{});
 await app.action('navigate',{view:'new'});
 check(!element('modal-root').innerHTML,'Untouched drafts do not prompt');
 app.onValue({dataset:{draft:'name'},type:'text',value:'Keep my experiment'});
 const inProgress=app.state.draft;
 await app.action('navigate',{view:'new'});
 check(app.state.draft===inProgress&&element('modal-root').innerHTML.includes('data-action="new-experiment"'),
       'A second click on New experiment asks before discarding edited inputs');
 await app.action('close-modal',{});
 check(app.state.draft.name==='Keep my experiment','Cancelling keeps the draft intact');
 inProgress.samples=[{id:'P',kind:'bam',path:'/private/P.bam'}];
 inProgress.scientific_settings.cpin.min_coverage=37;
 app.state.step=3;
 const checkpoint=app.state.preview={preview_id:'keep',steps:[]};
 await app.navigate('home');
 check(element('main').innerHTML.includes('data-action="resume-draft"'),'Overview offers to resume the edited draft');
 await app.action('resume-draft',{});
 check(app.state.view==='new'&&app.state.step===3&&app.state.preview===checkpoint&&app.state.draft===inProgress&&
       inProgress.samples[0].path==='/private/P.bam'&&inProgress.scientific_settings.cpin.min_coverage===37,
       'Resume preserves wizard step, files, parameters and existing review');
 const translations={it:'Padre: inserire un valore valido.',en:'Father: enter a valid value.'};
 const validation={dataset:{action:'validate-plan'},closest(selector){return selector==='[data-action]'?this:null}};
 env.fetch=async()=>({ok:true,json:async()=>({error:{code:'draft.field',translations}})});
 await events.click[0]({target:validation,preventDefault(){}});
 env.fetch=initialTransport;
 const beforeErrorLanguage=env.NewPatI18n.language;
 for(const lang of ['en','it']){
  await app.changeLanguage(lang);
  check(app.state.error===translations[lang]&&element('main').innerHTML.includes(translations[lang]),
        'Visible field errors can be translated without running a new preview: '+lang);
 }
 await app.changeLanguage(beforeErrorLanguage);
 await startFresh(app);
 check(app.state.draft!==inProgress&&app.state.draft.name==='','Confirmation replaces the draft');
 // A pending directory choice can be saved after a successful check in the wizard.
 for(const field of ['runs_dir','data_dir']){
  const before=app.state.baseline[field];
  app.state.preferences[field]='/new/destination';
  app.state.preview={preview_id:'checked-before-save',steps:[],results_dir:'/old/<runs>'};
  const step=app.state.step;app.state.step=3;
  check(app.renderNew().includes('/old/&lt;runs&gt;'),'The reviewed destination is escaped');
  app.state.step=step;
  await app.action('save-preferences',{});
  check(!app.state.preview,'Saving '+field+' retires the old plan even after a second review');
  app.state.preferences[field]=before;await app.action('save-preferences',{});
 }
 // A new experiment starts from saved defaults after any previous job outcome.
 const savedPreferences=JSON.parse(JSON.stringify(app.state.preferences)),savedBaseline=JSON.parse(JSON.stringify(app.state.baseline));
 app.state.preferences.scientific_settings={'snp-call':{max_depth:250}};app.state.preferences.execution={max_workers:2};await app.action('save-preferences',{});
 app.state.preferences.scientific_settings['snp-call'].max_depth=999;app.state.preferences.execution.max_workers=7;
 for(const status of ['succeeded','failed','interrupted']){
  app.state.jobs=[{id:'previous-'+status,status}];app.state.draft={...app.blankDraft(),name:'Previous '+status,caller:'tables',samples:[{id:'Previous',path:'/old/counts.txt',kind:'dnp-table'}],reference:'/old/ref.fa',branches:{DNP:['cpin'],SNP:['contamination']},resources:{DNP:{panel:'/old/panel.txt'},SNP:{panel:'/old/snps.txt'}},families:{cpin:[{id:'F',mother:'Previous',father:'Other',child:'Child'}],cpi:[]}};
  app.state.draft.scientific_settings['snp-call'].max_depth=42;app.state.draft.execution.max_workers=8;
  app.state.step=3;app.state.source='tables';app.state.sampleKind='dnp-table';app.state.preview={preview_id:'old'};app.state.error='old error';element('modal-root').innerHTML='old modal';
  await startFresh(app);
  check(app.state.view==='new'&&JSON.stringify(app.state.draft)===JSON.stringify(app.blankDraft()),'New experiment clears all experiment inputs after '+status);
  check(app.state.step===0&&app.state.source==='bam'&&app.state.sampleKind==='bam'&&app.state.preview===null&&app.state.error===''&&element('modal-root').innerHTML==='','New experiment clears wizard and modal state after '+status);
  check(app.state.draft.scientific_settings['snp-call'].max_depth===250&&app.state.draft.execution.max_workers===2,'New experiment retains saved defaults, not last run or unsaved overrides after '+status);
 }
 // The service saves 3 while the user edits 6. A second session also changes memory.
 const saveHandler=handlers['preferences.save'];
 let finishSave;
 handlers['preferences.save']=({preferences})=>new Promise(resolve=>{
  finishSave=()=>resolve({...preferences,execution:{...preferences.execution,memory_mb:512}});
 });
 app.state.preferences.execution.max_workers=3;
 const inflight=app.action('save-preferences',{});
 await tick();
 app.state.preferences.execution.max_workers=6;
 finishSave();await inflight;
 check(app.state.preferences.execution.max_workers===6&&app.state.preferences.execution.memory_mb===512&&
       app.state.baseline.execution.max_workers===3,'A delayed save preserves both an unsaved edit and an unrelated merged field');
 handlers['preferences.save']=saveHandler;
 await app.action('save-preferences',{});
 check(app.state.baseline.execution.max_workers===6,'The pending edit is preserved by the next save');
 // The catalog must display the merged values as well as an edit made during the save.
 await app.action('edit-defaults',{});
 app.state.catalogModule='cpin';
 app.onValue({dataset:{parameter:'cpin|min_coverage|defaults'},value:'13',type:'text'});
 handlers['preferences.save']=({preferences})=>new Promise(resolve=>{
  const scientific_settings=preferences.scientific_settings;
  finishSave=()=>resolve({...preferences,scientific_settings:{...scientific_settings,cpin:{...scientific_settings.cpin,log_cpi_upper:7.5}}});
 });
 const savingDefaults=app.action('save-preferences',{});
 await tick();
 app.onValue({dataset:{parameter:'cpin|min_coverage|defaults'},value:'16',type:'text'});
 finishSave();await savingDefaults;
 const catalog=element('main').innerHTML;
 check(catalog.includes('data-parameter="cpin|log_cpi_upper|defaults" value="7.5"')&&
       catalog.includes('data-parameter="cpin|min_coverage|defaults" value="16"')&&
       app.blankDraft().scientific_settings.cpin.log_cpi_upper===7.5&&app.blankDraft().scientific_settings.cpin.min_coverage===13,
       'Catalog refreshes merged defaults and preserves later edits separately from saved defaults');
 handlers['preferences.save']=saveHandler;
 app.state.catalogModule='all';
 app.state.preferences=savedPreferences;app.state.baseline=savedBaseline;await startFresh(app);
 // Named profiles contain scientific and execution settings, and never the experiment inputs.
 const personalDepth=app.state.draft.scientific_settings['snp-call'].max_depth;
 const profileName='Profilo <A>';
 app.state.preferences.runs_dir='/unsaved';
 app.state.draft.samples=[{id:'P',kind:'bam',path:'/private/P.bam'}];
 chooseSex(true);
 setFetalValue('a_threshold','0.65');setFetalValue('min_autosomal_sites','37');
 chooseSex(false);
 check(!app.submittedDraft().scientific_settings['fetal-sex'],'A disabled module stays out of the analysis');
 app.state.draft.scientific_settings['snp-call'].max_depth=117;
 app.state.draft.execution.performance_diagnostics=true;
 await app.action('new-profile',{});element('profile-name').value=' Profilo   <A> ';
 await app.action('save-profile',{});
 let profile=app.state.baseline.parameter_profiles[profileName];
 check(app.state.profileChoice===profileName,'Profile names use the same whitespace as the selection list');
 check(profile.scientific_settings['fetal-sex'].a_threshold===0.65&&profile.scientific_settings['fetal-sex'].min_autosomal_sites===37,
       'Disabling fetal sex keeps both edited thresholds and filters in the saved profile');
 check(profile.scientific_settings['snp-call'].max_depth===117&&!('performance_diagnostics' in profile.execution)&&!JSON.stringify(profile).includes('/private'),'Profile saves only scientific and execution settings');
 check(app.state.preferences.runs_dir==='/unsaved'&&app.state.baseline.runs_dir!=='/unsaved','Saving a profile preserves unrelated unsaved preferences without persisting them');
 app.state.draft.scientific_settings['snp-call'].max_depth=200;
 await app.action('apply-profile',{});
 check(app.state.draft.scientific_settings['snp-call'].max_depth===117&&app.state.draft.execution.performance_diagnostics&&app.state.draft.samples[0].id==='P','Applying a profile preserves the current experiment and resets its parameters');
 app.state.draft.scientific_settings['snp-call'].max_depth=201;
 await app.action('new-profile',{});element('profile-name').value=profileName;
 await app.action('save-profile',{});
 check(element('modal-root').innerHTML.includes('confirm-save-profile')&&profile.scientific_settings['snp-call'].max_depth===117,'Saving an existing name requires confirmation before replacement');
 handlers['preferences.save']=({baseline,profile_name})=>{
  check(profile_name===profileName,'Explicit saves identify the exact profile under review');
  return baseline;
 };
 await assert.rejects(app.action('confirm-save-profile',{name:profileName}),error=>error.code==='preferences_conflict');
 check(!element('toast').textContent&&app.state.draft.scientific_settings['snp-call'].max_depth===201&&
       app.state.baseline.parameter_profiles[profileName]===profile,'A mismatched reply cannot confirm a profile save');
 handlers['preferences.save']=saveHandler;
 await app.action('new-profile',{});element('profile-name').value=profileName;
 await app.action('save-profile',{});
 await app.action('confirm-save-profile',{name:profileName});
 app.onValue({dataset:{preference:'default_profile'},type:'select-one',value:profileName});
 await app.action('save-preferences',{});await app.action('new-experiment',{});
 check(app.state.draft.scientific_settings['snp-call'].max_depth===201&&!app.state.draft.execution.performance_diagnostics&&!app.state.draft.samples.length,'New experiment uses the designated profile without old samples');
 check(app.normalizeDraft({scientific_settings:{}}).scientific_settings['snp-call'].max_depth===personalDepth,'Reopening a legacy draft does not apply a subsequently designated profile');
 await app.action('remove-profile',{name:profileName});
 check(element('modal-root').innerHTML.includes('confirm-remove-profile')&&element('modal-root').innerHTML.includes('&lt;A&gt;'),'Deletion confirmation escapes the profile name');
 await app.action('confirm-remove-profile',{name:profileName});
 check(!app.state.baseline.default_profile&&app.blankDraft().scientific_settings['snp-call'].max_depth===personalDepth&&app.state.draft.scientific_settings['snp-call'].max_depth===201,'Deleting the default profile restores personal defaults for future experiments only');
 // Existing names remain independently addressable, including aliases of the defaults.
 const originalProfiles=app.state.baseline.parameter_profiles;
 const profileLanguage=env.NewPatI18n.language;
 app.state.step=2;
 for(const lang of ['it','en']){
  env.NewPatI18n.setLanguage(lang);
  const title=env.NewPatI18n.t('personalDefaults');
  app.state.baseline.parameter_profiles={[title]:profile,'Trial  1':profile,'Trial 1':profile};
  const picker=app.renderNew().match(/<select id="parameter-profile"[^>]*>(.*?)<\/select>/)[1];
  const options=new Map([...picker.matchAll(/<option value="([^"]*)"[^>]*>([^<]+)<\/option>/g)]
   .map(([,value,label])=>[value,label.replace(/\s+/g,' ')]));
  check(options.get('')===title&&options.has(title)&&options.has('Trial  1')&&options.has('Trial 1')&&
        new Set(options.values()).size===4,'All existing profile names stay distinct '+lang);
  await app.action('new-profile',{});element('profile-name').value='Trial  1';
  await app.action('save-profile',{});
  check(element('modal-root').innerHTML.includes(options.get('Trial  1'))&&
        element('modal-root').innerHTML.includes('data-name="Trial  1"'),'Confirm the exact legacy profile '+lang);
  await app.action('close-modal',{});
  await app.action('new-profile',{});element('profile-name').value='Trial   1';
  await app.action('save-profile',{});
  check(element('toast').textContent===env.NewPatI18n.t('ambiguousProfile')&&
        Object.keys(app.state.baseline.parameter_profiles).length===3,'Do not guess which matching profile to replace '+lang);
 }
 app.state.step=0;app.state.baseline.parameter_profiles=originalProfiles;
 env.NewPatI18n.setLanguage(profileLanguage);
 const originalDialog=handlers['dialog.open'];
 for(const picker of ['samples','reference','resource.DNP.panel']){
  const pending=defer();handlers['dialog.open']=()=>pending.promise;
  const choosing=app.action(picker==='samples'?'add-samples':'choose-path',picker==='samples'?{}:{key:picker,filter:'fasta'});await tick();
  await startFresh(app);const fresh=app.state.draft;pending.resolve({paths:['/old/late.bam']});await choosing;
  check(app.state.draft===fresh&&JSON.stringify(fresh)===JSON.stringify(app.blankDraft()),'Late '+picker+' picker cannot repopulate a new experiment');
 }
 const cancelledDialog=defer();handlers['dialog.open']=()=>cancelledDialog.promise;const choosingCancelled=app.action('add-samples',{});await tick();await startFresh(app);cancelledDialog.reject(new Error('Old picker failed'));await choosingCancelled;check(app.state.error==='','Late dialog failure does not contaminate the new experiment');handlers['dialog.open']=originalDialog;
 for(const fails of [false,true]){
  const pending=defer();handlers['plan.preview']=()=>pending.promise;const validating=app.action('validate-plan',{});await tick();await startFresh(app);
  if(fails)pending.reject(new Error('Old validation failed'));else pending.resolve({preview_id:'old-preview'});await validating;
  check(app.state.preview===null&&app.state.error==='','Late validation '+(fails?'failure':'success')+' is discarded after a new experiment');
 }
 handlers['plan.preview']=originalPreview;
 for(const operation of ['reuse-run','prepare-module']){
  const method=operation==='reuse-run'?'run.reuse':'run.prepare',previousHandler=handlers[method],pending=defer();handlers[method]=()=>pending.promise;
  const loading=app.action(operation,{id:'run-1',module:'cpin'});await tick();await startFresh(app);pending.resolve({name:'Old restored run',samples:[{id:'Old',path:'/old.bam',kind:'bam'}]});await loading;
  check(app.state.view==='new'&&app.state.draft.name===''&&app.state.draft.samples.length===0,'Late '+operation+' cannot replace an explicitly new experiment');handlers[method]=previousHandler;
 }
 const originalStart=handlers['analysis.start'],pendingStart=defer();handlers['analysis.start']=()=>pendingStart.promise;app.state.preview={preview_id:'starting'};const starting=app.action('start-analysis',{});await tick();await startFresh(app);pendingStart.resolve({id:'accepted-old',status:'running',run_id:'run-1'});await starting;
 check(app.state.view==='new'&&app.state.draft.name===''&&app.state.jobs.some(job=>job.id==='accepted-old'),'Late accepted start records the job without replacing the new experiment');handlers['analysis.start']=originalStart;
 await useArchiveDraft(app,'reuse-run',{id:'run-1'});check(app.state.draft.name==='Copy'&&app.state.draft.reference==='/ref.fa'&&app.state.draft.samples[0].id==='A','Deliberate rerun still retains the recorded configuration');
 await useArchiveDraft(app,'prepare-module',{module:'cpin'});check(app.state.draft.name==='Additional analysis'&&app.state.draft.families.cpin[0].id==='F'&&app.state.step===1,'Deliberate additional analysis still retains input and family configuration');
 handlers['runs.open_directory']=()=>({opened:true});handlers['diagnostics.export']=()=>({path:'/exports/diagnostics.zip',files:4,omitted:[]});
 await app.loadRun('run-1');check(element('main').innerHTML.includes('data-action="open-run-directory"')&&element('main').innerHTML.includes('data-action="export-diagnostics"'),'Run folder and diagnostic export are visible from the experiment');
 await app.action('open-run-directory',{id:'run-1'});check(requests.at(-1).method==='runs.open_directory'&&requests.at(-1).params.run_id==='run-1','Open folder passes the selected run identity');
 await app.action('export-diagnostics',{id:'run-1'});check(requests.at(-1).params.run_id==='run-1'&&element('toast').textContent==='Diagnostic archive saved.','Run diagnostics are scoped to the selected experiment');
 await app.navigate('environment');check(element('main').innerHTML.includes('data-action="export-diagnostics"'),'Environment offers diagnostic export before any experiment');await app.action('export-diagnostics',{});check(requests.at(-1).method==='diagnostics.export'&&Object.keys(requests.at(-1).params).length===0,'Environment diagnostic export cannot accidentally attach a previously selected run');
 handlers['diagnostics.export']=()=>({cancelled:true});element('toast').textContent='unchanged';await app.action('export-diagnostics',{});check(element('toast').textContent==='unchanged','Cancelled diagnostic save does not claim success');
 await app.navigate('igv');app.state.igv={reference:{fasta:'',index:''},tracks:[],loaded:false,locus:'all'};
 check(app.renderIgvNavigation().includes('Select the FASTA genome'),'Empty IGV guidance identifies the missing reference');app.state.igv.reference.fasta='/ref.fa';check(app.renderIgvNavigation().includes('Open the files'),'Selected reference must be opened before navigation');
 await app.action('igv-load',{});check(app.state.igv.loaded&&app.renderIgvNavigation().includes('The reference is open'),'Reference-only viewing remains valid and explains how to add sample reads');
 app.state.igv.tracks=[{path:'/new.bam'}];check(app.renderIgvNavigation().includes('The reference is open'),'Unapplied BAM selection cannot masquerade as loaded reads');
 await app.action('igv-load',{});app.state.igv.navigation={wholeGenome:true};check(app.renderIgvNavigation().includes('under 100,000 bases'),'Loaded alignment at whole-genome scale shows zoom instructions');app.state.igv.navigation={start:1,end:100,wholeGenome:false};check(app.renderIgvNavigation().includes('If no reads appear'),'Narrow region guidance does not invent absent coverage');
 app.state.igv.loadedSources.tracks=[{path:'/sample.CRAM'}];check(!app.renderIgvNavigation().includes('The reference is open'),'CRAM is recognised as an alignment');
 check(htmlSource.includes('<title>NewPat</title>')&&element('breadcrumb').textContent.startsWith('NewPat / '),'Visible shell and breadcrumb use the NewPat name');
 check(Object.values(env.NewPatI18n.strings).every(pair=>pair.every(value=>!value.includes('NIPAT'))),'All UI translations use the new product name');
 app.state.run={...run,version:'0.8.99'};app.state.runTab='provenance';check(app.renderRun().includes('Application version</dt><dd>0.8.99'),'Historical provenance keeps its recorded version without assigning a new historical brand');
 // Interactive scientific curves use original rows, offline, with mouse and keyboard details.
 for(const name of ['001','1','NA','NaN','TRUE','FALSE','M:F']){
  check(app.resultCell(name,{key:'Cutoff'})===name,'Panel identifiers preserve literal text: '+name);
 }
 const closeTicks=app.curveChart({...prenatal,rows:[{Iteration:'1',log_CPI:'4.0002'},{Iteration:'2',log_CPI:'4.0004'}]});
 const labels=[...closeTicks.matchAll(/<text x="75" [^>]+text-anchor="end"[^>]*>([^<]+)<\/text>/g)].slice(0,5).map(match=>match[1]);
 check(labels.length===5&&new Set(labels).size===5&&labels.every(v=>Number(v)>4&&Number(v)<4.001),
       'Distinct log ticks on a narrow-range separate curve');
 const prenatalMarkup=app.curveChart(prenatal);
 const annotated={...prenatal,file:{...prenatal.file,median_fetal_reads:3}};
 const withMedian=app.curveChart(annotated,'combined');
 check((app.curveChart(annotated).match(/class="curve-median"/g)||[]).length===2 &&
       withMedian.includes('class="curve-median" x1="370" x2="370"') &&
       withMedian.includes('Rounded median fetal read count · 3'),
       'The recorded prenatal median is marked on both individual panels and at its threshold on the combined chart');
 check(!prenatalMarkup.includes('curve-median') &&
       !app.curveChart({...prenatal,file:{median_fetal_reads:20}}).includes('curve-median'),
       'Absent and off-page thresholds never invent a median at the page midpoint');
 check((prenatalMarkup.match(/data-curve-chart=/g)||[]).length===2&&prenatalMarkup.includes('Minimum fetal reads')&&prenatalMarkup.includes('Site counts'),'Prenatal CPI separates logarithmic evidence and site counts with correct threshold meaning');
 check(!prenatalMarkup.includes('class="curve-line"')&&!prenatalMarkup.includes('class="site-curve-line"'),'Prenatal points do not interpolate between recorded thresholds');
 check(prenatalMarkup.includes('aria-describedby=')&&prenatalMarkup.includes('tabindex="0"')&&prenatalMarkup.includes('arrow keys'),'Curve detail has keyboard guidance and accessible focus targets');
 check(prenatalMarkup.includes('Missing, non-finite values')&&!prenatalMarkup.includes('cy="NaN"'),'Missing and infinite plot values are omitted with an explicit explanation');
 const exact=app.curvePointDetails(prenatal,prenatal.rows[0],app.curveDefinition(prenatal));check(exact.includes('-3.123456789012345')&&exact.includes('0.0007525631256789'),'HTML detail preserves original precision without recalculating CPI');
 const chartId=/data-curve-chart="([^"]+)"/.exec(prenatalMarkup)[1],focusPoints=[];
 const curveContainer={dataset:{curveChart:chartId},querySelectorAll:()=>focusPoints,getBoundingClientRect:()=>({left:0,top:0,width:740}),closest:()=>curveContainer};
 for(let index=0;index<2;index++)focusPoints.push({dataset:{curvePoint:String(index)},attributes:{},classList:{toggle(){}},setAttribute(key,value){this.attributes[key]=value},getBoundingClientRect:()=>({left:100+index*20,bottom:100}),closest(selector){return selector==='[data-curve-point]'?this:selector==='[data-curve-chart]'?curveContainer:null},focus(){document.activeElement=this;events.focusin.forEach(callback=>callback({target:this}))},contains:()=>false});
 const curveMouse=(type,index)=>(events[type]||[]).forEach(callback=>callback({type,target:focusPoints[index],clientX:110,clientY:95}));
 curveMouse('mouseover',0);curveMouse('mousemove',0);
 check(element(chartId+'-tooltip').hidden===false&&element(chartId+'-tooltip').innerHTML.includes('-3.123456789012345'),'Mouse hover opens an actual HTML tooltip with exact prenatal values');
 let keyPrevented=false;events.keydown.forEach(callback=>callback({target:focusPoints[0],key:'ArrowRight',preventDefault(){keyPrevented=true}}));
 check(keyPrevented&&document.activeElement===focusPoints[1]&&element(chartId+'-tooltip').innerHTML.includes('Minimum fetal reads: 3'),'Arrow navigation focuses the next recorded threshold and updates details');
 check(focusPoints[0].attributes.tabindex==='-1'&&focusPoints[1].attributes.tabindex==='0','Chart has one tab stop while all recorded points remain keyboard-accessible');
 // Scrolling can move the chart under a stationary mouse without a mousemove.
 curveMouse('mouseout',0);curveMouse('mouseover',0);
 const curveTip=element(chartId+'-tooltip');
 check(!curveTip.hidden&&curveTip.innerHTML.includes('Minimum fetal reads: 3')&&focusPoints[1].attributes.tabindex==='0','Stationary pointer cannot replace the keyboard selection after scrolling');
 curveMouse('mousemove',0);
 check(curveTip.innerHTML.includes('Minimum fetal reads: 2')&&focusPoints[0].attributes.tabindex==='0','Moving the mouse intentionally returns control to the hovered point');
 curveMouse('mouseout',0);
 check(curveTip.hidden,'Leaving a pointer-selected point closes its detail');
 events.keydown.forEach(callback=>callback({target:focusPoints[1],key:'Home',preventDefault(){}}));check(document.activeElement===focusPoints[0],'Home returns to the first recorded point');
 events.keydown.forEach(callback=>callback({target:focusPoints[0],key:'End',preventDefault(){}}));check(document.activeElement===focusPoints[1],'End reaches the last recorded point');
 events.keydown.forEach(callback=>callback({target:focusPoints[1],key:'Escape',preventDefault(){}}));check(element(chartId+'-tooltip').hidden===true,'Escape closes the chart tooltip');
 curveMouse('mouseover',1);
 check(curveTip.hidden,'A layout change cannot reopen a dismissed tooltip without mouse movement');
 const postnatal={...tables.curve,file:{id:'postnatal',name:'family_curve.tsv'},columns:[...tables.curve.columns,{key:'Matching_sites',label:'Matching sites'},{key:'Mismatching_sites',label:'Mismatching sites'}],rows:tables.curve.rows.map(row=>({...row,Matching_sites:'2',Mismatching_sites:'1'})),total:3,has_more:false};
 check(app.curveDefinition(postnatal)===null&&!app.renderCurve(postnatal).includes('data-action="export-curve"')&&
       !app.curveChart(postnatal,'combined').includes('interactive-curve'),
       'Complete legacy postnatal intervals cannot be displayed or exported as an interactive chart');
 check(app.curveDefinition({...prenatal,file:{module:'cpin'}})===null,
       'Postnatal data cannot be rendered even with prenatal column names');
 check(app.curveChart({columns:[{key:'x'},{key:'y'}],rows:[{x:'1',y:'2'}]}).includes('does not contain a recognised CPI curve'),'Unknown scientific schemas are not guessed');
 const corrupt={...prenatal,rows:[{Iteration:'-1',log_CPI:'10'},{Iteration:'2.5',log_CPI:'0'},{Iteration:'<script>',log_CPI:'1'}]};const corruptMarkup=app.curveChart(corrupt);check(!corruptMarkup.includes('data-curve-point=')&&!corruptMarkup.includes('<script>')&&corruptMarkup.includes('not plotted'),'Invalid thresholds cannot fabricate points or inject chart markup');
 const combinedPrenatal=app.curveChart(prenatal,'combined'),prenatalScale=app.combinedCurveScale(prenatal,app.curveDefinition(prenatal));
 check((combinedPrenatal.match(/data-curve-chart=/g)||[]).length===1&&combinedPrenatal.includes('curve-right-label')&&combinedPrenatal.includes('share a numeric scale'),'Combined prenatal view has labelled left/right axes with original identity scaling');
 check(prenatalScale.high===12&&prenatalScale.low===-3.123456789012345,'Negative prenatal log CPI remains on the original shared numeric scale');
 check(combinedPrenatal.includes('fill:#000000')&&combinedPrenatal.includes('fill:#008A38')&&combinedPrenatal.includes('fill:#C46B00')&&combinedPrenatal.includes('stroke-dasharray="5 3"'),'Combined view preserves black log CPI, green matching and dashed orange mismatching series');
 check([...new Set([...combinedPrenatal.matchAll(/data-curve-series="([^"]+)"/g)].map(match=>match[1]))].sort().join(',')==='Mismatch,NotMismatch,log_CPI','Combined prenatal plot contains exactly the three source series');
 const withGap={...prenatal,rows:[prenatal.rows[0],{...prenatal.rows[1],Iteration:'8'}]};check(!app.curveChart(withGap,'combined').includes('class="curve-connector"'),'Combined prenatal connections never bridge unrecorded integer thresholds');
 const unevenThresholds={...prenatal,rows:[prenatal.rows[0],{...prenatal.rows[1],Iteration:'10001'},{...prenatal.rows[2],Iteration:'10020'}]};
 const unevenMarkup=app.curveChart(unevenThresholds,'combined');
 check(unevenMarkup.includes('>10,020</text>')&&!unevenMarkup.includes('>10,001</text>')&&
       unevenMarkup.includes('Minimum fetal reads: 10001'),'Uneven threshold labels avoid overlap without removing recorded points');
 const originalCurves=handlers['runs.curve'],originalCpiCurveIds=overview.modules[1].entries[0].curve_file_ids;
 overview.modules[1].entries[0].curve_file_ids=['prenatal'];const manyCurveRows=Array.from({length:1005},(_,index)=>({...prenatal.rows[0],Iteration:String(index+1),log_CPI:String(index/10)}));
 checkCurveNavigation(app.curveChart({...prenatal,rows:manyCurveRows.slice(0,1000),total:1000},'combined'));
 handlers['runs.curve']=params=>params.file_id==='prenatal'?{...prenatal,file:{...prenatal.file,median_fetal_reads:1003},rows:manyCurveRows,total:1005}:originalCurves(params);
 await app.loadRun('run-1');await app.action('result-module',{module:'cpi|DNP'});
 check(requests.some(request=>request.method==='runs.curve'&&request.params.run_id==='run-1'&&request.params.file_id==='prenatal'),'CPI entry loads the scoped complete curve endpoint');
 check(element('main').innerHTML.includes('curve-right-label')&&(element('main').innerHTML.match(/data-curve-chart=/g)||[]).length===1,
       'The three recorded prenatal series initially appear together');
 await app.action('curve-mode',{id:'prenatal',mode:'separate'});
 check((element('main').innerHTML.match(/data-curve-chart=/g)||[]).length===2,'Separate prenatal charts remain available');
 await app.action('curve-mode',{id:'prenatal',mode:'combined'});check((element('main').innerHTML.match(/data-curve-chart=/g)||[]).length===1&&app.state.curveModes.prenatal==='combined','Combined-view action switches the real result page without modifying source rows');await app.action('curve-mode',{id:'prenatal',mode:'separate'});check((element('main').innerHTML.match(/data-curve-chart=/g)||[]).length===2,'Separate views remain selectable after using the combined plot');
 check(app.state.curves[0].rows.length===1005&&element('main').innerHTML.includes('1–1,000 / 1,005'),'Curve page reports its exact displayed range without downsampling');
 check(element('main').innerHTML.includes('Go to median')&&!element('main').innerHTML.includes('class="curve-median"'),
       'The viewer offers navigation to the page containing the recorded median');
 await app.action('curve-page',{id:'prenatal',page:'1'});check(element('main').innerHTML.includes('1,001–1,005 / 1,005')&&(element('main').innerHTML.match(/data-curve-point=/g)||[]).length===10,'Remaining thresholds are available on the next page for both plots');
 check(element('main').innerHTML.includes('class="curve-median"')&&element('main').innerHTML.includes('data-action="export-curve"'),
       'The median and HTML export are available on the second chart page');
 handlers['curves.export']=()=>({cancelled:true});
 element('toast').textContent='unchanged';
 await app.action('export-curve',{id:'prenatal'});
 check(requests.at(-1).method==='curves.export'&&JSON.stringify(requests.at(-1).params)===JSON.stringify({run_id:'run-1',file_id:'prenatal'}) &&
       element('toast').textContent==='unchanged','A cancelled HTML save passes only the selected source identity and shows no success message');
 handlers['curves.export']=()=>({name:'chart.html'});
 await app.action('export-curve',{id:'prenatal'});
 check(element('toast').textContent==='Interactive HTML chart saved.','Native HTML export confirms a completed save');
 check(element('main').innerHTML.includes('data-action="export-file"')&&element('main').innerHTML.includes('data-action="open-file"'),'Interactive plots retain original table access and exports');
 handlers['runs.curve']=()=>Promise.reject(new Error('Curve exceeds the display limit; open original PDF.'));await app.action('result-module',{module:'cpi|DNP'});
 check(element('main').innerHTML.includes('Curve exceeds the display limit')&&element('main').innerHTML.includes('log₁₀(CPI) alla soglia mediana di letture fetali')&&element('main').innerHTML.includes('0.6'),'Unavailable interactive curve shows its reason while the summary remains accessible');
 handlers['runs.curve']=originalCurves;overview.modules[1].entries[0].curve_file_ids=originalCpiCurveIds;
 // Page navigation is independent of IGV's genomic region history.
 await app.navigate('home');check(element('page-back').hidden,'Back control hidden at the workspace root');
 await app.navigate('archive');await app.loadRun('run-1');
 const snpGroup=overview.modules[0];app.state.overview={modules:[snpGroup]};app.render();
 check((element('main').innerHTML.match(/class="module-card"/g)||[]).length===1&&element('main').innerHTML.includes('data-module="snp-call|SNP"'),'Only the executed SNP caller is a result card');
 await app.action('result-module',{module:'snp-call|SNP'});app.state.tableSearch='0/1';await app.loadTable(0);
 await app.changeLanguage('it');
 check(app.state.module==='snp-call|SNP'&&app.state.tableSearch==='0/1'&&app.state.table.matched===1,'Changing language preserves the exact filtered SNP result');
 await app.action('open-file',{id:'calling'});await app.action('row-details',{file:'calling',row:'1'});
 check(element('modal-root').innerHTML.includes('data-action="back-to-table"'),'Site opened from original table has a route back to that table');
 await app.action('back-to-table',{});check(app.state.modalTable.file.id==='calling'&&element('modal-root').innerHTML.includes('class="table result-table"'),'Original table remains open at the same page');
 await app.action('run-igv',{locus:'chr1:100-100'});await app.action('page-back',{});
 check(app.state.view==='archive'&&app.state.module==='snp-call|SNP'&&app.state.tableSearch==='0/1'&&app.state.table.matched===1&&app.state.modalTable.file.id==='calling','Back from IGV restores the selected SNP module, filtered sites and source table');
 await app.action('close-modal',{});await app.action('page-back',{});check(app.state.run?.id==='run-1'&&app.state.module===null,'Back from module returns to this experiment overview');
 await app.action('page-back',{});check(app.state.view==='archive'&&!app.state.run,'Back from overview returns to the archive list');
 await app.action('page-back',{});check(app.state.view==='home','Back from archive returns to workspace');
 await startFresh(app);const wizard=app.state.draft;wizard.name='Draft to keep';wizard.samples=[{id:'A',kind:'snp-pileup',path:'/reads.txt'}];wizard.caller='snp';await app.action('step',{index:2});
 await app.navigate('settings');await app.action('edit-defaults',{});app.state.catalogSearch='deliberately unmatched';await app.action('page-back',{});await app.action('page-back',{});
 check(app.renderNew().includes('data-parameter="snp-call|other_fraction_max|draft"'),'Catalog search leaves wizard parameters visible');
 check(app.state.draft===wizard&&app.state.step===2&&!app.renderNew().includes('data-execution="dnp_block_mib|draft"'),'Returning to the wizard preserves its SNP draft and omits inapplicable DNP-only execution settings');
 for(const scope of ['draft','defaults']){
  const edit=value=>app.onValue({dataset:{parameter:'snp-call|excluded_flags|'+scope},type:'text',value});
  const toggle=checked=>app.onValue({dataset:{flag:'snp-call|8|'+scope},type:'checkbox',checked});
  const target=(scope==='draft'?wizard:app.state.preferences).scientific_settings;
  const previous=target['snp-call'];
  target['snp-call']={...previous};
  for(const [text,expected] of [['20e','20e'],['',null],['4,5',4.5],['-1',-1],['65536',65536],['4294967296',4294967296]]){
   edit(text);toggle(true);toggle(false);
   check(target['snp-call'].excluded_flags===expected,'A stale flag event cannot rewrite '+scope+' mask '+text);
  }
  edit('0');toggle(true);
  check(target['snp-call'].excluded_flags===8,'Flag editing resumes at the lower mask bound '+scope);
  edit('65535');toggle(false);
  check(target['snp-call'].excluded_flags===65527,'Clearing one flag preserves other bits at the upper mask bound '+scope);
  if(previous===undefined)delete target['snp-call'];else target['snp-call']=previous;
 }
 const priorSnpBranches=wizard.branches.SNP;
 wizard.scientific_settings['dnp-call'].max_depth=-1;
 wizard.scientific_settings['snp-call'].min_base_quality=-1;
 wizard.execution.dnp_r_workers=0;
 wizard.scientific_settings.cpi.log_cpi_upper=-10;
 const activeDraft=app.submittedDraft();
 check(!('dnp-call' in activeDraft.scientific_settings)&&!('cpi' in activeDraft.scientific_settings)&&
       !('min_base_quality' in activeDraft.scientific_settings['snp-call'])&&!('dnp_r_workers' in activeDraft.execution),
       'Inapplicable modules, pileup options and resource fields stay out of an SNP pileup plan');
 check(wizard.scientific_settings['dnp-call'].max_depth===-1&&wizard.execution.dnp_r_workers===0&&
       wizard.scientific_settings.cpi.log_cpi_upper===-10,'Disabled modules retain their local drafts');
 wizard.scientific_settings.cpi.log_cpi_upper=4;
 wizard.branches.SNP=['cpi','cpin'];
 const limitsPage=app.renderNew();
 const coverage=value=>app.onValue({dataset:{parameter:'cpin|min_coverage|draft'},type:'text',value});
 for(const value of ['20e','4,1.3','1,2,3','0x14','1e400','2e-500',' ']){
  coverage(value);
  check(app.submittedDraft().scientific_settings.cpin.min_coverage===value,
        'Invalid numeric text reaches validation as invalid text, never an omitted value '+value);
 }
 coverage('2e1');check(app.submittedDraft().scientific_settings.cpin.min_coverage===20,'Complete exponents are valid');
 coverage('');check(app.submittedDraft().scientific_settings.cpin.min_coverage===null,'A deliberate empty value is optional');
 for(const value of ['4.1','4,1']){
  app.onValue({dataset:{parameter:'cpin|log_cpi_upper|draft'},type:'text',value});
  check(app.submittedDraft().scientific_settings.cpin.log_cpi_upper===4.1,'Decimal separator preserved '+value);
 }
 for(const module of ['cpi','cpin'])for(const key of ['log_cpi_exclude_at_lower','log_cpi_include_at_upper']){
  check(limitsPage.includes('data-parameter="'+module+'|'+key+'|draft"')&&wizard.scientific_settings[module][key]===false,
        'CPI endpoint is configurable and initially inconclusive '+module+' '+key);
 }
 app.onValue({dataset:{parameter:'cpi|log_cpi_exclude_at_lower|draft'},type:'checkbox',checked:true});
 app.onValue({dataset:{parameter:'cpin|log_cpi_include_at_upper|draft'},type:'checkbox',checked:true});
 const cpiSettings=app.submittedDraft().scientific_settings;
 check(cpiSettings.cpi.log_cpi_exclude_at_lower&&!cpiSettings.cpi.log_cpi_include_at_upper&&
       !cpiSettings.cpin.log_cpi_exclude_at_lower&&cpiSettings.cpin.log_cpi_include_at_upper,
       'CPI endpoints are submitted independently for each module');
 await app.action('reset-param',{scope:'draft',module:'cpi',key:'log_cpi_exclude_at_lower'});
 check(!wizard.scientific_settings.cpi.log_cpi_exclude_at_lower&&wizard.scientific_settings.cpin.log_cpi_include_at_upper,
       'Resetting the prenatal lower limit leaves the postnatal upper limit intact');
 wizard.branches.SNP=priorSnpBranches;
 await app.action('page-back',{});check(app.state.step===1&&app.state.draft.name==='Draft to keep','Back within the wizard keeps sample inputs intact');
 await checkResultReads(app);
 checkTranslations(app);
 const listBeforeFailure=handlers['runs.list'];handlers['runs.list']=()=>{throw new Error('Archive unavailable')};await app.boot();check(!document.documentElement.dataset.newpatReady&&element('main').innerHTML.includes('Impossibile caricare'),'Failed initial archive load cannot report native app readiness');handlers['runs.list']=listBeforeFailure;await app.boot();check(document.documentElement.dataset.newpatReady==='true','Retry bootstrap restores readiness only after successful render');
 await app.navigate('environment');
 for(const lang of ['it','en']){
  await app.changeLanguage(lang);
  const it=lang==='it';
  check(element('main').innerHTML.includes(it?'Salva dati di esempio':'Save example data'),'Offline example action in '+lang);
  handlers['examples.save']=()=>({path:'/output/<folder>/synthetic-trio'});
  await app.action('save-example-data',{});
  check(requests.at(-1).method==='examples.save'&&requests.at(-1).params.language===lang&&element('modal-root').innerHTML.includes('/output/&lt;folder&gt;/synthetic-trio'),'Example extraction reports the escaped destination in '+lang);
  await app.action('close-modal',{});
  handlers['examples.save']=()=>({cancelled:true});await app.action('save-example-data',{});
  check(!element('modal-root').innerHTML,'Cancel leaves the chooser without a success message in '+lang);
  const describe=(key,value,label=key,extra={})=>({key,value,label,available:value!=null,...extra});
  const selectOutcome=(module,kind,metrics,extra={})=>{
   const marker=module==='snp-call'?'SNP':'DNP';
   const entry={label:'Family <1>',summary:{kind,step_status:'succeeded',metrics,...extra}};
   app.state.run=run;app.state.runTab='results';app.state.entry=0;app.state.table=null;app.state.curves=[];
   app.state.overview={modules:[{module,marker,status:'succeeded',files:[],entries:[entry]}]};
   app.state.module=module+'|'+marker;
   return app.renderRun();
  };
  const gt=app.resultCell('0/1',{key:'GT'},true),expectedLabel=it?'Eterozigote':'Heterozygous';
  check(gt.includes('class="locus-genotype"')&&gt.includes('>0/1</span> '+expectedLabel),'Site detail shows the recorded genotype and meaning '+lang);
  check(!app.resultCell('NA',{key:'GT'}).includes('locus-genotype'),'Missing site call cannot look assigned '+lang);
  check(app.resultCell('-Inf',{key:'GL0'})==='-Inf'&&app.resultCell('NA',{key:'GL0'}).includes(it?'Non disponibile':'Not available'),
        'An impossible genotype retains its negative-infinite log likelihood; an unavailable likelihood is labelled separately '+lang);
  selectOutcome('fetal-sex','fetal_sex',[describe('Fetal_sex','F','Fetal sex',{values:{F:it?'Femminile':'Female'}})],
    {conclusion:{minimum_fraction_percent:'2.0',category:'descriptive',explanation:'2.5% ≥ 2%'}});
  app.state.overview.modules[0].entries[0].row={Fetal_sex:'Not classified'};
  const assessedSex=app.renderRun();
  check(assessedSex.includes(it?'Tabella originale dello script R':'Original R summary')&&
        assessedSex.includes(it?'Femminile':'Female')&&assessedSex.includes('Not classified'),
        'Desktop fetal assessment stays distinct from the original R table '+lang);
  const ratioOutcome=selectOutcome('fetal-sex','fetal_sex',[
   describe('Fetal_sex','Undetermined'),
   describe('Ratio_B','0.100000420877192','B',{values:{'0.100000420877192':it?'≈ 0,100000420877192':'≈ 0.100000420877192'}}),
   describe('Ratio_C','1.66666666666667','C',{values:{'1.66666666666667':it?'5/3 < 1,6666666666666667':'5/3 < 1.6666666666666667'}}),
  ]);
  check(ratioOutcome.includes(it?'≈ 0,100000420877192':'≈ 0.100000420877192')&&
        ratioOutcome.includes(it?'5/3 &lt; 1,6666666666666667':'5/3 &lt; 1.6666666666666667'),
        'Use and escape the supplied ratio labels without rounding to six decimal places '+lang);
  const precise=selectOutcome('cpi','prenatal_cpi',[describe('CPI_medianFF','4.0001')],{guide_band:{lower:'-4',upper:'4',position:'above'}});
  check(precise.includes(it?'>4,0001<':'>4.0001<')&&precise.includes('data-band="above"'),'Preserve additional precision in historical summaries '+lang);
  const affected=app.state.overview.modules[0].entries[0];
  affected.dnp_frequency_usage={file_id:'usage-1'};
  affected.summary.frequency_warning={label:'REF + ALT ≠ 1',value:'1 · 2'};
  const usage=app.renderRun();
  check(!precise.includes('REF + ALT ≠ 1')&&usage.includes('REF + ALT ≠ 1 · 1 · 2')&&
        usage.includes('data-action="open-file"')&&usage.includes('data-id="usage-1"'),
        'Frequency warning opens the selected family audit '+lang);
  const frequencyColumns=['chr','pos1','pos2','Ref_f.pop','Alt_f.pop','Frequency_delta','Used_at_median'].map(key=>({key}));
  check(app.shownColumns({columns:frequencyColumns}).length===7&&
        app.resultCell('+0.00000001',{key:'Frequency_delta'})===(it?'+0,00000001':'+0.00000001')&&
        app.resultCell('0,99999999',{key:'Ref_f.pop'})===(it?'0,99999999':'0.99999999'),
        'Frequency differences retain their sign and all original digits '+lang);
  const bounds={lower:'-2',upper:'7'};
  for(const [value,position] of [['-2.001','below'],['-2','at_lower'],['0','between'],['7','at_upper'],['7.001','above']]){
   const title=it?'INCONCLUSIVO':'INCONCLUSIVE';
   const html=selectOutcome('cpi','prenatal_cpi',[describe('CPI_medianFF',value)],{guide_band:{...bounds,position},conclusion:{title}});
   check(html.includes('data-band="'+position+'"')&&html.includes('[-2, 7]'),'Prenatal band and archived custom limits '+lang+' '+position);
   check(html.includes('data-cpi-verdict>'+title), 'Display the archived result classification '+lang);
   if(value==='0')check(html.includes(it?'>0,000<':'>0.000<'),'Prenatal zero remains numeric '+lang);
  }
  for(const [exclude_at_lower,include_at_upper,range] of [[true,false,'(-2, 7]'],[false,true,'[-2, 7)'],[true,true,'(-2, 7)']]){
   const html=selectOutcome('cpi','prenatal_cpi',[describe('CPI_medianFF','-2')],
                            {guide_band:{...bounds,position:'at_lower',exclude_at_lower,include_at_upper}});
   check(html.includes(range)&&!html.includes(it?'(incluso)':'(included)'), 'Custom CPI inconclusive interval '+range+' '+lang);
  }
  const noBand=selectOutcome('cpi','prenatal_cpi',[describe('CPI_medianFF','4')],{guide_band:null});
  check(!noBand.includes('data-band=')&&noBand.includes(it?'>4,000<':'>4.000<'),'Historical result without archived limits keeps only its numeric value '+lang);
  const none=it?'Non disponibile':'Not available';
  const missing=selectOutcome('cpi','prenatal_cpi',[describe('CPI_medianFF',null)]);
  check(missing.toLowerCase().includes(none.toLowerCase())&&!missing.includes('data-band='),'Missing prenatal output is distinct from zero '+lang);
  for(const module of ['dnp-call','snp-call']){
   const metrics=[describe('assigned','3'),describe('site_count','5'),describe('unassigned','2')];
   const caller=selectOutcome(module,'genotypes',metrics);
   check(caller.includes('>3 / 5<')&&caller.includes(it?'Siti con genotipo assegnato':'Sites with an assigned genotype')&&!caller.includes('data-band='),'Caller identifies per-sample genotypes '+lang+' '+module);
   const partial=selectOutcome(module,'genotypes',metrics,{step_status:'interrupted'});
   check(partial.includes(it?'Analisi incompleta':'Analysis incomplete')&&!partial.includes('>3 / 5<'),'Interrupted table cannot look complete '+lang+' '+module);
  }
  const postnatal=selectOutcome('cpin','postnatal_cpi',[describe('CPI','0.00355037213631891'),describe('Log10_CPI','-2.45')]);
  check(postnatal.includes(it?'0,00355037213631891':'0.00355037213631891')&&!postnatal.includes('data-band='),'Preserve postnatal linear index precision without prenatal guides '+lang);
  const scalar=selectOutcome('cpin','postnatal_cpi',[describe('CPI','10000'),describe('Log10_CPI','4')],{guide_band:{lower:'-4',upper:'4',position:'at_upper'}});
  check(scalar.includes('data-band="at_upper"')&&scalar.includes(it?'Intervallo di riferimento':'Reference interval')&&!scalar.includes(it?'arrotonda a tre decimali':'rounds to three decimal places'),'The scalar result band uses recorded bounds without rounding the postnatal log index '+lang);
  const overflow=selectOutcome('cpin','postnatal_cpi',[describe('CPI',null),describe('Log10_CPI','400')],{guide_band:{lower:'-4',upper:'4',position:'above'}});
  check(overflow.includes('>400<')&&overflow.includes('data-band="above"'),'A finite log estimate remains prominent when the linear CPI overflows '+lang);
  const mean=describe('mean_contamination','0.025',it?'Contaminazione media':'Mean contamination',{unit:'%',scale:100});
  const contamination=selectOutcome('contamination','contamination',[mean,describe('informative_sites','12')]);
  check(contamination.includes(it?'Contaminazione media':'Mean contamination')&&contamination.includes(it?'>2,5 %<':'>2.5 %<'),'Contamination is a mean displayed as a percentage '+lang);
  const entries=app.state.overview.modules[0].entries;
  for(const label of ['Family 2','Family 3','Family 4'])entries.push({...entries[0],label});
  app.state.module=null;
  const cards=app.renderRun();
  check((cards.match(/class="outcome-preview"/g)||[]).length===3&&cards.includes('Family &lt;1&gt;')&&cards.includes('Family 3')&&!cards.includes('Family 4')&&cards.includes(it?'Altri risultati nella scheda di analisi':'More results in the analysis tab'),'Module cards show named subjects and link to additional entries '+lang);
  const archiveGroup=app.state.overview.modules[0];
  archiveGroup.warnings=['output/<sample>: '+(it?'Riepilogo non verificabile':'Unverified summary')];
  const mixedCard=app.renderRun();
  check(mixedCard.includes('output/&lt;sample&gt;')&&mixedCard.includes('Family 3')&&mixedCard.includes('data-action="choose-report"'),
        'Archive overview shows a scoped warning alongside other reportable rows '+lang);
  archiveGroup.entries=[];
  archiveGroup.files=[{kind:'table'}];
  const rejectedCard=app.renderRun();
  check(rejectedCard.includes('output/&lt;sample&gt;')&&rejectedCard.includes('>'+env.NewPatI18n.t('noResults')+'<')&&
        !rejectedCard.includes('>'+env.NewPatI18n.t('available')+'<')&&!rejectedCard.includes('data-action="choose-report"'),
        'An archived summary that failed verification cannot be advertised as available '+lang);
 }
 // Verify the plan that crosses the RPC boundary when the user starts a family analysis.
 const pair = {id: 'pair', mother: 'M', father: 'F'};
 const trio = {id: 'trio', mother: 'M', father: 'F', child: 'C'};
 const resources = marker => ({
  panel: marker+'.tsv', popfreq: marker+'-freq.tsv', contamination_panel: marker+'-contamination.tsv',
  cpi_cutoffs: [{label: 'cutoff', path: marker+'-cutoff.tsv'}], cpin_panel: marker+'-post.tsv'
 });
 for (const caller of ['both', 'snp']) {
  await startFresh(app);
  Object.assign(app.state.draft, {
   name: 'Families', caller, samples: ['M','F','C'].map(id=>({id, kind:'bam', path:'/bam/'+id+'.bam'})),
   reference: '/ref/family.fa', reference_id: 'registered-fasta',
   families: {cpi:[pair], cpin:[trio]}, branches: {DNP:['cpi'], SNP:['cpin','contamination']},
   resources: {DNP:resources('DNP'), SNP:resources('SNP')}
  });
  handlers['plan.preview'] = params => ({...originalPreview(params), preview_id:'families-'+caller});
  const offset = requests.length;
  await app.action('start-analysis', {});
  const familyCalls = requests.slice(offset).filter(r=>['plan.preview','analysis.start'].includes(r.method));
  assert.deepEqual(familyCalls.map(r=>r.method), ['plan.preview', 'analysis.start']);
  assert.deepEqual(familyCalls[1].params, {preview_id:'families-'+caller});
  const sent = familyCalls[0].params.draft;
  const dnpIncluded = caller === 'both';
  assert.deepEqual(sent.families, {cpi:dnpIncluded?[pair]:[], cpin:[trio]});
  assert.deepEqual(sent.branches, {DNP:dnpIncluded?['cpi']:[], SNP:['cpin','contamination']});
  assert.deepEqual(sent.resources.DNP, dnpIncluded ? {
   panel:'DNP.tsv', popfreq:'DNP-freq.tsv', cpi_cutoffs:[{label:'cutoff', path:'DNP-cutoff.tsv'}]
  } : {});
  assert.deepEqual(sent.resources.SNP, {
   panel:'SNP.tsv', popfreq:'SNP-freq.tsv', contamination_panel:'SNP-contamination.tsv', cpin_panel:'SNP-post.tsv'
  });
  check(sent.reference === '/ref/family.fa' && sent.reference_id === 'registered-fasta',
        'Family analysis submits its registered FASTA and selected resources for '+caller);
 }
 handlers['plan.preview'] = originalPreview;
 // A reviewable demo uses the real preview/start boundary and explicit factory settings.
 const scientificDefaults=Object.fromEntries(Object.entries(settings.workflows).map(([module,workflow])=>
  [module,Object.fromEntries(Object.entries(workflow.parameters).map(([key,param])=>[key,param.default]))]));
 const demoDraft={
  name:'DNP and SNP demo',caller:'both',reference:'/demo/reference/synthetic.fa',
  samples:['mother','father','child'].map(id=>({id,kind:'bam',path:'/demo/alignments/'+id+'.bam'})),
  branches:{DNP:[],SNP:[]},resources:{DNP:{panel:'/demo/panels/dnp.tsv'},SNP:{panel:'/demo/panels/snp.tsv'}},
  families:{cpi:[],cpin:[]},scientific_settings:scientificDefaults,
  execution:{execution_mode:'auto',max_workers:null,cpus:null,memory_mb:null,pids_limit:null,dnp_block_mib:32,dnp_block_loci:64,input_hashes:'auto',performance_diagnostics:false}
 };
 app.state.baseline.execution={max_workers:11,performance_diagnostics:true};
 app.state.baseline.scientific_settings={'snp-call':{max_depth:17}};
 const personalDefaults=JSON.stringify(app.state.baseline);
 handlers['examples.demo']=()=>({draft:demoDraft});
 handlers['plan.preview']=p=>({preview_id:'demo-validated',steps:[],samples:p.draft.samples});
 for(const lang of ['it','en']){
  await app.changeLanguage(lang);
  await app.action('new-experiment',{});
  const personal=app.state.draft;
  app.onValue({dataset:{draft:'name'},type:'text',value:'Keep my draft'});
  await app.navigate('environment');
  const expected=lang==='it'?'Risultati attesi della demo':'Expected demo results';
  const section=element('main').innerHTML;
  check(section.includes(lang==='it'?'Apri demo':'Open demo')&&section.includes(expected)&&section.includes('96')&&section.includes('50'),'Demo entry and reference counts are available outside the experiment '+lang);
  const reqStart=requests.length;
  await app.action('open-demo',{});
  check(requests.length===reqStart&&element('modal-root').innerHTML.includes('confirm-open-demo'),'Opening demo asks before replacing a personal draft '+lang);
  await app.action('close-modal',{});
  check(app.state.draft===personal&&personal.name==='Keep my draft','Cancelling keeps the draft '+lang);
  await app.action('open-demo',{});
  await app.action('confirm-open-demo',{});
  const opened=requests.slice(reqStart);
  check(opened.some(r=>r.method==='examples.demo'&&r.params.language===lang)&&opened.some(r=>r.method==='plan.preview')&&!opened.some(r=>r.method==='analysis.start'),'Demo validates and awaits explicit Start '+lang);
  check(app.state.view==='new'&&app.state.step===3&&app.state.preview.preview_id==='demo-validated'&&element('main').innerHTML.includes(expected),'Demo opens the ordinary reviewed wizard '+lang);
  check(app.submittedDraft().samples.map(s=>s.id).join(',')==='mother,father,child'&&app.activeMarkers().join(',')==='DNP,SNP'&&JSON.stringify(app.state.baseline)===personalDefaults,'Demo settings and synthetic files leave saved preferences untouched '+lang);
  check(app.state.draft.scientific_settings['snp-call'].max_depth===scientificDefaults['snp-call'].max_depth&&app.state.draft.execution.max_workers===null&&!app.state.draft.execution.performance_diagnostics,'Demo bypasses personal overrides '+lang);
  if(lang==='it'){
   await app.action('start-analysis',{});
   check(requests.some(r=>r.method==='analysis.start'&&r.params.preview_id==='demo-validated'),'Explicit Start submits the approved demo plan');
  }else{
   app.onValue({dataset:{draft:'caller'},type:'select-one',value:'snp'});
   check(app.state.preview===null&&!app.renderNew().includes(expected),'Changing the template invalidates its preview and expected-count panel');
  }
 }
 await app.action('new-experiment',{});
 const pristine=app.state.draft;
 await app.navigate('environment');
 handlers['plan.preview']=()=>Promise.reject(new Error('Demo reference unavailable'));
 await assert.rejects(app.action('open-demo',{}),/Demo reference unavailable/);
 check(app.state.draft===pristine&&app.state.view==='environment','Failed demo preparation preserves the existing draft and page');
 const demoWait=defer();
 handlers['plan.preview']=()=>demoWait.promise;
 const lateDemo=app.action('open-demo',{});await tick();await app.navigate('home');
 demoWait.resolve({preview_id:'late'});await lateDemo;
 check(app.state.view==='home'&&app.state.draft===pristine&&app.state.preview===null,'Late demo validation cannot redirect a user who navigated away');
 await checkArchiveDraftChanges(app,defer);
 await checkReviewPlanChanges(app,defer);
 await checkReviewScopes(app);
 await app.action('new-experiment',{});
 Object.assign(app.state.draft,{name:'Phase 1',caller:'snp',samples:[{id:'P',kind:'bam',path:'/p.bam'}],
   branches:{SNP:['contamination'],DNP:[]}});
 app.state.step=3;
 check(app.renderNew().includes('data-review-after-calling')&&!app.submittedDraft().review_after_calling,
   'Pausing is optional when an analysis follows the caller');
 app.onValue({type:'checkbox',checked:true,dataset:{reviewAfterCalling:'true'}});
 check(app.submittedDraft().review_after_calling===true,'The review choice reaches the planning service');
 const continuation={...app.submittedDraft(),name:'Phase 2',caller:'tables',calling_run:run.id,custom_panel_assembly:'grch37',
   samples:[{id:'P',kind:'snp-table',path:'/p/counts.txt'}]};
 delete continuation.review_after_calling;
 app.state.view='archive';app.state.runId=run.id;app.state.run=run;
 const archivedState={run:app.state.run,runTab:app.state.runTab,overview:app.state.overview,module:app.state.module};
 Object.assign(app.state,{runTab:'results',module:'',run:{...run,status:'succeeded',integrity_required:true,
   recorded_parameters:{calling_review:{draft_sha256:'test'}},warnings:[]},overview:{modules:[{module:'snp-call',marker:'SNP',entries:[{}]}]}});
 check(app.renderRun().includes('data-action="resume-calling"'),'Verified counts can be reviewed');
 for(const pending of [false,true]){
  app.state.run.warnings=[{code:'archive.integrity',message:'Check <counts>',pending}];
  const blocked=app.renderRun();
  check(!/data-action="(resume-calling|choose-count-analysis|prepare-module|choose-report)"/.test(blocked)&&
    blocked.includes('Check &lt;counts&gt;')&&blocked.includes('data-action="export-run"'),
    'Integrity warnings prevent review, reuse of counts and report export while retaining original files, pending='+pending);
 }
 const maternalAction='data-action="prepare-module" data-module="fetal-sex"';
 app.state.run.warnings=[{code:'archive.integrity',message:'Missing receipt'}];
 app.state.run.recorded_parameters.fetal_sex={sample_id:'P',bam:'/p/mother.bam'};
 check(app.renderRun().includes(maternalAction),'The archived maternal alignment can be recalculated independently of outputs');
 app.state.run.draft={fetal_sex:{source:'sample-tables',id:'P'}};
 check(!app.renderRun().includes(maternalAction),'A table-based maternal draft cannot bypass an integrity warning');
 app.state.run.draft.fetal_sex.source='bam';
 check(app.renderRun().includes(maternalAction),'The saved BAM draft keeps the fresh calculation available');
 app.state.run.warnings[0].source='inputs';
 check(!app.renderRun().includes(maternalAction),'An input verification failure also blocks the maternal alignment shortcut');
 Object.assign(app.state,archivedState);
 handlers['run.review_calling']=p=>{assert.equal(p.run_id,run.id);return continuation};
 handlers['plan.preview']=p=>({preview_id:'continued',samples:p.draft.samples,steps:[],reviewable_tables:[]});
 await useArchiveDraft(app,'resume-calling',{});
 check(app.state.view==='new'&&app.state.step===3&&app.state.preview?.preview_id==='continued'&&
   app.submittedDraft().calling_run===run.id&&app.submittedDraft().samples[0].path==='/p/counts.txt'&&
   !app.renderNew().includes('data-review-after-calling'),'Resuming from the archive reviews the count tables without a second caller');
 for(const key of ['custom','build'])app.onValue({dataset:{panelChoice:key},value:'grch38'});
 check(app.submittedDraft().custom_panel_assembly==='grch37'&&
       app.renderNew().includes(env.NewPatI18n.t('callingAssembly'))&&
       !app.renderNew().includes('id="custom-panel-assembly"'),'A verified calling assembly is visible and cannot be relabelled');
 await checkReusedTablePanels(app);
 // A confirmed handoff stays live until the process exits, so exercise it last.
 jobs=[];
 await app.poll();
 check(!app.state.jobs.length,'The final installation starts in an idle session');
 await app.navigate('environment');
 await app.action('check-updates',{});
 await app.action('download-update',{});
 await app.action('confirm-install-update',{});
 check(requests.at(-1).method==='app.close','Successful install handoff requests native close');
 const handoff = requests.at(-2);
 check(handoff.method==='updates.install' && /^\d+(?:-\d+){3}$/.test(handoff.params.attempt_id),
       'The handoff can be reconciled by its request ID after a lost response');
 const afterHandoff=requests.length;
 await app.action('start-analysis',{});
 await app.action('check-updates',{});
 check(requests.length===afterHandoff&&app.state.update.status==='handoff_started',
       'Neither analysis nor a new check can replace the pending native installer');
 console.log(JSON.stringify({status:'passed',assertions:checks.length,rpcCalls:requests.length,scope:'Frontend state/RPC/markup; native rendering tested separately'}));
})().catch(error=>{console.error(error);process.exitCode=1});
