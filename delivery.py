"""Human-only decisions for completed jobs, independent of inference slots."""
import hashlib
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid

from filelock import FileLock

import assets
import workspace
from common import SECRET
from engine import CFG,project_root


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def png(task,folder,index):
    if type(index)!=int or not 0<=index<len(task['artifacts']):
        raise ValueError('Choose a PNG artifact')
    path=Path(task['artifacts'][index])
    info=task['artifact_info'][index]
    if (path.parent!=folder or not re.fullmatch(r'output-\d+\.png',path.name)
            or path.resolve()!=path or digest(path)!=info['sha256']):
        raise ValueError('Missing or changed PNG')
    return path,info


def install_plan(task,folder):
    project=CFG['projects'][task['project']]
    spec=project.get('install',{})
    root=project_root(project)
    files=[]
    paths=set()
    for i,info in enumerate(task.get('artifact_info',[])):
        name=info['name']
        if not name.endswith('.png'):
            continue
        target=spec.get('paths',{}).get(name)
        if target is None:
            continue
        assets.relative(target)
        if (not target.endswith('.png') or target.lower() in paths or
                not workspace.regular(root,target)):
            raise ValueError('Unsafe or duplicate install target')
        paths.add(target.lower())
        src,_=png(task,folder,i)
        dest=root/target
        files.append(dict(source=name,index=i,path=target,sha256=info['sha256'],
                          replaces=digest(dest) if dest.exists() else None))
    if not files:
        raise ValueError('No matching declared PNG install targets')
    commands=[]
    for args in spec.get('post_commands',[]):
        if (not isinstance(args,list) or not args or not all(isinstance(s,str) and not SECRET.search(s)
                and 'approved.md' not in s.lower() for s in args)):
            raise ValueError('Invalid post-command')
        exe=Path(args[0])
        if not exe.is_absolute() or exe.suffix.lower()!='.exe' or not exe.is_file():
            raise ValueError('Post-command requires a fixed absolute executable')
        commands.append(args)
    return dict(root=str(root),files=files,commands=commands)


def request(uid,kind,index=0):
    import lai
    with FileLock(lai.S/'queue.lock',timeout=5):
        folder=lai.folder(uid)
        task=lai.read(folder/'task.json',{})
        if (task.get('status')!='passed' or task.get('installing') or
                task.get('mode')=='read_only' or not task.get('artifact_info')):
            raise ValueError('Choose a completed project task with published PNGs')
        if task.get('approval',{}).get('expires',0)>time.time():
            raise ValueError('Another review is pending')
        if kind=='pick':
            path,info=png(task,folder,index)
            details=dict(sheet=str(path),index=index,sha256=info['sha256'])
        elif kind=='install':
            details=install_plan(task,folder)
        else:
            raise ValueError('Expected pick or install')
        task['approval']=dict(id=uuid.uuid4().hex,kind=kind,details=details,expires=time.time()+(86400 if kind=='pick' else 300))
        lai.save(task)
        return 'Awaiting dashboard '+kind


def install(task,folder,details,record):
    import lai
    root=Path(details['root'])
    with FileLock(lai.S/'workspace.lock',timeout=10):
        if install_plan(task,folder)!=details:
            raise ValueError('Install plan changed. Request a fresh review.')
        for item in details['files']:
            src,_=png(task,folder,item['index'])
            dest=root/item['path']
            dest.parent.mkdir(parents=True,exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as f:
                tmp=Path(f.name)
            try:
                tmp.write_bytes(src.read_bytes())
                if (digest(tmp)!=item['sha256'] or not workspace.regular(root,item['path'])
                        or (digest(dest) if dest.exists() else None)!=item['replaces']):
                    raise ValueError('Install conflict')
                tmp.replace(dest)
                record['installed'].append(item['path'])
            finally:
                tmp.unlink(missing_ok=True)
        for command in details['commands']:
            code=subprocess.run(command,cwd=root,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,timeout=180,check=False).returncode
            record['exits'].append(code)
            if code:
                raise ValueError('Post-command failed. Inspect installed files.')


def decide(uid,request_id,allow,choice=None):
    import lai
    if type(allow) is not bool:
        raise ValueError('Expected allow or deny')
    folder=lai.folder(uid)
    lock=FileLock(lai.S/'queue.lock',timeout=5)
    with lock:
        task=lai.read(folder/'task.json',{})
        req=task.get('approval',{})
        if (task.get('status')!='passed' or req.get('id')!=request_id or
                req.get('expires',0)<=time.time() or req.get('kind') not in ('pick','install')):
            raise ValueError('Stale request')
        details=req['details']
        kind=req['kind']
        record=dict(kind=kind,time=time.time(),outcome='allowed' if allow else 'denied')
        if allow and kind=='pick':
            if not isinstance(choice,str) or not 1<=len(choice.strip())<=500 or SECRET.search(choice):
                raise ValueError('Enter your selection')
            _,info=png(task,folder,details['index'])
            if info['sha256']!=details['sha256']:
                raise ValueError('Sheet changed')
            pick=dict(**details,choice=choice,time=record['time'],task_id=uid)
            lai.write(folder/('pick-'+request_id+'.json'),pick)
            task.setdefault('picks',[]).append(pick)
        task.pop('approval')
        task.setdefault('reviews',[]).append(record)
        if kind=='install' and allow:
            task['installing']=True
            record.update(installed=[],exits=[],outcome='installing')
        lai.save(task)
    if task.get('installing'):
        try:
            install(task,folder,details,record)
            record['outcome']='installed'
        except Exception as exc:
            record['outcome']='failed'
            raise ValueError('Install stopped. Check modified files and command exit codes.') from exc
        finally:
            task.pop('installing')
            lai.save(task)
    return 'Pick recorded' if allow and kind=='pick' else record['outcome']
