"""Script jobs: run approved project commands in the sandbox with no model.

They take no agent slot and no context. Use them for long, plain loops such as a render backlog that feeds ComfyUI
while it is idle. Each command runs in Docker exactly as `run(name)` would, with the project's mounts, network mode and
PNG export. Its time limit is the project's `script_timeout` (seconds, default `command_timeout`). Cancel works
while it runs.

A job can pass arguments to its first command, carry small text files that are not committed, and chain further
commands with `then`: each later step sees every earlier step's PNGs and result.json under /inputs/steps/<n>/.
"""
import json
import shutil
import time

import assets
from access import denied, live_path
import host_train
import measure
from measure import MEASURE
from agent import git, matches, safe
from common import SECRET, task_clock
import store
from engine import CFG, HTTP, context_for, project_root, training_busy
from permissions import review
from sandbox import check, live_binds, network_mode

MAX_ARGS=32
MAX_FILES=16
FILE_BYTES=65536
FILES_BYTES=262144
MAX_STEPS=4
VISION='vision'      # built-in chain step: yes/no questions per image, answered by the vision model
MAX_VISION_IMAGES=64
VISION_POLL=2.0     # seconds between checks on the queued vision jobs
SKIP=['*_mask.png','*_sheet.png','*mask*.png']


def validate_vision(project,spec,required):
    """The vision step's settings: questions [{q, pass_if yes|no, check?}], optional reference and model."""
    if spec is None:
        return None
    if not isinstance(spec,dict) or set(spec)-{'questions','reference','model','skip','max_images'}:
        raise ValueError('vision must be {"questions": [{"q", "pass_if", "check"}], "reference", "model"}')
    questions=spec.get('questions')
    if (not isinstance(questions,list) or not 1<=len(questions)<=8 or not all(
            isinstance(q,dict) and isinstance(q.get('q'),str) and 0<len(q['q'])<=300 and q.get('pass_if','yes') in ('yes','no')
            and set(q)<={'q','pass_if','check','box','reference_box','scale'} and (q.get('check') is None or isinstance(q['check'],str))
            and all(q.get(k) is None or (isinstance(q[k],list) and len(q[k])==4 and all(type(n) is int and n>=0 for n in q[k])
                                         and q[k][0]<q[k][2] and q[k][1]<q[k][3]) for k in ('box','reference_box'))
            and (q.get('reference_box') is None or q.get('box') is not None)
            and q.get('scale',1) in (1,2,3,4) for q in questions)):
        raise ValueError('vision.questions must be 1 to 8 of {"q": text, "pass_if": "yes"|"no", "check": name, '
                         '"box": [left,top,right,bottom] in candidate pixels, "reference_box": the same for the reference '
                         '(default: box scaled to its size), "scale": 1-4}')
    if spec.get('reference'):
        live_path(project,spec['reference'])
    model=spec.get('model') or project.get('vision_model') or 'qwen4-lora-vision'
    if model not in CFG['models'] or not CFG['models'][model].get('mmproj'):
        raise ValueError('vision.model must be a vision model: '+', '.join(k for k,m in CFG['models'].items() if m.get('mmproj')))
    return spec


