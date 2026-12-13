from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess as sp
import sys
import time
import uuid
import os
import psutil

from filelock import FileLock, Timeout
from mcp.server.fastmcp import FastMCP

from agent import execute, clean, git, SECRET
from engine import CFG, S, ROOT, Engine, allocation, hardware, comfy

mcp = FastMCP('lai')


def write(path,data):
    tmp = path.with_suffix('.'+uuid.uuid4().hex)
    tmp.write_text(json.dumps(data),encoding='utf8')
    for _ in range(50):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            time.sleep(.02)
    raise RuntimeError('State busy')


def read(path,default=None):
    return json.loads(path.read_text('utf8')) if path.exists() else default


def folder(task_id):
    if not re.fullmatch('[a-f0-9]{32}',task_id):
        raise ValueError('Invalid task ID')
    return S/task_id


def save(task):
    write(folder(task['id'])/'task.json',task)


def tasks():
    return sorted((read(p) for p in S.glob('*/task.json') if re.fullmatch('[a-f0-9]{32}',p.parent.name)),
                  key=lambda t:t['created'])


@mcp.tool()
def options() -> dict:
    """List authorized projects, roles and models."""
    return {k:list(CFG[k]) for k in ('projects','models','roles')}


@mcp.tool()
def submit(project:str,goal:str,role:str='developer',model:str='',expected_summary:str|None=None) -> str:
    """Queue an independent task. Use only a registered project and a secret-free goal."""
    model = model or CFG['default_model']
    if project not in CFG['projects'] or role not in CFG['roles'] or model not in CFG['models']:
        raise ValueError('Unknown option')
    if not 1<=len(goal)<=4000 or SECRET.search(goal) or (expected_summary and
            (len(expected_summary)>900 or SECRET.search(expected_summary))):
        raise ValueError('Invalid or sensitive goal')
    with FileLock(S/'queue.lock'):
        if sum(t['status'] in ('queued','running') for t in tasks())>=32:
            raise ValueError('Queue full')
        uid = uuid.uuid4().hex
        folder(uid).mkdir()
        save(dict(id=uid,project=project,role=role,model=model,goal=goal,created=time.time(),
                  status='queued',tokens=0,summary='',modified=[],validation=[],artifacts=[],
                  issues=[],confidence='unverified',escalation=None,expected_summary=expected_summary))
    return uid


@mcp.tool()
def parallel(jobs:list[dict]) -> list[str]:
    """Queue up to eight jobs with submit arguments."""
    if len(jobs)>8:
        raise ValueError('Batch too large')
    return [submit(**job) for job in jobs]


@mcp.tool()
def result(task_id:str,wait_seconds:int=0) -> dict:
    """Concise result. Optionally wait up to 60 seconds for completion."""
    until = time.time()+min(wait_seconds,60)
    while True:
        t = read(folder(task_id)/'task.json')
        if not t:
            raise ValueError('Unknown task')
        if t['status'] not in ('running','queued') or time.time()>=until:
            return {k:v for k,v in t.items() if k not in ('goal','timings','created','start','expected_summary')}
        time.sleep(.5)


@mcp.tool()
def cancel(task_id:str) -> str:
    """Cancel at the next safe step boundary."""
    if result(task_id)['status'] in ('queued','running'):
        (folder(task_id)/'cancel').touch()
        return 'requested'
    return 'already finished'


@mcp.tool()
def retry(task_id:str) -> str:
    """Retry a failed task in a new worktree."""
    t = read(folder(task_id)/'task.json')
    if t['status'] not in ('escalated','cancelled'):
        raise ValueError('Not retryable')
    return submit(t['project'],t['goal'],t['role'],t['model'],t.get('expected_summary'))


@mcp.tool()
def detail(task_id:str,kind:str='log',offset:int=0) -> str:
    """Explicitly request a bounded log or patch excerpt, offset in characters."""
    path = folder(task_id)/{'log':'trace.jsonl','patch':'change.patch'}[kind]
    if offset<0:
        raise ValueError()
    return clean(path.read_text('utf8')[offset:offset+3000])


@mcp.tool()
def profile(mode:str) -> str:
    """Set auto, development, creative or mixed after current work drains."""
    if mode not in ('auto','development','creative','mixed'):
        raise ValueError('Unknown profile')
    write(S/'profile.json',mode)
    return mode


