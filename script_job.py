"""Script jobs: run one approved project command in the sandbox with no model.

They take no agent slot and no context. Use them for long, plain loops such as a render backlog that feeds ComfyUI
while it is idle. The command runs in Docker exactly as `run(name)` would, with the project's mounts, network mode and
PNG export. Its time limit is the project's `script_timeout` (seconds, default `command_timeout`). Cancel works
while it runs."""
import json
import shutil

import assets
from agent import git, matches, safe
from common import SECRET, task_clock
from engine import CFG, project_root
from permissions import review
from sandbox import check, network_mode


def execute(task,folder,save):
    project=CFG['projects'][task['project']]
    name=task['script']
    command=project.get('commands',{}).get(name)
    if not isinstance(command,list) or not command:
        raise ValueError('Unknown project command: '+name)
    limit=project.get('script_timeout',project.get('command_timeout',90))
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
    spec=dict(project,checks=[command],command_timeout=limit)
    review(task,folder,save,remaining,'docker',dict(image=project['image'],commands=[command],network=network_mode(project) or False,
           script=name,code_mounts=project.get('code_mounts',{})),project.get('permissions',{}).get('docker','ask'))
    out=check(folder,root,files,spec,lambda:max(1,limit),cancel=remaining)[0]
    task['validation']=[dict(check=1,exit=out['exit'])]
    task['summary']=out['output'][-900:]
    if out.get('result'):
        task['script_result']=json.loads((folder/out['result']).read_text('utf8'))
    caps=assets.limits(project)
    images=[folder/n for n in out.get('images',[])]
    if len(images)>caps['outputs'] or sum(p.stat().st_size for p in images)>caps['output_mib']<<20:
        raise RuntimeError('Combined image budget exceeded')
    for index,p in enumerate(images):
        dest=folder/f'output-{index}.png'
        shutil.copyfile(p,dest)
        task.setdefault('image_names',{})[dest.name]=p.name
        task['artifacts'].append(str(dest))
    if out['exit']:
        task.update(status='escalated',escalation=f"Script {name} exited {out['exit']}",issues=[out['output'][-400:]])
    else:
        task.update(status='passed',confidence='script exit 0')