def validate(project,command,args,files,then,vision=None,measure_spec=None):
    """Raise ValueError unless the request fits the limits. Returns the step names."""
    steps=[command,*(then or [])]
    builtin=(VISION,MEASURE)
    if (len(steps)>MAX_STEPS+2 or len([s for s in steps if s not in builtin])>MAX_STEPS or len(set(steps)&set(builtin))!=sum(s in builtin for s in steps)
            or not all(isinstance(s,str) and (s in project.get('commands',{}) or s in (project.get('host_commands') or {})
                                              or (s in builtin and i)) for i,s in enumerate(steps))):
        raise ValueError(f'Commands must be registered for the project, up to {MAX_STEPS} in a chain, plus the built-in '
                         'measure and vision steps once each')
    validate_vision(project,vision,VISION in steps)
    if MEASURE in steps or measure_spec is not None:
        if MEASURE not in steps:
            raise ValueError('measure settings need "measure" in then')
        measure.validate(project,measure_spec)
    if args is not None and (not isinstance(args,list) or len(args)>MAX_ARGS or
                             not all(isinstance(a,str) and len(a)<=1000 and not SECRET.search(a) for a in args)):
        raise ValueError(f'args must be up to {MAX_ARGS} strings of up to 1000 characters, without credentials')
    if files is not None:
        if not isinstance(files,dict) or len(files)>MAX_FILES:
            raise ValueError(f'files must map up to {MAX_FILES} relative paths to text')
        total=0
        for name,text in files.items():
            parts=name.split('/') if isinstance(name,str) else []
            if (not parts or not isinstance(text,str) or name.startswith('/') or '\\' in name or ':' in name or
                    any(p in ('','.','..') for p in parts) or parts[0]=='.git'):
                raise ValueError('files keys must be relative paths such as jobs/round.json, and values text')
            size=len(text.encode())
            total+=size
            if size>FILE_BYTES or total>FILES_BYTES or SECRET.search(text):
                raise ValueError(f'Each file up to {FILE_BYTES} bytes, {FILES_BYTES} in total, without credentials')
    return steps


MAX_COPIES=8


def copied(spec,copies):
    """files entries made from existing files: {out_path: {"from": source, "edits": [{"old", "text"}, ...]}}.
    source is a path in the project's working tree or a /live/<alias>/... path. Each old must occur exactly once in the
    text as it stands, so a stale template fails here, at submit, and not after a render."""
    if not isinstance(copies,dict) or not 1<=len(copies)<=MAX_COPIES:
        raise ValueError(f'copies must map 1 to {MAX_COPIES} output paths to {{"from": path, "edits": [{{"old","text"}}]}}')
    root=project_root(spec).resolve()
    out={}
    for target,how in copies.items():
        if not isinstance(how,dict) or not isinstance(how.get('from'),str) or set(how)-{'from','edits'}:
            raise ValueError(f'copies[{target!r}] must be {{"from": path, "edits": [...]}}')
        source=how['from']
        if source.startswith('/live/'):
            path=live_path(spec,source)
        else:
            if not safe(root,source) or denied(spec,source):
                raise ValueError(f'copies[{target!r}]: from {source!r} must be a file path in the project\'s working tree '
                                 'or a /live/<alias>/... path')
            path=root/source
        if not path.is_file():
            raise ValueError(f'copies[{target!r}]: {source} not found')
        try:
            text=path.read_text('utf8')
        except UnicodeDecodeError:
            raise ValueError(f'copies[{target!r}]: {source} is not UTF-8 text') from None
        edits=how.get('edits') or []
        if not isinstance(edits,list) or len(edits)>64:
            raise ValueError(f'copies[{target!r}]: edits must be a list of up to 64 {{"old","text"}}')
        for n,edit in enumerate(edits,1):
            if (not isinstance(edit,dict) or set(edit)!={'old','text'} or not isinstance(edit['old'],str) or not edit['old']
                    or not isinstance(edit['text'],str)):
                raise ValueError(f'copies[{target!r}] edit {n}: give {{"old": exact text, "text": replacement}}')
            count=text.count(edit['old'])
            if count!=1:
                raise ValueError(f'copies[{target!r}] edit {n}: "old" occurs {count} times in {source}'
                                 f'{" (after the edits before it)" if n>1 else ""}; it must occur exactly once. '
                                 f'Start of old: {edit["old"][:80]!r}')
            text=text.replace(edit['old'],edit['text'])
        out[target]=text
    return out


