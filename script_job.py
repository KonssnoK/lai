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

import assets
from agent import git, matches, safe
from common import SECRET, task_clock
from engine import CFG, HTTP, project_root
from permissions import review
from sandbox import check, live_binds, network_mode

MAX_ARGS=32
MAX_FILES=16
FILE_BYTES=65536
FILES_BYTES=262144
MAX_STEPS=4


def validate(project,command,args,files,then):
    """Raise ValueError unless the request fits the limits. Returns the step names."""
    steps=[command,*(then or [])]
    if len(steps)>MAX_STEPS or not all(isinstance(s,str) and s in project.get('commands',{}) for s in steps):
        raise ValueError(f'Commands must be registered for the project, up to {MAX_STEPS} in a chain')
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


def execute(task,folder,save):
    project=CFG['projects'][task['project']]
    steps=validate(project,task['script'],task.get('args'),task.get('files'),task.get('then'))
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
    commands=[project['commands'][s]+(task.get('args') or [] if i==0 else []) for i,s in enumerate(steps)]
    review(task,folder,save,remaining,'docker',dict(image=project['image'],commands=commands,network=network_mode(project) or False,
           script=steps,files=sorted(task.get('files') or {}),code_mounts=project.get('code_mounts',{}),
           live_mounts={a:m['path'] for a,m in (project.get('live_mounts') or {}).items()}),
           project.get('permissions',{}).get('docker','ask'))
    live_binds(project)  # fail early on a bad live_mounts entry
    caps=assets.limits(project)
    images,results,queued,validation=[],{},[],[]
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
        out=check(folder,root,files,dict(project,checks=[command],command_timeout=limit),lambda limit=limit:max(1,limit),cancel=remaining,
                  live=True)[0]
        validation.append(dict(check=i+1,step=name,exit=out['exit']))
        queued+=out.get('prompts',[])
        step_images=[folder/n for n in out.get('images',[])]
        images+=step_images
        if out.get('result'):
            results[name]=json.loads((folder/out['result']).read_text('utf8'))
        if out['exit']:
            break
    task['validation']=validation
    task['summary']=out['output'][-900:]
    if results:
        task['script_result']=results[steps[0]] if len(steps)==1 else results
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
        task.update(status='escalated',escalation=f"Script {step} exited {out['exit']}",issues=[out['output'][-400:]])
    else:
        task.update(status='passed',confidence='script exit 0')
