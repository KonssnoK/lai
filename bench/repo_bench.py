"""Run independent, validated maintenance tasks against a fixed LAI revision."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))  # Import LAI modules when run from bench/.

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import time
import uuid

from filelock import FileLock
import engine
import lai
import store
from agent import git
from engine import CFG, ROOT, Engine

REV = 'bb75418'
CASES = [
    ('compat','register.py','In register.py commands(), use service_tier=flex instead of fast only for Codex compatibility mode. Keep other behavior.',
     """from register import commands
def run(c, mode): return list(commands(c,Path('/app'),False,mode))[0]
assert run('codex',True)[1:3]==['-c','service_tier=flex']
assert run('codex',False)[1]=='mcp' and run('claude',True)[1]=='mcp'"""),
    ('scope','register.py','Change Claude registration in commands() to project scope for both remove and add. Leave Codex unchanged.',
     """from register import commands
a=list(commands('claude', Path('/p'),True))
assert len(a)==3 and all(c[3:5]==['--scope','project'] for c in a[:2])
assert '--scope' not in next(commands('codex',Path('/p')))"""),
    ('download','install.py','In install.py increase the curl retry count to 6 and the metadata HTTP timeout to 60 seconds. Keep SHA256 checking.',
     """import install, hashlib
from unittest.mock import patch
with patch('urllib.request.urlopen',side_effect=TimeoutError) as url:
 try: install.metadata('test')
 except TimeoutError: pass
 assert url.call_args.kwargs['timeout']==60
with patch('subprocess.run') as run:
 p=Path('test.gguf')
 p.with_suffix('.gguf.part').write_bytes(b'test')
 install.download('test',p,hashlib.sha256(b'test').hexdigest())
 args=run.call_args.args[0]
 assert args[args.index('--retry')+1]=='6'
 try: install.download('test',p,'bad')
 except ValueError: pass
 else: raise AssertionError"""),
    ('helper','install.py','Add a function is_split(name) to install.py. Return a bool. Match filenames ending in -NNNNN-of-NNNNN.gguf with exactly five digits per group. Case insensitive.',
     """from install import is_split
for n in ('a-00001-of-00002.gguf','b-00088-of-00099.GGUF'): assert is_split(n) is True
for n in ('x.gguf','a-1-of-2.gguf','a-00001-of-00002.gguf.part','a-00001-of-00002xgguf'): assert is_split(n) is False""")
]


def fixture(path):
    path.mkdir()
    git(path,'init','-b','main')
    for name in git(ROOT,'ls-tree','-r','--name-only',REV).splitlines():
        p=path/name
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(git(ROOT,'show',REV+':'+name).encode())
    git(path,'add','.')
    git(path,'-c','user.name=LAI','-c','user.email=bench@localhost','commit','-m','Benchmark '+REV)
    for name,editable,_,test in CASES:
        CFG['projects'][name]=dict(path=str(path),files=['*.py','*.md','config.json'],editable=[editable],
            permissions=dict(edit='allow',docker='allow'),
            image='python:3.12-alpine',instructions='Read the target first. Prefer replace with keys path, old, text. Finish promptly.',
            checks=[['python','-c',test]],commands={'compile':['python','-m','compileall','-q','.']})


def trial(case,model):
    name,_,goal,_=case
    uid=lai.submit(name,goal,model=model)
    task=lai.read(lai.folder(uid)/'task.json')
    task.update(start=time.time(),status='running')
    lai.save(task)
    lai.run(task)
    return dict(case=name,id=uid,passed=task['status']=='passed',tokens=task['tokens'],
                seconds=task['seconds'],error=task['escalation'])


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--models',default='small,qwen4,q38,coder')
    parser.add_argument('--slots',default='4')
    parser.add_argument('--device',choices=['cpu','gpu'],default='gpu')
    parser.add_argument('--wait',type=int,default=0,help='Wait up to this many seconds per trial for a model and idle GPU')
    args=parser.parse_args()
    base=engine.S/'repo-bench'
    base.mkdir(exist_ok=True)
    with FileLock(base/'bench.lock',timeout=0):
        if any(t['status'] in ('running','queued') for t in lai.tasks()):
            raise RuntimeError('Wait for primary tasks')
        run=base/uuid.uuid4().hex
        run.mkdir()
        engine.S=store.S=run
        CFG['port']+=1
        engine.API=f"http://127.0.0.1:{CFG['port']}"
        fixture(run/'repository')
        for model in args.models.split(','):
            for slots in map(int,args.slots.split(',')):
                if not 1<=slots<=4:
                    raise ValueError('Choose 1 to 4 slots')
                CFG.update(slots=slots,context=16384,max_context=16384,context_pool=slots*16384,
                           max_steps=7,max_tokens=24000,timeout=210)
                server=Engine()
                row=dict(run=run.name,revision=REV,model=model,device=args.device,slots=slots)
                try:
                    deadline=time.monotonic()+args.wait
                    while True:
                        try:
                            if not (ROOT/'models'/CFG['models'][model]['file']).is_file():
                                raise RuntimeError('Waiting for verified weights')
                            if args.device=='gpu':
                                if engine.comfy():
                                    raise RuntimeError('ComfyUI busy')
                                engine.allocation(model,'development')
                            break
                        except RuntimeError:
                            if time.monotonic()>=deadline:
                                raise
                            time.sleep(5)
                    start=time.perf_counter()
                    server.load(model,args.device)
                    row['load_s']=round(time.perf_counter()-start,3)
                    start=time.perf_counter()
                    with ThreadPoolExecutor(slots) as pool:
                        cases=list(pool.map(lambda c,m=model:trial(c,m),CASES))
                    elapsed=time.perf_counter()-start
                    passed=sum(c['passed'] for c in cases)
                    row.update(seconds=round(elapsed,3),passed=passed,successes_per_second=round(passed/elapsed,4),
                               tokens=sum(c['tokens'] for c in cases),cases=cases)
                except Exception as e:
                    row['error']=str(e)[:200]
                finally:
                    server.stop()
                    log=run/'server.log'
                    if log.exists():
                        log.replace(run/f'{model}-{slots}.log')
                with (base/'results.jsonl').open('a') as f:
                    f.write(json.dumps(row)+'\n')
                print(json.dumps(row),flush=True)


if __name__=='__main__':
    main()
