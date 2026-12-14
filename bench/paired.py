"""Opt-in paired Codex usage measurement with a synthetic, isolated addition bug."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))  # Import LAI modules when run from bench/.

import argparse
import ast
import json
import shutil
import subprocess
import tempfile
import time
import uuid

import cloud_usage
import engine
import lai
import store


SOURCE='def add(a, b):\n    return a - b\n'
GOAL='Fix add(a,b) so it returns the sum for any two integers. Preserve the function signature.'
REFERENCE=ast.dump(ast.parse(SOURCE.replace('a - b','a + b')))


def valid(text):
    try:
        return ast.dump(ast.parse(text.strip().removeprefix('```python').removesuffix('```').strip()))==REFERENCE
    except SyntaxError:
        return False


def local_fix(run):
    engine.S=store.S=run
    cfg=engine.CFG
    cfg.update(port=18189,slots=1,context_pool=8192,max_context=8192,context=8192,role_context={})
    engine.API='http://127.0.0.1:18189'
    cfg['projects']={'demo':dict(path=str(run/'demo'),files=['*.py'],editable=['calc.py'],
                                permissions=dict(edit='allow',docker='allow'),
                                image='python:3.12-alpine',checks=[['python','-m','unittest','-v']])}
    cfg['roles']={'developer':'Implement the requested correction in calc.py.'}
    lai.demo()
    assert (run/'demo/calc.py').read_text()==SOURCE
    uid=lai.submit('demo',GOAL+' Read calc.py, write corrected calc.py, then finish.',model='small')
    lai.profile('creative')
    lai.worker(exit_when_idle=True)
    task=lai.result(uid)
    correction=(lai.folder(uid)/'tree/calc.py').read_text()
    if task['status']!='passed' or not valid(correction):
        raise RuntimeError('Local acceptance failed')
    lai.write(run/'verified.json',dict(tokens=task['tokens'],id=uid))
    return 'Unit tests passed.\n'+ast.unparse(ast.parse(correction))


def invoke(arm,run,model):
    cli=shutil.which('codex.exe')
    if not cli:
        raise RuntimeError('Codex CLI required')
    options=['model_reasoning_effort="low"','features.shell_tool=false',
             'features.apps=false','features.plugins=false','web_search="disabled"']
    args=[cli,'exec','--ignore-user-config','--ephemeral','--json','--skip-git-repo-check',
          '--sandbox','read-only','--model',model]
    for option in options:
        args+=['-c',option]
    start=time.perf_counter()
    payload=SOURCE if arm=='baseline' else local_fix(run)
    local_seconds=time.perf_counter()-start if arm=='hybrid' else 0
    instruction=(GOAL+' Use no tools. Return only the corrected two-line Python function without markdown. '
                 +'If already correct, return it unchanged.\n'+payload)
    with tempfile.TemporaryDirectory() as work:
        result=subprocess.run(args+['-'],input=instruction,cwd=work,capture_output=True,encoding='utf8',
                              errors='replace',timeout=200)
        seconds=time.perf_counter()-start
    events=[json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
    if result.returncode:
        reason=next((e.get('message') for e in events if e.get('type')=='error'),None)
        raise RuntimeError(lai.clean(reason or result.stderr[-400:])[:400])
    items=[e['item'] for e in events if e.get('type')=='item.completed']
    calls=[i.get('tool') for i in items if i['type']=='mcp_tool_call' and i.get('status')=='completed']
    answers=[i['text'] for i in items if i['type']=='agent_message']
    counts=cloud_usage.totals(result.stdout.splitlines())
    generated=sum(e['usage']['output_tokens'] for e in events if e.get('type')=='turn.completed')
    counts.update(local_seconds=round(local_seconds,3),seconds=round(seconds,3),tasks_per_minute=round(60/seconds,3),
                  tokens_per_second=round(counts['tokens']/seconds,2),
                  output_per_second=round(generated/seconds,2),output_tokens=generated)
    print(arm,counts,calls,flush=True)
    if calls or not answers or not valid(answers[-1]):
        raise RuntimeError('Acceptance failed or wrong tool. No savings recorded. Events: '+str([i['type'] for i in items]))
    lai.write(run/(arm+'.json'),counts)
    return counts


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--use-cloud',required=True,action='store_true')
    parser.add_argument('--model',default='gpt-6-luna')
    args=parser.parse_args()
    run=engine.S/'paired'/uuid.uuid4().hex
    run.mkdir(parents=True)
    a=invoke('baseline',run,args.model)
    b=invoke('hybrid',run,args.model)
    verified=lai.read(run/'verified.json')
    pair=dict(model=args.model,baseline=a,hybrid=b,local_tokens=verified['tokens'],
              saved_tokens=a['tokens']-b['tokens'])
    lai.write(run/'paired.json',pair)
    print(json.dumps(pair))