def queue(project_name,command,note='',priority=0,args=None,files=None,then=None,vision=None,measure=None,copies=None,**extra):
    """Validate and queue a script job (run_script's core, shared with agent tasks). Returns its task ID."""
    spec=CFG['projects'].get(project_name)
    if not spec or (command not in spec.get('commands',{}) and command not in (spec.get('host_commands') or {})):
        raise ValueError('Unknown project or command. options() lists project_tools.')
    if not spec.get('image'):
        raise ValueError('The project has no sandbox image')
    if type(priority)!=int or not -10<=priority<=10:
        raise ValueError('Priority must be -10 to 10')
    if not isinstance(note,str) or len(note)>400 or SECRET.search(note):
        raise ValueError('Invalid note')
    if copies is not None:
        made=copied(spec,copies)
        clash=set(made)&set(files or {})
        if clash:
            raise ValueError('copies and files both write '+', '.join(sorted(clash)))
        files={**(files or {}),**made}
    steps=validate(spec,command,args,files,then,vision,measure)
    extra.update({k:v for k,v in dict(args=args,files=files,then=then,vision=vision,measure=measure).items() if v})
    return store.enqueue(project_name,('Script '+' > '.join(steps)+(': '+note if note else '')),'developer',CFG['default_model'],0,
                         reasoning_effort='off',script=command,mode='worktree',priority=priority,**extra)


TRAINING_POLL=15


def wait_for_training(task,save,remaining):
    """A ComfyUI job released by the scheduler can find a new training lock taken in the same moment (one training
    ended, the next started). Before it has run anything it waits again instead of failing."""
    said=False
    while training_busy():
        remaining()  # raises on cancel
        if not said:
            task['progress']=dict(percent=0.0,step='waiting',detail='Waiting for GPU training to finish: this job uses '
                                  'ComfyUI, and a new training took the lock as it started',updated=time.time())
            save(task)
            said=True
        time.sleep(TRAINING_POLL)


def comfy_up():
    """True when the host's ComfyUI answers."""
    try:
        return HTTP.get('http://127.0.0.1:8188/system_stats',timeout=5).status_code==200
    except Exception:
        return False


def renders(images):
    """The PNGs that count as an image command's output: not working files under a folder or name starting with _
    (a runner's _prep masks are exported as _prep__mask.png)."""
    return [p for p in images if not p.name.startswith('_')]


def comfy_timing(queued):
    """GPU and queue seconds for the prompts a job queued, from ComfyUI's own history."""
    gpu=wait=0.0
    done=open_=0
    for prompt_id,at in queued:
        try:
            entry=HTTP.get(f'http://127.0.0.1:8188/history/{prompt_id}',timeout=2).json().get(prompt_id) or {}
        except Exception:
            entry={}
        events={kind:data.get('timestamp') for kind,data in (entry.get('status') or {}).get('messages',[])
                if isinstance(data,dict)}
        start,end=events.get('execution_start'),events.get('execution_success') or events.get('execution_error')
        if start and end:
            gpu+=(end-start)/1000
            wait+=max(0,start/1000-at)
            done+=1
        else:
            open_+=1
    return dict(prompts=len(queued),finished=done,unfinished=open_,gpu_seconds=round(gpu,1),queue_seconds=round(wait,1))


def withdraw(queued):
    """Delete from ComfyUI's queue the prompts this job submitted that are still waiting. Only these IDs, never
    another client's, and never the prompt that is rendering: interrupting it is a global call. Returns the IDs."""
    own={prompt_id for prompt_id,_ in queued}
    try:
        pending=HTTP.get('http://127.0.0.1:8188/queue',timeout=2).raise_for_status().json().get('queue_pending') or []
        mine=[e[1] for e in pending if isinstance(e,list) and len(e)>1 and e[1] in own]
        if mine:
            HTTP.post('http://127.0.0.1:8188/queue',json={'delete':mine},timeout=5).raise_for_status()
        return mine
    except Exception:
        return []


def reporter(task,index,steps,name):
    """Turn a command's LAI_PROGRESS lines into the task's progress: this step's share of the whole chain."""
    last=[0.0]
    def report(done,total,detail):
        percent=round(100*(index+done/total)/steps,1)
        task['progress']=dict(percent=percent,step=name,step_index=index+1,steps=steps,done=done,total=total,detail=detail,
                              updated=time.time())
        if time.time()-last[0]>=2 or done==total:  # at most every two seconds
            last[0]=time.time()
            store.save(task)
    return report


