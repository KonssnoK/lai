'use strict';
const $=id=>document.getElementById(id);
const esc=value=>String(value??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));
const num=(n,d=0)=>n==null?'—':Number(n).toLocaleString('en-US',{maximumFractionDigits:d});
const sec=n=>!Number.isFinite(n)?'—':n<60?num(Math.max(0,n),1)+'s':Math.floor(n/60)+'m '+Math.floor(n%60)+'s';
const when=t=>new Date(t*1000).toLocaleString(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'});
const cap=x=>x.charAt(0).toUpperCase()+x.slice(1);
const pageNames={overview:'Local agent activity and system performance',tasks:'Queue, execution history and outputs',benchmarks:'Validated work, inference speed and cloud usage',settings:'Shared inference and scheduling limits'};
const inks=['mint','blue','violet','orange'];
const labels={vision:'Qwen3.5 4B · Vision','qwen4-vision':'Qwen4 35B · Vision',
  'qwen4-lora':'Qwen4 35B · OpenUncensored','qwen4-lora-vision':'Qwen4 35B · OpenUncensored Vision',
  small:'Qwen3.5 4B · Q4',q6:'Qwen3.5 4B · Q6',q8:'Qwen3.5 4B · Q8',qwen4:'Qwen4 35B',q38:'Qwen3.8 27B',coder:'Coder Next 80B'};
const model=x=>esc(labels[x]||x);
const badge=x=>'<span class="badge '+esc(x)+'">'+esc(x)+'</span>';
const line=(a,b)=>'<div class="line"><span>'+esc(a)+'</span><b>'+b+'</b></div>';
const fill=n=>Math.min(100,Math.max(0,n||0));
const meter=(v,ink='mint')=>'<div class="track"><div style="width:'+fill(v)+'%;--color:var(--'+ink+')"></div></div>';
const empty=msg=>'<div class="empty">'+esc(msg)+'</div>';
const table=(heads,rows)=>'<div class="scroll"><table><thead><tr>'+heads.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+rows.join('')+'</tbody></table></div>';
let data, trials=[], page, selected, logKind, offset, timer, benchTime=0;
const job=$('job').elements, settings=$('limits').elements;
function toast(message){
  const node=$('toast');
  (document.querySelector('dialog[open]')||document.body).append(node);
  node.textContent=message;node.hidden=false;clearTimeout(timer);
  timer=setTimeout(()=>node.hidden=true,4200);
}
async function request(route,body){
  const response=await fetch('/api/'+route,body?{method:'POST',headers:{'Content-Type':'application/json','X-LAI':document.querySelector('meta[name=session]').content},body:JSON.stringify(body)}:{});
  const obj=await response.json();
  if(response.status===403)throw Error('Refresh this page to reconnect after a dashboard restart.');
  if(!response.ok)throw Error(obj.error||'Waiting for local worker data');
  return body?obj.result:obj;
}
function options(target,items,chosen,render=cap){
  target.replaceChildren(...items.map(x=>new Option(render(x),x)));
  if(items.includes(chosen))target.value=chosen;
}
function chart(points,ink,id,scale=100){
  const coords=points.map((y,i)=>[+(i*360/Math.max(1,points.length-1)).toFixed(2),+(73-fill(100*y/scale)*.69).toFixed(2)]);
  if(coords.length===1)coords[0][0]=359;
  const path=coords.map(p=>p.join(',')).join(' ');
  const [x,y]=coords.at(-1);
  return '<svg class="chart" viewBox="0 0 360 76" preserveAspectRatio="none" aria-hidden="true" style="color:var(--'+ink+')"><defs><linearGradient id="'+id+'" x2="0%" y2="100%"><stop stop-color="currentColor" stop-opacity=".35"/><stop offset="1" stop-color="currentColor" stop-opacity=".02"/></linearGradient></defs><polygon points="'+coords[0][0]+',76 '+path+' '+x+',76" fill="url(#'+id+')"/><polyline fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" vector-effect="non-scaling-stroke" points="'+path+'"/><circle cx="'+x+'" cy="'+y+'" r="3" fill="currentColor"/></svg>';
}
const icons=['M4 5h16v13H4z M8 21h8 M12 18v3 M8 9l3 3-3 3 M13 15h3','M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M8 12l3 3 6-6','M3 7l9-4 9 4-9 4z M3 12l9 4 9-4 M3 17l9 4 9-4','M2 12h5l3-9 4 18 3-9h5'];
function overview(){
  const m=data,h=m.hardware, cfg=m.settings, engine=m.engine||{}, current=engine.loaded;
  const stats=[
    ['Active agents',m.active.length+' <span>/ '+cfg.slots+'</span>',m.queued.length+' queued'],
    ['Tasks passed',num(m.passed),m.escalated+' escalated · '+(m.pass_rate==null?'—':num(m.pass_rate*100,1)+'% passed')],
    ['Local tokens',num(m.local_tokens),'Across '+m.tasks.length+' tasks'],
    ['Throughput',num(m.throughput.validated_per_minute,2)+' <span>/ min</span>','Validated · last 5 min']
  ];
  $('kpis').innerHTML=stats.map(([a,b,c],i)=>'<article class="card" style="--color:var(--'+inks[i]+')"><div class="metric"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="'+icons[i]+'"/></svg>'+a+'</div><div class="big">'+b+'</div><small>'+c+'</small></article>').join('');
  const plots=[['CPU','cpu'],['GPU','gpu_percent'],['RAM','ram'],['VRAM','gpu']];
  $('span').textContent='Last '+sec(m.now-m.history[0].at)+' · 3s refresh';
  $('hardware').innerHTML=plots.map(([label,key],i)=>{
    const memory=i>=2,used=key+'_used_mb',free=key+'_free_mb';
    const value=memory?h[used]:h[key];
    const series=m.history.map(sample=>memory?100*sample[used]/(sample[used]+sample[free]):sample[key]);
    const reading=value==null?'—':memory?num(value/1024,1)+' <span>/ '+num((value+h[free])/1024,1)+' GiB</span>':num(value,1)+'<span> %</span>';
    return '<div class="plot" style="--color:var(--'+inks[i]+')"><div class="key">'+label+'</div><div class="number">'+reading+'</div>'+chart(series,inks[i],'plot'+i)+'</div>';
  }).join('');
  const ordered=[...m.tasks].sort((a,b)=>+active(b)-+active(a));
  $('recent').innerHTML=taskTable(ordered.slice(0,5),true);
  const tokens=engine.reserved_context??m.tasks.filter(t=>t.status==='running').reduce((n,t)=>n+(t.context||0),0);
  $('engine').innerHTML=line('Model loaded',current?model(current[0]):badge('idle'))+
    line('Default model',model(cfg.default_model))+line('Device',esc(current?.[1]?.toUpperCase()||'Standby'))+
    '<div class="rule"></div>'+line('Context reserved',num(tokens)+' / '+num(cfg.context_pool))+meter(100*tokens/cfg.context_pool)+
    line('Last prompt',num(m.latest_timings.prompt_per_second,1)+' tok/s')+line('Last generation',num(m.latest_timings.predicted_per_second,1)+' tok/s');
  const speeds=m.history.map(x=>x.rate);
  $('speed').innerHTML='<div><small>Validated per minute</small><div class="number">'+num(speeds.at(-1),2)+'</div></div>'+chart(speeds,'mint','speedPlot',Math.max(1,...speeds))+'<div>'+line('Local tokens/s',num(m.throughput.local_tokens_per_second,2))+line('Generated/s',num(m.throughput.generated_per_second,2))+'</div>';
}
const active=t=>['running','queued'].includes(t.status);
const duration=t=>sec(t.seconds??(active(t)?(t.now??data.now)-(t.start??t.created):null));
const phase=t=>t.status==='queued'&&t.loading_at?'loading':t.status;
const tokenCount=t=>active(t)&&!t.tokens?'Pending':num(t.tokens);
function timing(t){
  const end=t.start??t.ended??(active(t)?t.now:null);
  if(!Number.isFinite(end)||!Number.isFinite(t.created))return '';
  const wait=Math.max(0,(t.loading_at??end)-t.created);
  const load=t.load_seconds??(t.loading_at?Math.max(0,end-t.loading_at):0);
  const work=t.seconds??(t.start?Math.max(0,t.now-t.start):0);
  const total=wait+load+work||1;
  return '<div class="timebar"><i style="width:'+fill(100*wait/total)+'%"></i><em style="width:'+fill(100*load/total)+'%"></em><b style="flex:1"></b></div><small>Queued '+sec(wait)+
    (t.loading_at?' · Model load '+sec(load):'')+' · Execution '+sec(work)+'</small>';
}
function taskTable(rows,short=false){
  if(!rows.length)return empty('No matching tasks');
  return table(short?['Task','Model','Status','Duration']:['Task','Model','Created','Status','Tokens','Duration'],rows.map(t=>{
    const title=t.queue_reason||t.summary||t.escalation||t.project+' · '+t.id.slice(0,8);
    return '<tr data-id="'+esc(t.id)+'" tabindex="0"><td><strong>'+esc(cap(t.role))+' <small> · '+esc(t.project)+'</small></strong><div class="clip"><small>'+esc(title)+'</small></div></td><td>'+(t.workflow?'ComfyUI':model(t.model))+'</td>'+(short?'':'<td>'+when(t.created)+'</td>')+'<td>'+badge(phase(t))+'</td>'+(short?'':'<td>'+tokenCount(t)+'</td>')+'<td>'+duration(t)+'</td></tr>';
  }));
}
function tasks(){
  const term=$('query').value.toLowerCase(),status=$('status').value;
  const rows=data.tasks.filter(t=>(!status||t.status===status)&&[t.role,t.model,labels[t.model],t.project,t.summary,t.id].join(' ').toLowerCase().includes(term));
  $('count').textContent=rows.length+' tasks';$('queue').innerHTML=taskTable(rows);
}
function drawBench(){
  const key=$('rate').value, latest=new Map();
  for(const t of trials)if(!latest.has(t.model))latest.set(t.model,t);
  const list=[...latest.values()].sort((a,b)=>b[key]-a[key]);
  $('ranking').innerHTML=list.map((t,i)=>line(labels[t.model]||t.model,num(t[key],2)+' &nbsp; <small>'+t.passed+'/'+t.total+' passed · '+t.slots+' slots</small>')+meter(100*t[key]/list[0][key],inks[i%4])).join('')||empty('No repository benchmarks recorded');
  $('history').innerHTML=trials.length?table(['Model','Device','Slots','Passed','Load','Work','Warm/min','Cold/min','Tokens'],trials.map(t=>'<tr><td>'+model(t.model)+'</td><td>'+esc(t.device)+'</td><td>'+t.slots+'</td><td>'+t.passed+'/'+t.total+'</td><td>'+sec(t.load_seconds)+'</td><td>'+sec(t.work_seconds)+'</td><td>'+t.warm_per_minute+'</td><td>'+t.cold_per_minute+'</td><td>'+num(t.tokens)+'</td></tr>')):empty('No history yet');
  $('cloud').innerHTML=[['Cloud comparison',data.paired_usage],['Synthetic comparison',data.synthetic_usage]].map(([title,p])=>{
    let body=empty('No matched runs recorded');
    if(p){
      const max=Math.max(p.baseline_tokens,p.hybrid_tokens);
      body='<div class="pad">'+line('Cloud only',num(p.baseline_tokens)+' tokens')+meter(100*p.baseline_tokens/max,'blue')+line('Hybrid',num(p.hybrid_tokens)+' tokens')+meter(100*p.hybrid_tokens/max)+line('Cloud tokens saved',num(p.saved_tokens)+' · '+num(100*p.saved_fraction,2)+'%')+line('Matched pairs',num(p.pairs))+
        (p.hybrid_throughput?line('Cloud only / hybrid',num(p.baseline_throughput.validated_per_minute,2)+' / '+num(p.hybrid_throughput.validated_per_minute,2)+' tasks/min'):'')+'</div>';
    }
    return '<article><div class="heading"><h2>'+title+'</h2></div>'+body+'</article>';
  }).join('');
}
function renderSettings(){
  const cfg=data.settings;
  options(settings.default_model,Object.keys(data.models),cfg.default_model,x=>labels[x]||x);
  for(const [k,v] of Object.entries(cfg))settings[k].value=v;
  $('models').innerHTML=table(['Model','Weights'],Object.entries(data.models).map(([id,m])=>'<tr><td><strong>'+model(id)+'</strong><small>'+esc(id)+'</small></td><td>'+badge(m.installed?'installed':'missing')+'</td></tr>'));
  $('roles').innerHTML=data.options.roles.map(role=>line(cap(role),num(data.options.limits.role_context[role]||cfg.context))).join('');
}
function setEffort(field,key,value='off'){
  options(field,data.options.reasoning_effort?.[key]||['off'],value,v=>v==='xhigh'?'Extra high':cap(v));
}
function syncForm(){
  const flows=data.options.workflows[job.project.value]||[];
  $('workflowLabel').hidden=job.role.value!=='creative'||!flows.length;
  options(job.workflow,['',...flows],'',v=>v||'No workflow · use agent');
  job.inputs.value='';
  job.workflow.onchange();
  job.context.max=Math.min(data.settings.context_pool,data.settings.max_context);
  job.context.placeholder=num(data.options.limits.role_context[job.role.value]||data.settings.context);
}
function openForm(){
  if(!data)return;
  $('job').reset();
  options(job.role,data.options.roles,'developer');
  options(job.project,data.options.projects,'',x=>x);
  options(job.model,data.options.models,data.settings.default_model,x=>labels[x]||x);
  syncForm();$('create').showModal();job.goal.focus();
}
async function inspect(id,refresh=false){
  const t=await request('task',{task_id:id});
  const row=data.tasks.find(item=>item.id===id);
  t.created??=row?.created;
  t.start??=row?.start;
  t.now??=data.now;
  if(refresh&&(!$('inspect').open||selected!==id))return;
  if(!refresh){
    selected=id;$('log').hidden=$('more').hidden=true;$('log').textContent='';
    if(!$('inspect').open)$('inspect').showModal();
  }
  $('detailTitle').textContent=t.direct?'Chat · Turn '+(t.turn||1):'Task details';
  const follow=$('follow');
  follow.hidden=!t.direct||!t.answer||!!t.missing_history;
  if(!follow.hidden){
    follow.reset();
    follow.dataset.parent=id;
    follow.dataset.model=t.model;
    setEffort(follow.elements.reasoning_effort,t.model,t.reasoning_effort);
    follow.elements.context.value=t.context;
    follow.elements.context.max=data.settings.max_context;
  }
  $('detail').innerHTML='<div class="line"><strong>'+esc(cap(t.role))+' · '+esc(t.project)+'</strong>'+badge(phase(t))+'</div><small>'+esc(id)+'</small><p class="break">'+esc(t.goal)+'</p><div class="rule"></div>'+
    (t.history?.length?'<details><summary>Earlier messages ('+t.history.length+')</summary>'+t.history.map(m=>'<h3>'+(m.role==='user'?'You':'Model')+'</h3><p class="break">'+esc(m.content)+'</p>').join('')+'</details>':'')+
    (t.missing_history?'<small>Earlier messages unavailable. Start a new chat.</small>':'')+
    line('Model',t.workflow?esc(t.workflow):model(t.model))+(t.workflow?'':line('Reasoning effort',esc(t.reasoning_effort||'off')))+line(t.status==='queued'?'Waiting':'Execution',esc(t.device||'Pending')+' · '+duration(t))+line('Tokens used',tokenCount(t)+(t.generated_tokens?' · '+num(t.generated_tokens)+' generated':''))+
    timing(t)+
    '<div class="rule"></div><h3>'+(t.direct?'Reply':'Result')+'</h3><p id="reply" class="break">'+esc(t.answer||t.queue_reason||t.summary||t.escalation||cap(t.status))+'</p>'+
    (t.truncated?'<small>Reply reached the output limit.</small>':'')+
    (t.summary&&t.escalation?'<p>'+esc(t.escalation)+'</p>':'')+
    (t.allocation_reason?line('Device choice',esc(t.allocation_reason)):'')+
    (t.tokens_per_second?line('Tokens / second',num(t.tokens_per_second,2)):'')+
    (t.verdict?line('Visual review',(t.verdict.pass?'Pass':'Fail')+' · '+num(t.verdict.confidence*100)+'% confidence')+'<p class="break">'+esc(t.verdict.defects.join(' · '))+'</p>':'')+
    t.validation.map(c=>line(c.png||'Check '+c.check,esc(c.crc||'Exit '+c.exit))).join('')+
    (t.modified.length?'<p class="break">Modified · '+esc(t.modified.join(', '))+'</p>':'');
  if(!refresh||$('tools').dataset.state!==t.status){
    $('tools').dataset.state=t.status;
    $('tools').innerHTML=(active(t)?'<button id="cancel" class="warn">Cancel task</button>':['escalated','cancelled'].includes(t.status)?'<select aria-label="Retry model" id="retryModel"></select><button id="retry">Retry</button>':'')+
      (t.direct?(t.answer?'<button id="copyReply">Copy reply</button>':''):'<button id="trace">View log</button>')+
      (t.artifacts.some(x=>x.endsWith('.patch'))?'<button id="patch">View patch</button>':'');
    if($('retryModel')){
      const picker=$('retryModel');
      options(picker,data.options.models,t.model,x=>labels[x]||x);
      if(!t.workflow){
        picker.insertAdjacentHTML('afterend','<select id="retryEffort" aria-label="Retry reasoning effort"></select>');
        picker.onchange=()=>setEffort($('retryEffort'),picker.value,t.reasoning_effort);
        picker.onchange();
      }
    }
    $('files').innerHTML=t.artifacts.map((path,i)=>'<a download href="/artifact/'+id+'/'+i+'">'+
      (path.endsWith('.png')?'<img loading="lazy" alt="Output preview" src="/preview/'+id+'/'+i+'"><br>':'')+
      '↓ Download '+esc(path.split(/[\\/]/).at(-1))+'</a>').join('');
    $('inspect').scrollTop=0;
  }
}
async function excerpt(kind,append=false){
  const id=selected;
  if(!append){logKind=kind;offset=0;$('log').textContent=''}
  const txt=await request('detail',{task_id:id,kind,offset});
  if(id!==selected)return;
  $('log').hidden=false;$('log').textContent+=txt||'No additional content.';
  offset+=3000;$('more').hidden=txt.length<2999;
}
async function render(){
  if(!data)return;
  $('profile').value=data.profile;
  const e=data.engine;
  const msg=!e||e.stale?'Waiting for the worker heartbeat.':!e.settings?'Older worker detected. Restart existing LAI clients to activate context settings and workflows.':'';
  $('notice').textContent=msg;$('notice').hidden=!msg;
  $('updated').textContent='Updated '+new Date(data.now*1000).toLocaleTimeString();
  if(page==='overview')overview();
  if(page==='tasks')tasks();
  if(page==='benchmarks'){
    if(Date.now()-benchTime>30000){trials=await request('benchmarks');benchTime=Date.now()}
    drawBench();
  }
  if($('inspect').open&&['queued','running'].includes($('tools').dataset.state))await inspect(selected,true);
}
function navigate(){
  const hash=location.hash.slice(1);
  page=Object.hasOwn(pageNames,hash)?hash:'overview';
  for(const key of Object.keys(pageNames))$(key).hidden=key!==page;
  for(const a of document.querySelectorAll('nav a'))a.classList.toggle('selected',a.hash==='#'+page);
  $('title').textContent=cap(page);$('subtitle').textContent=pageNames[page];
  if(page==='settings'&&data)renderSettings();
  if(page==='benchmarks')benchTime=0;
  render().catch(error=>toast(error.message));
}
async function poll(){
  try{
    const first=!data;data=await request('state');
    $('live').className='live on';$('live').textContent='Live';
    if(first&&page==='settings')renderSettings();
    await render();
  }catch(error){$('live').className='live';$('live').textContent='Reconnecting';console.error(error)}
  setTimeout(poll,3000);
}
async function perform(fn,target){
  if(target)target.disabled=true;
  try{await fn()}catch(error){toast(error.message)}finally{if(target)target.disabled=false}
}
$('profile').onchange=()=>perform(async()=>{
  const mode=$('profile').value;
  await request('profile',{mode});data.profile=mode;toast('Profile set to '+cap(mode));
},$('profile'));
$('new').onclick=openForm;
$('ask').onclick=()=>{
  if(!data)return;
  const fields=$('promptForm').elements;
  const models=data.options.models.filter(key=>data.models[key].installed);
  if(!models.length)return toast('Install a local model first');
  options(fields.model,models,fields.model.value||data.settings.default_model,key=>labels[key]||key);
  fields.model.onchange=()=>setEffort(fields.reasoning_effort,fields.model.value);
  fields.model.onchange();
  fields.context.max=Math.min(data.settings.context_pool,data.settings.max_context);
  fields.context.placeholder=num(data.settings.context);
  $('question').showModal();fields.goal.focus();
};
$('promptForm').onsubmit=e=>{
  e.preventDefault();
  perform(async()=>{
    const args=Object.fromEntries(new FormData(e.target));
    args.context=args.context?Number(args.context):null;
    const id=await request('prompt',args);
    e.target.elements.goal.value='';
    $('question').close();location.hash='tasks';await inspect(id);
  },e.submitter);
};
$('fresh').onclick=()=>{$('inspect').close();$('ask').click()};
$('follow').onsubmit=e=>{
  e.preventDefault();
  const form=e.target,parent=form.dataset.parent;
  perform(async()=>{
    const args=Object.fromEntries(new FormData(form));
    const id=await request('prompt',{...args,context:Number(args.context),model:form.dataset.model,parent_id:parent});
    if(selected===parent&&$('inspect').open)await inspect(id);
  },e.submitter);
};
job.model.onchange=()=>setEffort(job.reasoning_effort,job.model.value);
job.project.onchange=job.role.onchange=syncForm;
job.workflow.onchange=()=>{
  const project=job.project.value,flow=job.workflow.value;
  const mounts=data.options.mounts?.[project]||[],slots=data.options.parameters?.[project]?.[flow]||{};
  $('inferenceFields').hidden=!!flow;
  $('effortLabel').hidden=!!flow;
  setEffort(job.reasoning_effort,flow?'':job.model.value);
  $('mountLabel').hidden=!!flow||!mounts.length;
  job.inputs.placeholder=mounts.map(m=>'@'+m+'/file').join('\n');
  $('slotLabel').hidden=!Object.keys(slots).length;
  job.parameters.value='';
  $('slotHint').textContent=Object.entries(slots).map(([k,s])=>k+' ('+s.type+')').join(', ');
};
$('job').onsubmit=e=>{
  e.preventDefault();
  perform(async()=>{
    const args=Object.fromEntries(new FormData(e.target));
    args.workflow=args.workflow||null;
    args.inputs=args.workflow?[]:args.inputs.split('\n').map(s=>s.trim()).filter(Boolean);
    args.parameters=args.workflow&&args.parameters?JSON.parse(args.parameters):null;
    args.context=!args.workflow&&args.context?Number(args.context):null;
    const id=await request('submit',args);
    $('create').close();location.hash='tasks';await inspect(id);
  },e.submitter);
};
$('limits').onsubmit=e=>{
  e.preventDefault();
  perform(async()=>{
    const values=Object.fromEntries(new FormData(e.target));
    for(const k in values)if(k!=='default_model')values[k]=Number(values[k]);
    data.settings=await request('settings',values);renderSettings();toast('Settings saved locally');
  },e.submitter);
};
$('reset').onclick=renderSettings;
$('query').oninput=$('status').onchange=()=>data&&tasks();
$('rate').onchange=drawBench;
document.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.dataset.id)e.target.click()});
document.addEventListener('click',e=>{
  const row=e.target.closest('tr[data-id]'),id=e.target.id;
  if(row)return perform(()=>inspect(row.dataset.id));
  if(e.target.classList.contains('close'))e.target.closest('dialog').close();
  if(id==='trace'||id==='patch')perform(()=>excerpt(id==='trace'?'log':'patch'),e.target);
  if(id==='more')perform(()=>excerpt(logKind,true),e.target);
  if(id==='copyReply')perform(async()=>{await navigator.clipboard.writeText($('reply').textContent);toast('Reply copied')},e.target);
  if(id==='cancel')perform(async()=>{await request('cancel',{task_id:selected});toast('Cancellation requested')},e.target);
  if(id==='retry')perform(async()=>inspect(await request('retry',{task_id:selected,model:$('retryModel').value,reasoning_effort:$('retryEffort')?.value||'off'})),e.target);
});
window.onhashchange=navigate;
navigate();poll();