@mcp.tool()
def metrics() -> dict:
    """Queue, hardware, task throughput and actual local usage."""
    rows = tasks()
    done = [t for t in rows if t['status'] in ('passed','escalated')]
    passed = sum(t['status']=='passed' for t in done)
    baseline = CFG.get('baseline_cloud_tokens')
    cloud = read(S/'cloud_tokens.json')
    server = read(S/'engine.json')
    if server and time.time()-server['heartbeat']>15:
        server = {'loaded':None,'stale':True}
    return dict(hardware=hardware(),engine=server,profile=read(S/'profile.json','auto'),
                active=[(t['id'],t['role'],round(time.time()-t['start'])) for t in rows if t['status']=='running'],
                queued=[t['id'] for t in rows if t['status']=='queued'],
                passed=passed,escalated=len(done)-passed,
                pass_rate=passed/len(done) if done else None,
                failure_rate=1-passed/len(done) if done else None,
                local_tokens=sum(t['tokens'] for t in rows),cloud_tokens=cloud,
                estimated_saved=baseline*passed-cloud if baseline and cloud is not None else None,
                latest_timings=next((t['timings'] for t in reversed(rows) if t.get('timings')),{}))


def fail(t,error):
    t['status']='cancelled' if isinstance(error,InterruptedError) else 'escalated'
    if t['status']=='escalated':
        reason = 'Git conflict or worktree error' if isinstance(error,sp.CalledProcessError) else type(error).__name__
        if isinstance(error,(RuntimeError,ValueError)):
            reason += ' '+clean(error)[:160]
        t.update(escalation=reason,issues=[reason])


def run(t):
    try:
        execute(t,folder(t['id']),save)
    except Exception as error:
        fail(t,error)
    t['seconds']=round(time.time()-t['start'],3)
    save(t)


def worker():
    engine = Engine()
    with FileLock(S/'worker.lock',timeout=0),ThreadPoolExecutor(CFG['slots']) as pool:
        for t in tasks():
            if t['status']=='running':
                fail(t,RuntimeError('Worker interrupted'))
                save(t)
        busy = []
        last = time.time()
        try:
            while True:
                if len(sys.argv)>2 and not busy and not any(
                    psutil.pid_exists(int(p.stem)) for p in S.glob('*.client') if p.stem.isdigit()
                ) and not any(t['status']=='queued' for t in tasks()):
                    break
                busy = [f for f in busy if not f.done()]
                mode = read(S/'profile.json','auto')
                if not busy and engine.key and (time.time()-last>300 or
                    (engine.key[1]=='gpu' and (mode=='creative' or
                     (mode=='auto' and comfy() is not None) or (mode=='mixed' and comfy())))):
                    engine.stop()
                write(S/'engine.json',dict(loaded=engine.key,heartbeat=time.time()))
                for t in tasks():
                    if t['status']!='queued':
                        continue
                    if (folder(t['id'])/'cancel').exists():
                        t.update(status='cancelled')
                        save(t)
                        continue
                    if len(busy)>=CFG['slots']:
                        break
                    try:
                        key = (t['model'],allocation(t['model'],mode,engine.key))
                        if busy and engine.key!=key:
                            break
                        engine.load(*key)
                        t.update(status='running',start=time.time(),device=key[1])
                        save(t)
                        busy.append(pool.submit(run,t))
                    except Exception as error:
                        fail(t,error)
                        save(t)
                if busy:
                    last=time.time()
                time.sleep(1)
        finally:
            engine.stop()
            write(S/'engine.json',dict(loaded=None,heartbeat=time.time()))


def demo():
    path = S/'demo'
    if (path/'.git').exists():
        return
    path.mkdir(exist_ok=True)
    git(path,'init','-b','main')
    (path/'calc.py').write_text('def add(a, b):\n    return a - b\n')
    (path/'test_calc.py').write_text('import unittest, calc\nclass Test(unittest.TestCase):\n def test_add(self):\n  self.assertEqual(calc.add(3, 5), 8)\n  self.assertEqual(calc.add(-2, 1), -1)\n')
    git(path,'add','calc.py','test_calc.py')
    git(path,'-c','user.name=LAI','-c','user.email=demo@localhost','commit','-m','Fixture')


if __name__=='__main__':
    cmd = sys.argv[1] if len(sys.argv)>1 else 'mcp'
    if cmd=='worker':
        try:
            worker()
        except Timeout:
            pass
    elif cmd=='mcp':
        marker = S/f'{os.getpid()}.client'
        marker.touch()
        with (S/'worker.log').open('ab') as log:
            proc = sp.Popen([sys.executable,ROOT/'lai.py','worker','auto'],cwd=ROOT,stdin=sp.DEVNULL,stdout=log,stderr=log)
        try:
            mcp.run()
        finally:
            marker.unlink(missing_ok=True)
    elif cmd=='demo':
        demo()
        print(submit('demo','Fix add in calc.py to return the sum. Read calc.py first and finish after writing.'))
    elif cmd=='metrics':
        print(json.dumps(metrics(),indent=2))
    elif cmd=='result':
        print(json.dumps(result(sys.argv[2]),indent=2))
    elif cmd=='profile':
        print(profile(sys.argv[2]))