def execute(task,folder,save):
    project=CFG['projects'][task['project']]
    steps=validate(project,task['script'],task.get('args'),task.get('files'),task.get('then'),task.get('vision'),task.get('measure'))
    if network_mode(project) and set(steps)&set(project.get('image_commands',[])) and not comfy_up():
        # A renderer with no ComfyUI only collects 502s: say so at once instead of after its retries.
        raise RuntimeError('ComfyUI is not running (no answer on http://127.0.0.1:8188/system_stats). Start ComfyUI, '
                           'then retry this job.')
    default=project.get('script_timeout',project.get('command_timeout',90))
    # script_timeouts gives single commands their own limit, e.g. a batch that runs for hours.
    limits=[int((project.get('script_timeouts') or {}).get(s,default)) for s in steps]
    remaining=task_clock(task,folder,0)
    repo,root=project_root(project),folder/'tree'
    base=git(repo,'rev-parse','HEAD').strip()
    task['base']=base
    git(repo,'worktree','add','--detach',root,base)
    files=set()
    for rel in git(root,'ls-files','-z').split('\0'):
        if rel and matches(rel,project['files']) and safe(root,rel):
            path=root/rel
            if path.is_file() and path.stat().st_size<512000:
                try:
                    if not SECRET.search(path.read_text('utf8')):
                        files.add(rel)
                except UnicodeError:
                    pass
    for rel,text in (task.get('files') or {}).items():
        # Small uncommitted inputs: written into this job's worktree copy only.
        if not safe(root,rel):
            raise ValueError('Unsafe file path: '+rel)
        (root/rel).parent.mkdir(parents=True,exist_ok=True)
        (root/rel).write_text(text,encoding='utf8')
        files.add(rel)
    host=project.get('host_commands') or {}
    commands=[[] if s in (VISION,MEASURE) or s in host else project['commands'][s]+(task.get('args') or [] if i==0 else []) for i,s in enumerate(steps)]
    review(task,folder,save,remaining,'docker',dict(image=project['image'],commands=commands,network=network_mode(project) or False,
           script=steps,files=sorted(task.get('files') or {}),code_mounts=project.get('code_mounts',{}),
           live_mounts={a:m['path']+(' (writable for '+', '.join(m['writable_for'])+')' if m.get('writable_for') else ' (read-only)')
                        for a,m in (project.get('live_mounts') or {}).items()}),
           project.get('permissions',{}).get('docker','ask'))
    live_binds(project)  # fail early on a bad live_mounts entry
    caps=assets.limits(project)
    if network_mode(project) and steps[0] not in host and steps[0] not in (VISION,MEASURE):
        wait_for_training(task,save,remaining)
    images,results,queued,validation,lost=[],{},[],[],[]
    out,step_images=None,[]
    for i,(name,command) in enumerate(zip(steps,commands,strict=True)):
        if i:
            # Later steps see what earlier ones produced, read-only.
            shelf=folder/'inputs'/'steps'/str(i-1)
            shelf.mkdir(parents=True,exist_ok=True)
            for p in step_images:
                shutil.copyfile(p,shelf/p.name)
            if out.get('result'):
                shutil.copyfile(folder/out['result'],shelf/'result.json')
        limit=limits[i]
        task['progress']=dict(percent=round(100*i/len(steps),1),step=name,step_index=i+1,steps=len(steps),updated=time.time())
        store.save(task)
        if name in (VISION,MEASURE):
            try:
                out=(vision_step(task,folder,project,images,results,i,remaining) if name==VISION
                     else measure.run(task,folder,project,images,i,SKIP))
            except (ValueError,RuntimeError,OSError) as error:
                # A vision failure fails this step only: the renders of earlier steps are still kept and published.
                validation.append(dict(check=i+1,step=name,exit=1))
                out=dict(exit=1,output=f'{name}: {error}',images=[])
                break
            validation.append(dict(check=i+1,step=name,exit=out['exit']))
            results[name]=json.loads((folder/out['result']).read_text('utf8'))
            step_images=[]
            if out['exit']:
                break
            continue
        if name in host:
            # An owner-approved host step (LoRA training): no sandbox, its own GPU lock and limits.
            try:
                out=host_train.run(task,folder,project,name,root,remaining,progress=reporter(task,i,len(steps),name))
            except InterruptedError:
                raise  # a cancel request: the task is cancelled, not failed
            except (ValueError,RuntimeError,TimeoutError,OSError) as error:
                out=dict(exit=1,output=f'{name}: {error}',images=[])
            validation.append(dict(check=i+1,step=name,exit=out['exit']))
            step_images=[]
            if out.get('result'):
                results[name]=json.loads((folder/out['result']).read_text('utf8'))
            if out['exit']:
                break
            continue
        try:
            out=check(folder,root,files,dict(project,checks=[command],command_timeout=limit),lambda limit=limit:max(1,limit),
                      cancel=remaining,live=True,keep_failed=True,step=name,progress=reporter(task,i,len(steps),name))[0]
        except ValueError as error:
            # A refused export fails this step only: earlier steps' images are still kept and published.
            out=dict(exit=1,output=f'{name}: {error}',images=[])
        validation.append(dict(check=i+1,step=name,exit=out['exit']))
        queued+=out.get('prompts',[])
        if out.get('lost_png'):
            lost.append((name,out['lost_png'],[n for n in out.get('skipped',[]) if '.png' in n.lower()][:5]))
        step_images=[folder/n for n in out.get('images',[])]
        images+=step_images
        if out.get('result'):
            path=folder/out['result']
            size=path.stat().st_size
            # Small results come back inline; a large one stays a file, so result() and the task record stay small.
            results[name]=json.loads(path.read_text('utf8')) if size<=assets.RESULT_INLINE else dict(file=str(path),bytes=size)
        if out['exit']:
            break
    task['validation']=validation
    task['summary']=out['output'][-900:]
    if results:
        task['script_result']=results[steps[0]] if len(steps)==1 else results
    if queued and out['exit']:
        # A failed job collects nothing: its prompts still waiting in ComfyUI would render for no one.
        withdrawn=withdraw(queued)
        if withdrawn:
            task['withdrawn_prompts']=withdrawn
            task['summary']=(task['summary']+f'\nWithdrew {len(withdrawn)} of its prompts still queued in ComfyUI.')[-1000:]
    if queued:
        task['comfy']=comfy_timing(queued)
    if len(images)>caps['outputs'] or sum(p.stat().st_size for p in images)>caps['output_mib']<<20:
        raise RuntimeError('Combined image budget exceeded')
    for index,p in enumerate(images):
        dest=folder/f'output-{index}.png'
        shutil.copyfile(p,dest)
        task.setdefault('image_names',{})[dest.name]=p.name
        task['artifacts'].append(str(dest))
    if out['exit']:
        step=validation[-1]['step']
        why=(f"Script {step} timed out after {out['timed_out']} s and was stopped; {len(images)} images it finished are kept"
             if out.get('timed_out') else f"Script {step} exited {out['exit']}")
        task.update(status='escalated',escalation=why,issues=[out['output'][-400:]])
    elif lost:
        # PNGs the script wrote but LAI could not export: passing would hide lost renders.
        why='; '.join(f'Script {step} wrote {n} PNGs that were not exported ({", ".join(names)})' for step,n,names in lost)
        task.update(status='escalated',escalation=(why+'. Use names of letters, digits, _ and -, at most '
                    f'{assets.NESTED_DEPTH-1} subfolders deep, and no two that export to the same name. '
                    f'{len(images)} images were exported.')[:900],issues=[out['output'][-400:]])
    elif not renders(images) and [x for x in validation if x['step'] in project.get('image_commands',[])]:
        # A renderer that exported nothing did not do its job, whatever its exit code says.
        step=next(x['step'] for x in validation if x['step'] in project.get('image_commands',[]))
        task.update(status='escalated',escalation=f'Script {step} exited 0 but exported no images (project "image_commands" '
                    f'lists it as one that must; {len(images)} working files under _ do not count). Check that it renders '
                    'and writes PNGs to /output.',
                    issues=[out['output'][-400:]])
    else:
        task.update(status='passed',confidence='script exit 0')


