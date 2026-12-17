'use strict';
const $=id=>document.getElementById(id);
const esc=value=>String(value??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));
const num=(n,d=0)=>n==null?'—':Number(n).toLocaleString('en-US',{maximumFractionDigits:d});
const sec=n=>!Number.isFinite(n)?'—':n<60?num(Math.max(0,n),1)+'s':Math.floor(n/60)+'m '+Math.floor(n%60)+'s';
const when=t=>new Date(t*1000).toLocaleString(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'});
const cap=x=>x.charAt(0).toUpperCase()+x.slice(1);
const pageNames={overview:'Local agent activity and system performance',chats:'Independent conversations with local models',permissions:'Review requests and inspect available tools',tasks:'Queue, execution history and outputs',benchmarks:'Validated work, inference speed and cloud usage',settings:'Shared inference and scheduling limits'};
pageNames.memory='Project notes, task checkpoints and local search';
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
let data, trials=[], page, selected, logKind, offset, timer, benchTime=0,chatTitles={};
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
  const live=m.throughput.live||{},speeds=m.history.map(x=>x.token_rate||0);
  const currentRate=(live.prompt_per_second||0)+(live.predicted_per_second||0);
  const stats=[
    ['Active agents',m.active.length+' <span>/ '+cfg.slots+'</span>',m.queued.length+' queued'+((m.scripts||[]).length?' · '+m.scripts.length+' script'+(m.scripts.length>1?'s':'')+' running':'')],
    ['Tasks passed',num(m.passed),(m.rejected?m.rejected+' rejected · ':'')+m.escalated+' escalated · '+(m.pass_rate==null?'—':num(m.pass_rate*100,1)+'% passed')],
    ['Local tokens',num(m.local_tokens),'Across '+m.tasks.length+' tasks'],
    ['Live throughput',currentRate?num(currentRate,1)+' <span>tok/s</span>':live.active?'Pending':'Idle',
      num(m.throughput.validated_per_minute,2)+' passed/min · last 5 min']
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
  const ordered=m.tasks.filter(t=>!t.archived).sort((a,b)=>+active(b)-+active(a));
  $('recent').innerHTML=taskTable(ordered.slice(0,5),true);
  const tokens=engine.reserved_context??m.tasks.filter(t=>t.status==='running').reduce((n,t)=>n+(t.context||0),0);
  $('engine').innerHTML=line('Model loaded',current?model(current[0]):badge('idle'))+
    line('IDE gateway',engine.provider_port?'127.0.0.1:'+esc(engine.provider_port):'Offline')+
    line('Default model',model(cfg.default_model))+line('Device',esc(current?.[1]?.toUpperCase()||'Standby'))+
    '<div class="rule"></div>'+line('Context reserved',num(tokens)+' / '+num(cfg.context_pool))+meter(100*tokens/cfg.context_pool)+
    Object.entries(m.lanes||{}).map(([name,v])=>line(cap(name)+' ETA',v.eta_seconds==null?'No history':sec(v.eta_seconds))).join('')+
    line('Last prompt',num(m.latest_timings.prompt_per_second,1)+' tok/s')+line('Last generation',num(m.latest_timings.predicted_per_second,1)+' tok/s');
  const rate=n=>n>0?num(n,1)+' tok/s':'—';
  const state=live.prompt_per_second||live.predicted_per_second?'Live':live.active?'Awaiting sample':'Idle';
  $('speed').innerHTML='<div><small>'+state+'</small>'+line('Prompt',rate(live.prompt_per_second))+line('Generation',rate(live.predicted_per_second))+'</div>'+
    chart(speeds,'mint','speedPlot',Math.max(1,...speeds))+'<div><small>Completed · 5 min average</small>'+
    line('New tokens/s',num(m.throughput.new_tokens_per_second??m.throughput.local_tokens_per_second,2))+line('Generated/s',num(m.throughput.generated_per_second,2))+'</div>';
}
const active=t=>['running','queued'].includes(t.status);
// Script jobs run a registered command in Docker with no model; label them as such, not by their nominal role.
const kind=t=>t.script?'Script · '+t.script:cap(t.role);
const engineName=t=>t.script?'Docker, no model':t.workflow?'ComfyUI':model(t.model);
const duration=t=>sec(t.seconds??(active(t)?(t.now??data.now)-(t.start??t.created):null));
// Percent where the total is known (script steps reporting LAI_PROGRESS, vision checks); agents only have a step count.
const progressText=t=>{
  const p=t.progress;
  if(t.status!=='running'||!p)return '';
  if(p.percent!=null)return Math.round(p.percent)+'%';
  return p.step?'step '+p.step:'';
};
const progressDetail=t=>{
  const p=t.progress||{};
  return [p.steps>1?'step '+p.step_index+' of '+p.steps+(p.step?' ('+p.step+')':''):'',p.total?p.done??p.step:'',p.total?'of '+p.total:'',p.detail||''].filter(Boolean).join(' ');
};
const phase=t=>data.pending?.includes(t.id)?'approval':t.status==='queued'&&t.loading_at?'loading':t.status;
const tokenCount=t=>t.status==='running'&&t.live?.prompt_total?
  num(t.live.prompt_n+t.live.cache_n)+' / '+num(t.live.prompt_total)+' prompt':active(t)&&!t.tokens?'Pending':num(t.tokens);
function liveTiming(t){
  if(t.status!=='running'||!t.live||data.now-t.live.at>45)return '';
  const decoding=t.live.predicted_n>0;
  const speed=decoding?t.live.predicted_per_second:t.live.prompt_per_second;
  return line(decoding?'Generating':'Processing prompt',speed>0?num(speed,1)+' tok/s':'Measuring');
}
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
const picks={tasks:new Set(),chats:new Set()},visible={tasks:[],chats:[]};
function checkbox(scope,id,title){
  return '<input type="checkbox" aria-label="Select '+esc(title)+'" data-pick="'+scope+'" value="'+id+'" '+(picks[scope].has(id)?'checked':'')+'>';
}
function toolbar(scope,ids=visible[scope]){
  visible[scope]=ids;
  const chosen=picks[scope],allowed=new Set(ids);
  for(const id of chosen)if(!allowed.has(id))chosen.delete(id);
  const target=$(scope+'Bulk');
  if(!ids.length){target.hidden=true;return}
  target.hidden=false;
  const archived=scope==='tasks'?$('taskScope').value==='archived':showArchived;
  const actions=archived?['restore','delete']:['stop','archive','delete'];
  const all=chosen.size===ids.length;
  target.innerHTML='<label><input type="checkbox" data-all="'+scope+'" '+(all?'checked':'')+'> Select all ('+ids.length+')</label>'+
    (chosen.size?'<small>'+chosen.size+' selected</small>'+actions.map(action=>
      '<button data-bulk="'+scope+'" value="'+action+'" class="'+(action==='delete'?'warn':'')+'">'+(action==='delete'?'Delete permanently':cap(action))+'</button>').join(''):'');
  target.querySelector('input').indeterminate=chosen.size>0&&!all;
}
document.addEventListener('change',e=>{
  const input=e.target,scope=input.dataset.pick||input.dataset.all;
  if(!scope)return;
  if(input.dataset.all){
    picks[scope]=new Set(input.checked?visible[scope]:[]);
    document.querySelectorAll('[data-pick="'+scope+'"]').forEach(el=>el.checked=input.checked);
  }else if(input.checked)picks[scope].add(input.value);
  else picks[scope].delete(input.value);
  toolbar(scope);
});
async function batch(button){
  const scope=button.dataset.bulk,operation=button.value;
  const args={operation,scope,ids:button.dataset.single?[button.dataset.single]:[...picks[scope]]};
  let result=await request('bulk',args);
  if(operation==='delete'){
    const warning=scope==='chats'?'This includes all turns and branches of the selected conversations.':
      'Only selected records are removed. Project worktrees, logs, patches and output files stay on disk.';
    if(!confirm('Permanently delete '+result.count+' history records, including '+result.turns+' chat turns?\n\n'+warning+' This cannot be undone.'))return;
    result=await request('bulk',{...args,confirmation:result.confirmation});
  }
  const changed=new Set(result.affected);
  for(const selection of Object.values(picks))for(const id of changed)selection.delete(id);
  if(operation==='delete'){
    data.tasks=data.tasks.filter(t=>!changed.has(t.id));
    for(const id of changed){drafts.delete(id);delete chatTitles[id]}
  }
  if(operation==='archive'||operation==='restore'){
    for(const t of data.tasks)if(changed.has(t.id))t.archived=operation==='archive';
  }
  if(changed.has(currentChat)&&['archive','delete'].includes(operation)){
    $('chatNav').href='#chats/new';
    if(operation==='delete'){currentChat=null;chatTask=null;$('messages').textContent='';$('chatTitle').textContent='New chat';fields.goal.value=''}
    if(page==='chats')chatLink('new');
  }
  toast(({stop:'Stop requested',archive:'Archived',restore:'Restored',delete:'Deleted'})[operation]+' · '+changed.size+' records');
  await render();
}
function taskTable(rows,short=false){
  if(!rows.length)return empty('No matching tasks');
  return table(short?['Task','Model','Status','Duration']:['','Task','Model','Created','Status','Tokens','Duration','Actions'],rows.map(t=>{
    const title=(!short&&chatTitles[t.id])||t.queue_reason||t.summary||t.escalation||t.project+' · '+t.id.slice(0,8);
    return '<tr data-id="'+esc(t.id)+'" tabindex="0">'+(short?'':'<td>'+checkbox('tasks',t.id,title)+'</td>')+'<td><strong>'+esc(kind(t))+' <small> · '+esc(t.project)+'</small></strong><div class="clip"><small>'+esc(title)+'</small></div></td><td>'+engineName(t)+'</td>'+(short?'':'<td>'+when(t.created)+'</td>')+'<td>'+badge(phase(t))+(progressText(t)?' <small title="'+esc(progressDetail(t))+'">'+esc(progressText(t))+'</small>':'')+'</td>'+(short?'':'<td>'+tokenCount(t)+'</td>')+'<td>'+duration(t)+'</td>'+(short?'':'<td><div class="actions">'+(t.chat?(!t.archived?'<a href="#chats/'+t.id+'">Open</a>':'')+chatButtons(t):'')+'</div></td>')+'</tr>';
  }));
}
function tasks(){
  const term=$('query').value.toLowerCase(),status=$('status').value;
  const scope=$('taskScope').value;
  const rows=data.tasks.filter(t=>(scope==='archived'?t.archived:!t.archived&&(scope==='all'||(scope==='ide'?t.provider:t.chat)))&&(!status||t.status===status)&&[t.role,t.model,labels[t.model],t.project,t.summary,t.id,chatTitles[t.id]].join(' ').toLowerCase().includes(term));
  toolbar('tasks',rows.map(t=>t.id));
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
const accessNames={read_only:'Read-only',workspace_write:'Workspace write',worktree:'Isolated worktree'};
const accessHints={read_only:'Reads saved files, including uncommitted changes. No project edits.',
  workspace_write:'Reads saved files. After checks, review changes before writing to your checkout.',
  worktree:'Starts from committed HEAD. Changes stay in a separate worktree as a patch.'};
function toolChoices(id,selected=[],project=null,mode=null){
  const allowed=project?data.options.project_tools?.[project]||[]:Object.keys(data.options.tools||{});
  $(id).innerHTML=Object.entries(data.options.tools||{}).filter(([name])=>allowed.includes(name)&&
    (!mode||mode==='worktree'||!(name==='host_python'||name.startsWith('mcp_')))).map(([name,label])=>
    '<label title="'+esc(label)+'"><input type="checkbox" value="'+esc(name)+'" '+(selected.includes(name)?'checked':'')+'>'+esc(name)+'</label>').join('')||empty('No tools enabled');
}
const chosenTools=id=>Array.from($(id).querySelectorAll('input:checked'),el=>el.value);
function reviewButtons(items){
  return items.map(r=>'<div class="line"><span>'+esc(r.project)+' · '+model(r.model)+' · '+esc(r.kind)+'</span>'+
    '<button data-review="'+r.id+'">Review</button></div>').join('')||empty('No requests waiting');
}
async function openReview(id){
  const pending=await request('pending',{});
  const item=pending.find(r=>r.id===id);
  if(!item){
    $('approvalBody').innerHTML=reviewButtons(pending);
  }else{
    const {code,content,...args}=item.details;
    const preview=item.kind==='live_edit'?args.workspace+'\n'+args.files.map(f=>
      '\nFile  '+f.path+'\n\nBefore\n'+(f.before??'(new file)')+'\n\nAfter\n'+f.after).join('\n────────\n'):JSON.stringify(args,null,2);
    const details=(preview+(code!=null?'\n\nScript\n'+code:
      content!=null?'\n\nProposed file\n'+content:'')).replace(/[\u0000-\u0008\u000b-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]/g,
        c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0'));
    const warning=item.kind==='host_python'||item.kind.startsWith('mcp_')?
      'Runs on this PC with your account permissions. It can access files, credentials and the network.':
      ['web_search','fetch_page'].includes(item.kind)?'Sends the displayed request to an external service.':
      item.kind==='install'?'Overwrites the listed game files and runs the displayed host commands with your account permissions.':
      item.kind==='pick'?'Your selection will be recorded locally for the project owner.':
      item.kind==='render_plan'?'Sends the listed passes to local ComfyUI.':
      item.kind==='live_edit'?'Writes these files directly to your working directory. Changes remain unstaged.':
      item.kind==='edit'?'Writes this file in a detached worktree.':'Executes in an offline Docker container.';
    $('approvalBody').innerHTML='<h3>'+esc(item.kind)+' · '+esc(item.project)+' · '+model(item.model)+'</h3>'+
      '<p class="break">'+esc(item.goal)+'</p><p class="warnText">'+esc(warning)+'</p>'+
      (item.kind==='pick'?'<a target="_blank" rel="noopener" href="/artifact/'+item.task_id+'/'+args.index+'">Download full sheet</a><img style="display:block;max-width:100%" src="/preview/'+item.task_id+'/'+args.index+'"><label>Your pick<input id="pickChoice" maxlength="500"></label>':'')+
      '<pre>'+esc(details)+'</pre><small>Expires '+when(item.expires)+' · '+esc(item.task_id)+'</small>'+
      '<div class="actions"><button id="decline" class="warn">Deny</button><button id="approve" class="primary">Allow once</button></div>';
    if(item.kind==='pick')$('approve').textContent='Record pick';
    for(const key of ['decline','approve'])$(key).onclick=()=>perform(async()=>{
      const allow=key==='approve';
      if(allow&&(item.kind==='install'||item.kind==='host_python'||item.kind.startsWith('mcp_'))&&!confirm('Run this exact command with your user permissions on the host?'))return;
      const result=await request('review',{task_id:item.task_id,request_id:item.id,allow,choice:$('pickChoice')?.value});
      $('review').close();toast(result);
    },$(key));
  }
  if(!$('review').open)$('review').showModal();
}
$('reviewBanner').onclick=()=>perform(()=>openReview());
function setEffort(field,key,value='off'){
  options(field,data.options.reasoning_effort?.[key]||['off'],value,v=>v==='xhigh'?'Extra high':cap(v));
}
function syncForm(){
  const flows=data.options.workflows[job.project.value]||[];
  $('workflowLabel').hidden=job.role.value!=='creative'||!flows.length;
  options(job.workflow,['',...flows],'',v=>v||'No workflow · use agent');
  job.inputs.value='';
  job.mode.onchange();
  job.workflow.onchange();
  job.context.max=Math.min(data.settings.context_pool,data.settings.max_context);
  job.context.placeholder=num(data.options.limits.role_context[job.role.value]||data.settings.context);
}
function openForm(){
  if(!data)return;
  $('job').reset();
  options(job.role,data.options.roles,'developer');
  options(job.project,data.options.projects,'',x=>x);
  options(job.mode,data.options.workspace_modes||[],'worktree',x=>accessNames[x]);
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
  $('detail').innerHTML='<div class="line"><strong>'+esc(kind(t))+' · '+esc(t.project)+'</strong>'+badge(phase(t))+'</div><small>'+esc(id)+'</small><p class="break">'+esc(t.goal)+'</p><div class="rule"></div>'+
    (t.history?.length?'<details><summary>Earlier messages ('+t.history.length+')</summary>'+t.history.map(m=>'<h3>'+(m.role==='user'?'You':'Model')+'</h3><p class="break">'+esc(m.content)+'</p>').join('')+'</details>':'')+
    (t.missing_history?'<small>Earlier messages unavailable. Start a new chat.</small>':'')+
    line('Model',t.workflow?esc(t.workflow):engineName(t))+(t.workflow||t.script?'':line('Reasoning effort',esc(t.reasoning_effort||'off')))+line(t.status==='queued'?'Waiting':'Execution',esc(t.device||'Pending')+' · '+duration(t))+(progressText(t)?line('Progress',esc(progressText(t))+(progressDetail(t)?' · '+esc(progressDetail(t)):'')):'')+line('Tokens used',tokenCount(t)+(t.generated_tokens?' · '+num(t.generated_tokens)+' generated':'')+(t.cached_tokens?' · '+num(t.cached_tokens)+' cached':''))+
    (t.mode&&!t.workflow?line('Workspace access',esc(accessNames[t.mode])):'')+
    (t.provider?line('IDE session',esc(t.session))+'<small>Resend failed requests from your IDE.</small>':'')+
    (t.checkpoint_project?line('Handoff saved',esc(t.checkpoint_project)+' · <a href="#memory">Memory</a>'):'')+
    (t.checkpoint_skipped?'<small>Handoff skipped. It was empty, too long or potentially sensitive.</small>':'')+
    (t.context_usage?contextBreakdown(t.context_usage):'')+
    (t.compacted?'<small>Older context was compacted for inference.</small>':'')+
    (t.checkpoint_error?'<small>Project checkpoint could not be saved.</small>':'')+
    line('Priority',t.provider?'Interactive':num(t.priority||0))+
    (t.pass_count?line('Render pass',t.pass_number+' / '+t.pass_count):'')+
    (t.render_plan?line('Render plan','Ready to submit by task ID'):'')+
    (t.picks||[]).map(p=>line('Recorded pick',esc(p.choice))).join('')+
    (t.reviews||[]).filter(r=>r.installed).map(r=>line('Installed files',num(r.installed.length))+line('Command exits',esc(r.exits.join(', ')))).join('')+
    liveTiming(t)+timing(t)+
    (t.approval?'<button data-review="">Review pending actions</button>':'')+
    (t.reviews||[]).map(r=>line(r.kind,esc(r.outcome)+' · '+when(r.time))).join('')+
    '<div class="rule"></div><h3>'+(t.direct?'Reply':'Result')+'</h3><p id="reply" class="break">'+esc(t.answer||t.partial||t.queue_reason||t.summary||t.escalation||cap(t.status))+'</p>'+
    (t.truncated?'<small>Reply reached the output limit.</small>':'')+
    (t.summary&&t.escalation?'<p>'+esc(t.escalation)+'</p>':'')+
    (t.allocation_reason?line('Device choice',esc(t.allocation_reason)):'')+
    (t.generated_per_second!=null?line('Generated / second',num(t.generated_per_second,2))+line('New tokens / second',num(t.new_tokens_per_second,2)):'')+
    (t.verdict?line('Visual review',(t.verdict.pass?'Pass':'Fail')+' · '+esc(t.verdict.trust||'unverified')+' · self-rated '+num((t.verdict.self_reported_confidence??t.verdict.confidence)*100)+'%')+'<p class="break">'+esc(t.verdict.defects.join(' · '))+'</p>':'')+
    t.validation.map(c=>line(c.png||'Check '+c.check,esc(c.crc||'Exit '+c.exit))).join('')+
    (t.modified.length?'<p class="break">Modified · '+esc(t.modified.join(', '))+'</p>':'');
  if(!refresh||$('tools').dataset.state!==t.status){
    $('tools').dataset.state=t.status;
    $('tools').innerHTML=(active(t)?'<button id="cancel" class="warn">Cancel task</button>':!t.provider&&['rejected','escalated','cancelled'].includes(t.status)?'<select aria-label="Retry model" id="retryModel"></select><button id="retry">Retry</button>':'')+
      (t.provider?'':t.direct?(t.answer?'<button id="copyReply">Copy reply</button>':''):'<button id="trace">View log</button>')+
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
    const deliver=t.status==='passed'&&t.artifact_info&&t.mode!=='read_only';
    $('files').innerHTML=(deliver&&t.install_available?'<button data-deliver="install">Review install</button>':'')+t.artifacts.map((path,i)=>'<a download href="/artifact/'+id+'/'+i+'">'+
      (path.endsWith('.png')?'<img loading="lazy" width="160" style="object-fit:contain" height="120" alt="Output preview" src="/preview/'+id+'/'+i+'"><br>':'')+
      '↓ Download '+esc(path.split(/[\\/]/).at(-1))+'</a>'+(deliver&&path.endsWith('.png')?'<button data-deliver="pick" data-index="'+i+'">Request pick</button>':'')).join('');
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
function contextBreakdown(u){
  const reserved=u.text_tokens+u.image_reserve+u.output_reserve+u.margin;
  const names={instructions:'Instructions',tools:'Tool definitions',history:'Other history',latest_user:'Latest user message',tool_results:'Tool results'};
  return line('Context reserved',num(reserved)+' / '+num(u.window))+meter(100*reserved/u.window,reserved>u.window*.85?'orange':'blue')+
    (u.tool_excerpts?line('Tool results shortened',num(u.tool_excerpts))+
      '<small>Original reservation '+num(u.original_reserve)+' tokens. Full outputs remain in Kilo.</small>':'')+
    line('Formatted text',num(u.text_tokens))+line('Output allowance',num(u.output_reserve))+
    (u.image_reserve?line('Image allowance',num(u.image_reserve)):'')+line('Safety margin',num(u.margin))+
    '<details><summary>Estimated text tokens by source</summary>'+
    Object.entries(u.estimated).map(([k,v])=>line(names[k],num(v))).join('')+
    '<small>Estimates use relative message sizes. Only the formatted text total is tokenized.</small></details>';
}
let searchVersion=0;
async function findNotes(){
  const project=$('noteProject').value, version=++searchVersion;
  $('records').textContent='Searching…';
  $('noteMethod').textContent='';
  try{
    const r=await request('recall',{project,query:$('noteQuery').value,limit:15,files:$('noteFiles').checked});
    if(version!==searchVersion)return;
    $('noteMethod').textContent=cap(r.method)+(r.scan?.chunks!=null?' · '+num(r.scan.ranked)+' / '+num(r.scan.chunks)+' chunks ranked'+(r.scan.limited?' · scan limit reached':''):'');
    $('records').innerHTML=r.results.map(n=>'<div class="line"><strong>'+esc(n.path?n.path+' · '+n.offset:cap(n.kind))+'</strong>'+
      (n.id?'<small>'+when(n.updated)+'</small>':'')+'</div><p class="break">'+esc(n.text)+'</p>'+
      (n.id?'<button class="warn" data-note="'+esc(n.id)+'">Delete '+esc(n.kind)+'</button>':'')+'<div class="rule"></div>').join('')||empty('No matching records.');
  }catch(e){if(version===searchVersion)$('records').textContent=e.message}
}
$('findNotes').onsubmit=e=>{e.preventDefault();findNotes()};
$('noteProject').onchange=()=>{$('noteText').value='';$('noteQuery').value='';findNotes()};
$('addNote').onsubmit=async e=>{
  e.preventDefault();
  const project=$('noteProject').value,text=$('noteText').value;
  try{
    await request('remember',{project,text});
    if(project!==$('noteProject').value)return;
    if(text===$('noteText').value)$('noteText').value='';
    $('noteQuery').value='';await findNotes();
  }catch(err){toast(err.message)}
};
$('records').onclick=async e=>{
  const id=e.target.dataset.note;
  if(!id||!confirm('Permanently delete this memory record? The original task stays in Tasks.'))return;
  try{await request('forget',{id,project:$('noteProject').value});await findNotes()}catch(err){toast(err.message)}
};
async function restartDashboard(){
  if(!confirm('Restart the dashboard? Running jobs and the worker continue. This page reloads when the dashboard is back.'))return;
  const token=document.querySelector('meta[name=session]').content;
  try{await request('restart',{})}catch(err){return toast(err.message)}
  toast('Restarting the dashboard');
  for(let i=0;i<60;i++){
    await new Promise(r=>setTimeout(r,1000));
    try{
      const response=await fetch('/',{cache:'no-store'});
      if(response.ok&&!(await response.text()).includes(token))return location.reload();
    }catch{}
  }
  toast('The dashboard did not come back. Run lai.cmd dashboard.');
}
$('restartDashboard').onclick=restartDashboard;
$('restartDashboardSettings').onclick=restartDashboard;
async function render(){
  if(!data)return;
  if(document.activeElement!==$('profile')&&!$('profile').disabled)$('profile').value=data.profile;
  if(document.activeElement!==$('ownerPause')&&!$('ownerPause').disabled&&data.owner_pause)$('ownerPause').value=data.owner_pause.mode;
  const e=data.engine;
  const behind=(data.clients||[]).filter(c=>c.current===false||c.current===null);
  const fix=c=>c.kind==='dashboard'?(data.restartable&&c.pid===data.dashboard_pid?'use Restart dashboard':'restart it with lai.cmd dashboard'):c.kind==='mcp'?'reconnect /mcp in that session':'restart it';
  const old=behind.length?behind.length+' LAI process'+(behind.length>1?'es run':' runs')+' older code than the checkout: '+
    behind.map(c=>(c.kind==='dashboard'&&c.pid===data.dashboard_pid?'this dashboard':c.kind)+' '+c.pid+(c.client?' under '+c.client.name+' '+c.client.pid:'')+
      ' on '+(c.commit||'an unstamped version')+(c.changed&&c.changed.length?' ('+c.changed.join(', ')+' changed)':'')+', '+fix(c)).join('; ')+'.':'';
  const msg=!e||e.stale?'Waiting for the worker heartbeat.':!e.settings?'Older worker detected. Restart existing LAI clients to activate context settings and workflows.':old;
  const held=data.owner_pause?.mode==='pause';
  if($('live').classList.contains('on')||$('live').classList.contains('paused')){
    $('live').className='live '+(held?'paused':'on');
    $('live').textContent=held?'Paused':data.owner_pause?.mode==='background'?'Live · background':'Live';
  }
  $('paused').hidden=!held;
  if(held)$('pausedText').textContent='LAI is paused'+(data.owner_pause.paused_for!=null?' for '+sec(data.owner_pause.paused_for):'')+
    (data.owner_pause.reason?' ('+data.owner_pause.reason+')':'')+'. Nothing new starts and the model server is suspended; queued tasks wait.';
  $('noticeText').textContent=msg;$('notice').hidden=!msg;
  $('restartDashboard').hidden=!(data.restartable&&msg===old&&behind.some(c=>c.kind==='dashboard'&&c.pid===data.dashboard_pid));
  $('restartDashboardSettings').disabled=!data.restartable;
  $('restartDashboardSettings').title=data.restartable?'':'Started without lai.cmd dashboard, so it cannot start itself again';
  $('standalone').hidden=!data.standalone?.length;
  $('standalone').textContent=(data.standalone||[]).map(j=>j.name+' running outside the queue · '+sec(data.now-j.start)).join(' / ');
  $('visionReports').innerHTML=table(['Model','Suite','Correct','Time','Finished'],(data.vision_reports||[]).map(r=>
    '<tr><td>'+model(r.model)+'</td><td>'+(r.detail?'Fine detail':'Basic')+'</td><td>'+num(r.correct)+' / '+num(r.total)+'</td><td>'+sec(r.seconds)+'</td><td>'+when(r.time)+'</td></tr>'));
  $('updated').textContent='Updated '+new Date(data.now*1000).toLocaleTimeString();
  const pending=data.pending||[];
  $('reviewBanner').hidden=!pending.length;
  $('reviewBanner').textContent='Review pending actions ('+pending.length+')';
  $('toolsNav').textContent=pending.length?'Tools · '+pending.length:'Tools';
  if(page==='permissions'){
    $('reviewList').innerHTML=reviewButtons(await request('pending',{}));
    $('catalog').innerHTML=Object.entries(data.options.tools||{}).map(([name,label])=>line(name,esc(label))).join('');
  }
  if(page==='overview')overview();
  if(page==='memory'){
    $('retention').textContent=data.memory_days+' days · up to 250 records per project';
    const selector=$('noteProject'),projects=data.options.projects;
    if(selector.dataset.list!==JSON.stringify(projects)){
      selector.dataset.list=JSON.stringify(projects);
      options(selector,projects,selector.value,x=>x);selector.onchange();
    }
  }
  const count=data.tasks.filter(t=>t.chat&&active(t)).length;
  $('chatNav').textContent=count?'Chats · '+count:'Chats';
  if(page==='tasks'){
    chatTitles=await request('chat_titles',{});
    tasks();
  }
  if(page==='chats')await renderChats();
  if(page==='benchmarks'){
    if(Date.now()-benchTime>30000){trials=await request('benchmarks');benchTime=Date.now()}
    drawBench();
  }
  if($('inspect').open&&['queued','running'].includes($('tools').dataset.state))await inspect(selected,true);
}
function navigate(){
  const hash=location.hash.slice(1).split('/')[0];
  ++chatVersion;
  if($('inspect').open)$('inspect').close();
  page=Object.hasOwn(pageNames,hash)?hash:'overview';
  for(const key of Object.keys(pageNames))$('page-'+key).hidden=key!==page;
  for(const a of document.querySelectorAll('nav a'))a.classList.toggle('selected',a.hash.split('/')[0]==='#'+page);
  $('title').textContent=cap(page);$('subtitle').textContent=pageNames[page];
  // Page ids double as hash routes, so the browser jumps to the section and hides the header. Start each page at the top.
  window.scrollTo(0,0);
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
$('resume').onclick=()=>perform(async()=>{
  await request('pause',{mode:'normal'});data.owner_pause={mode:'normal'};$('ownerPause').value='normal';
  toast('LAI resumed');await render();
},$('resume'));
$('ownerPause').onchange=()=>perform(async()=>{
  const mode=$('ownerPause').value;
  await request('pause',{mode});data.owner_pause={mode};render().catch(()=>{});
  toast(mode==='pause'?'LAI paused: nothing new starts and the model server is suspended':mode==='background'?'LAI runs at Idle priority':'LAI resumed');
},$('ownerPause'));
$('profile').onchange=()=>perform(async()=>{
  const mode=$('profile').value;
  await request('profile',{mode});data.profile=mode;toast('Profile set to '+cap(mode));
},$('profile'));
$('new').onclick=openForm;
const composer=$('promptForm'), fields=composer.elements;
const drafts=new Map(),sending=new Set();
let currentChat=null,chatTask=null,chatVersion=0;
let showArchived=false;
function switchChats(archived){
  showArchived=archived;
  picks.chats.clear();
  $('recentChats').setAttribute('aria-pressed',String(!archived));
  $('archivedChats').setAttribute('aria-pressed',String(archived));
  $('chatsBulk').hidden=true;
  $('chatList').textContent='';
  perform(renderChats);
}
$('recentChats').onclick=()=>switchChats(false);
$('archivedChats').onclick=()=>switchChats(true);
async function archivedList(){
  const titles=await request('chat_titles',{});
  const groups=new Map();
  for(const t of data.tasks){
    if(!t.archived||!t.chat||!Object.hasOwn(titles,t.chat))continue;
    if(!groups.has(t.chat))groups.set(t.chat,{id:t.id,title:titles[t.chat],created:t.created,turns:0});
    groups.get(t.chat).turns++;
  }
  return [...groups.values()];
}
function archivedRow(c){
  return '<div class="selectThread">'+checkbox('chats',c.id,c.title)+'<div class="archivedItem">'+
    '<button class="subject" data-details="'+c.id+'">'+esc(c.title)+'</button>'+
    '<small>'+when(c.created)+' · '+c.turns+' turn'+(c.turns===1?'':'s')+'</small>'+
    '<div class="actions"><button data-chat-action="restore" data-turn="'+c.id+'">Restore</button>'+
    '<button class="warn" data-bulk="chats" data-single="'+c.id+'" value="delete">Delete permanently</button></div></div></div>';
}
function rememberDraft(){
  if(currentChat!==null)drafts.set(currentChat,{text:fields.goal.value,model:fields.model.value,
    project:fields.project.value,mode:fields.mode.value,
    tools:chosenTools('chatTools'),effort:fields.reasoning_effort.value,context:fields.context.value});
}
function chatAccess(selected=[]){
  const project=fields.project.value,mode=project?fields.mode.value:null;
  $('chatMode').hidden=$('workspaceHint').hidden=!project;
  $('workspaceHint').textContent=accessHints[mode]||'';
  toolChoices('chatTools',selected,project,mode);
}
fields.project.onchange=()=>{fields.mode.value='read_only';chatAccess()};
fields.mode.onchange=()=>chatAccess();
function chatLink(id){
  const href='#chats/'+id;
  if(location.hash===href)navigate();
  else location.hash=href;
}
function newChat(){
  if(showArchived)switchChats(false);
  if(page==='chats'&&currentChat==='new'){fields.goal.focus();return}
  chatLink('new');
}
$('ask').onclick=$('newChat').onclick=newChat;
fields.model.onchange=()=>{
  setEffort(fields.reasoning_effort,fields.model.value);
};
function chatButtons(t){
  if(!t)return '';
  if(t.archived)return '<button data-chat-action="restore" data-turn="'+t.id+'">Restore</button><button class="warn" data-bulk="tasks" data-single="'+t.id+'" value="delete">Delete permanently</button>';
  if(active(t))return '<button class="warn" data-chat-action="cancel" data-turn="'+t.id+'">Stop</button>';
  return '<button data-chat-action="archive" data-turn="'+t.id+'" title="Archive this conversation and all branches">Archive chat</button>';
}
function message(role,text){
  return '<div class="message '+role+'"><small>'+(role==='user'?'You':'Assistant')+'</small><div>'+esc(text)+'</div></div>';
}
async function renderChats(){
  const version=++chatVersion;
  const id=location.hash.split('/')[1]||'new';
  if(!/^(new|[a-f0-9]{32})$/.test(id))return chatLink('new');
  const change=currentChat!==id;
  if(change)composer.hidden=true;
  const [list,t]=await Promise.all([showArchived?archivedList():request('chats',{}),id==='new'?null:request('task',{task_id:id}).catch(error=>{
    if(error.message==='Unknown task')return null;
    throw error;
  })]);
  if(version!==chatVersion||page!=='chats')return;
  if(id!=='new'&&!t?.direct)return chatLink('new');
  const archived=data.tasks.find(row=>row.id===id)?.archived;
  if(archived)return chatLink('new');
  toolbar('chats',list.map(c=>c.id));
  $('chatList').innerHTML=showArchived?(list.map(archivedRow).join('')||empty('No archived chats')):list.map(c=>'<div class="selectThread">'+checkbox('chats',c.id,c.title)+'<a href="#chats/'+c.id+'" class="thread'+(id===c.id?' chosen':'')+'">'+
    '<strong>'+esc(c.title||'Chat')+'</strong><small>'+model(c.model)+' · '+when(c.created)+'</small>'+
    '<span>'+badge(c.status)+' <small>Turn '+c.turn+'</small></span></a></div>').join('')||empty('No conversations yet');
  if(change){
    rememberDraft();
    currentChat=id;
    $('chatNav').href='#chats/'+id;
    const draft=drafts.get(id);
    const models=data.options.models.filter(key=>data.models[key].installed||key===t?.model);
    const choice=t?.model||(draft?.text&&draft.model)||data.settings.default_model;
    options(fields.model,models,choice,key=>labels[key]||key);
    fields.model.disabled=!!t;
    setEffort(fields.reasoning_effort,fields.model.value,draft?.effort||t?.reasoning_effort);
    fields.context.max=Math.min(data.settings.context_pool,data.settings.max_context);
    fields.context.placeholder=num(data.settings.context);
    fields.context.value=draft?.context??t?.context??'';
    fields.goal.value=draft?.text||'';
    $('chatWorkspace').hidden=!data.options.workspace_modes;
    options(fields.project,['',...data.options.projects],t?(t.mode?t.project:''):draft?.project||'',x=>x||'No workspace');
    options(fields.mode,data.options.workspace_modes||[],t?.mode||draft?.mode||'read_only',x=>accessNames[x]);
    fields.project.disabled=fields.mode.disabled=!!t;
    chatAccess(draft?.tools??t?.tools??[]);
  }
  chatTask=t;
  const busy=t&&active(t);
  const title=t?(t.history?.[0]?.content||t.goal):'New chat';
  $('chatTitle').textContent=title;
  $('chatActions').innerHTML=t?'<button data-details="'+id+'">Details</button>'+chatButtons(t):'';
  const box=$('messages'),bottom=box.scrollHeight-box.scrollTop-box.clientHeight<60;
  const messages=t?(t.history||[]).map(m=>message(m.role,m.content)).join('')+
    message('user',t.goal)+message('assistant',t.answer||t.partial||t.queue_reason||t.escalation||cap(phase(t)))+
    '<small>'+badge(phase(t))+' · '+tokenCount(t)+' tokens · '+duration(t)+(t.truncated?' · Output limit reached':'')+'</small>'+
    (t.device?'<small class="device">'+esc(t.device.toUpperCase())+' · '+esc(t.allocation_reason||'')+'</small>':'')+
    (t.answer?'<button class="copyChat" type="button" id="copyChat">Copy reply</button>':''):
    '<div class="welcome"><h2>What would you like to ask?</h2><p>Each chat has its own history. Switch tabs while the model works.</p></div>';
  if(box.innerHTML!==messages)box.innerHTML=messages;
  composer.hidden=false;
  if(change||bottom)box.scrollTop=box.scrollHeight;
  $('sendChat').disabled=!!busy||sending.has(id)||!!t?.missing_history||!fields.model.value;
  $('chatHint').textContent=t?.missing_history?'Missing earlier messages. Start a new chat.':busy?'Working in the background. You can draft a follow-up or start another chat.':
    t&&t.status!=='passed'?'Your next message continues from the last successful turn.':'Enter to send · Shift + Enter for a new line · Saved locally';
  if(change)fields.goal.focus({preventScroll:true});
}
fields.goal.onkeydown=e=>{
  if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){
    e.preventDefault();
    if(!$('sendChat').disabled)composer.requestSubmit();
  }
};
composer.onsubmit=e=>{
  e.preventDefault();
  const id=currentChat;
  if(!id||sending.has(id)||$('sendChat').disabled)return;
  const args={goal:fields.goal.value,model:fields.model.value,context:Number(fields.context.value)||null,
    reasoning_effort:fields.reasoning_effort.value,parent_id:chatTask?.status==='passed'?id:chatTask?.parent_id||null};
  const tools=chosenTools('chatTools');
  if(fields.project.value){args.project=fields.project.value;args.mode=fields.mode.value}
  if(tools.length)args.tools=tools;
  sending.add(id);$('sendChat').disabled=true;
  perform(async()=>{
    try{
      const next=await request('prompt',args);
      drafts.delete(id);
      if(currentChat===id){
        fields.goal.value='';
        if(id==='new'){fields.project.value='';chatAccess()}
        if(page==='chats')chatLink(next);
        else $('chatNav').href='#chats/'+next;
      }
    }finally{
      sending.delete(id);
      if(currentChat===id)$('sendChat').disabled=false;
    }
  });
};
async function chatAction(button){
  const action=button.dataset.chatAction,id=button.dataset.turn;
  if(action==='cancel'){
    await request('cancel',{task_id:id});
    toast('Stop requested');
  }else{
    const archived=action==='archive';
    const root=await request('archive',{task_id:id,archived});
    for(const row of data.tasks)if(row.chat===root)row.archived=archived;
    if(archived&&(id===currentChat||data.tasks.some(t=>t.id===currentChat&&t.chat===root))){
      $('chatNav').href='#chats/new';
      if(page==='chats')chatLink('new');
    }
    toast(archived?'Chat archived. Restore it in Tasks → Archived chats.':'Chat restored');
  }
  await render();
}
job.model.onchange=()=>setEffort(job.reasoning_effort,job.model.value);
job.project.onchange=job.role.onchange=syncForm;
job.mode.onchange=()=>{
  $('jobHint').textContent=accessHints[job.mode.value]||'';
  toolChoices('taskTools',[],job.project.value,job.mode.value);
};
job.workflow.onchange=()=>{
  const project=job.project.value,flow=job.workflow.value;
  const mounts=data.options.mounts?.[project]||[],slots=data.options.parameters?.[project]?.[flow]||{};
  $('inferenceFields').hidden=!!flow;
  $('taskToolDetails').hidden=!!flow;
  $('planLabel').hidden=!flow;
  job.plan_source.value='';
  $('jobMode').hidden=!!flow||!data.options.workspace_modes;
  $('effortLabel').hidden=!!flow;
  setEffort(job.reasoning_effort,flow?'':job.model.value);
  $('mountLabel').hidden=!!flow||!mounts.length;
  job.inputs.placeholder=mounts.map(m=>'@'+m+'/file').join('\n');
  $('slotLabel').hidden=!flow;
  job.parameters.value='';
  $('slotHint').textContent=Object.entries(slots).map(([k,s])=>k+' ('+s.type+')').join(', ');
};
$('job').onsubmit=e=>{
  e.preventDefault();
  perform(async()=>{
    const args=Object.fromEntries(new FormData(e.target));
    args.workflow=args.workflow||null;
    args.priority=Number(args.priority);
    if(!args.priority)delete args.priority;
    if(!args.workflow||!args.plan_source)delete args.plan_source;
    if(args.workflow||!args.mode||args.mode==='worktree')delete args.mode;
    const tools=chosenTools('taskTools');
    if(!args.workflow&&tools.length)args.tools=tools;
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
$('query').oninput=$('taskScope').onchange=$('status').onchange=()=>data&&tasks();
$('rate').onchange=drawBench;
document.addEventListener('keydown',e=>{if(e.key==='Enter'&&e.target.dataset.id)e.target.click()});
document.addEventListener('click',e=>{
  const row=e.target.closest('tr[data-id]'),id=e.target.id;
  if(e.target.closest('a,input'))return;
  if(e.target.hasAttribute('data-review'))return perform(()=>openReview(e.target.dataset.review),e.target);
  if(e.target.dataset.deliver)return perform(async()=>{
    await request('delivery',{task_id:selected,kind:e.target.dataset.deliver,index:Number(e.target.dataset.index||0)});
    const item=(await request('pending',{})).find(r=>r.task_id===selected);
    if(item)await openReview(item.id);
  },e.target);
  if(e.target.dataset.bulk)return perform(()=>batch(e.target),e.target);
  if(e.target.dataset.chatAction)return perform(()=>chatAction(e.target),e.target);
  if(e.target.dataset.details)return perform(()=>inspect(e.target.dataset.details));
  if(id==='copyChat')return perform(async()=>{await navigator.clipboard.writeText(chatTask.answer);toast('Reply copied')},e.target);
  if(row)return perform(()=>inspect(row.dataset.id));
  if(e.target.classList.contains('close'))e.target.closest('dialog').close();
  if(id==='trace'||id==='patch')perform(()=>excerpt(id==='trace'?'log':'patch'),e.target);
  if(id==='more')perform(()=>excerpt(logKind,true),e.target);
  if(id==='copyReply')perform(async()=>{await navigator.clipboard.writeText($('reply').textContent);toast('Reply copied')},e.target);
  if(id==='cancel')perform(async()=>{await request('cancel',{task_id:selected});toast('Cancellation requested')},e.target);
  if(id==='retry')perform(async()=>inspect(await request('retry',{task_id:selected,model:$('retryModel').value,reasoning_effort:$('retryEffort')?.value||'off'})),e.target);
});
window.onhashchange=navigate;
// A link to the page already shown (the logo, or the current tab) changes no hash, so onhashchange never runs,
// yet the browser still jumps to the section. Handle page links here so every click starts the page at the top.
document.addEventListener('click',event=>{
  const link=event.target.closest('a[href^="#"]');
  if(!link||event.defaultPrevented||event.button||event.ctrlKey||event.metaKey||event.shiftKey)return;
  if(!Object.hasOwn(pageNames,link.hash.slice(1).split('/')[0]))return;
  event.preventDefault();
  if(location.hash===link.hash)navigate();
  else location.hash=link.hash;
});
navigate();poll();