def vision_step(task,folder,project,images,results,index,remaining):
    """Queue one yes/no check per image in the agent lane, wait for all, and write their answers as this step's
    result.json. Settings come from run_script(vision=...) or from a "vision" block in an earlier step's result.json,
    which may also map single files to their own questions under "by_image"."""
    earlier=[r for r in results.values() if isinstance(r,dict) and isinstance(r.get('vision'),dict)]
    spec=task.get('vision') or (earlier[-1]['vision'] if earlier else None)
    if not spec:
        raise ValueError('The vision step needs vision={"questions": [...]} or a "vision" block in an earlier result.json')
    by_image=spec.get('by_image') or {}
    base={k:v for k,v in spec.items() if k!='by_image'}
    validate_vision(project,base,True)
    skip=spec.get('skip',SKIP)
    picked=[p for p in images if p.suffix.lower()=='.png' and not matches(p.name,skip)][:int(spec.get('max_images',MAX_VISION_IMAGES))]
    items=[]
    model=base.get('model') or project.get('vision_model') or 'qwen4-lora-vision'
    for p in picked:
        own=dict(base,**(by_image.get(p.name) or {}))
        validate_vision(project,own,True)
        views=([dict(file=str(live_path(project,own['reference'])),label='reference '+own['reference'])] if own.get('reference') else [])
        views.append(dict(file=str(p),label='candidate '+p.name))
        items.append(dict(name=p.name,views=views,questions=own['questions']))
    context=context_for('reviewer',min(CFG['max_context'],max(4096,-(-(2048*max([len(i['views']) for i in items] or [1])+3072)//1024)*1024)))
    # One internal job checks every image in turn: one queue entry and one agent slot, below ordinary work.
    uid=store.enqueue(task['project'],f"Vision step of script task {task['id'][:8]}: {len(items)} images",'reviewer',model,context,
                      reasoning_effort='off',vision_items=items,internal=True,mode='read_only',
                      priority=max(-10,min(task.get('priority',0),0)-5),parent_task=task['id'],inputs=[])
    task['vision_task']=uid
    store.save(task)
    while True:
        try:
            remaining()
        except InterruptedError:
            store.write(store.folder(uid)/'cancel',dict(by=f"its script task {task['id'][:8]}, which was cancelled",time=time.time()))
            raise
        record=store.read(store.folder(uid)/'task.json')
        if record['status'] in ('passed','rejected','escalated','cancelled'):
            break
        child=record.get('progress') or {}
        if child.get('total'):
            # Show the vision job's progress as this step's share of the whole chain.
            steps=1+len(task.get('then') or [])
            reporter(task,index,steps,VISION)(child['step'],child['total'],child.get('detail',''))
        time.sleep(VISION_POLL)
    report=[dict(e,task=uid) for e in record.get('images',[])]
    checked={e['file'] for e in report}
    report+=[dict(file=i['name'],task=uid,pass_=False,answers=[],error=record.get('escalation') or record['status']) for i in items
             if i['name'] not in checked]
    for entry in report:
        if 'pass_' in entry:
            entry['pass']=entry.pop('pass_')
    # Finalists passed every vision question and every earlier step that judged the same file (e.g. a gate).
    verdicts={}
    for r in results.values():
        for e in (r.get('images') if isinstance(r,dict) and isinstance(r.get('images'),list) else []):
            if isinstance(e,dict) and isinstance(e.get('file'),str) and isinstance(e.get('pass'),bool):
                verdicts.setdefault(e['file'],[]).append(e['pass'])
    finalists=[e['file'] for e in report if e['pass'] and all(verdicts.get(e['file'],[True]))]
    shelf=folder/f'vision-{index}'
    shelf.mkdir(exist_ok=True)
    (shelf/'result.json').write_text(json.dumps(dict(images=report,finalists=finalists),indent=1),encoding='utf8')
    passed=sum(e['pass'] for e in report)
    failed_runs=[e for e in report if e.get('error')]
    return dict(exit=1 if failed_runs and len(failed_runs)==len(report) else 0,
                output=f'Vision: {passed} of {len(report)} images passed every question'+
                       (f'; {len(failed_runs)} checks failed to run' if failed_runs else ''),
                images=[],result=(shelf/'result.json').relative_to(folder).as_posix())

