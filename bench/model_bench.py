"""Standalone, exclusive benchmark. Exit the worker first."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))  # Import LAI modules when run from bench/.

import argparse
from itertools import product
from concurrent.futures import ThreadPoolExecutor
import json
import time
from filelock import FileLock
import lai
import store
from engine import CFG,Engine,allocation,infer


def probe(case):
    name,prompt,answer = case
    started=time.perf_counter()
    try:
        raw,usage,timing=infer([dict(role='user',content=prompt)],128,240)
        correct=json.loads(raw)==answer
        return dict(case=name,passed=correct,seconds=time.perf_counter()-started,
                    tokens=usage['total_tokens'],timings=timing)
    except Exception as e:
        return dict(case=name,passed=False,error=type(e).__name__,seconds=time.perf_counter()-started)


def suite(model,context,slots,quick):
    request = ('instruction','Return only JSON with key answer set to the lowercase word blue.',{'answer':'blue'})
    tests=[request,('structured','Return JSON object with sorted numeric array under key n for 4,1,7.',{'n':[1,4,7]}),
           ('tool','To open calc.py return JSON with action read and path equal to the filename.',{'action':'read','path':'calc.py'})]
    if not quick:
        tests += [('long',' filler'*(context//2)+' Code is 739.'+' filler'*(context//2-512)+
                   ' Return JSON with code as a number.',{'code':739})]
    rows=list(map(probe,tests))
    started=time.perf_counter()
    with ThreadPoolExecutor(slots) as pool:
        parallel=list(pool.map(probe,[request]*2))
    rows.append(dict(case='parallel',passed=all(r['passed'] for r in parallel),
                     seconds=time.perf_counter()-started,tokens=sum(r.get('tokens',0) for r in parallel)))
    if not quick:
        for name,goal,role in [
            ('explore','Read calc.py. Report the exact arithmetic operator only as your summary.','reviewer'),
            ('bug','Read calc.py and correct add so that it sums both inputs.','debugger'),
            ('implementation','Implement add and a new function double(x) returning twice x in calc.py.','developer')]:
            project=CFG['projects']['demo']
            project['permissions']=dict(edit='allow',docker='allow')
            project['checks']=[['python','-m','unittest','-v']]
            if name=='explore':
                project['checks']=[['python','-m','compileall','-q','.']]
            if name=='implementation':
                project['checks'].append(['python','-c','import calc; assert calc.double(13)==26 and calc.double(-2)==-4'])
            uid=lai.submit('demo',goal,role,model)
            t=lai.read(lai.folder(uid)/'task.json')
            if name=='explore':
                t['expected_summary']='-'
            t.update(status='running',start=time.time())
            lai.save(t)
            lai.run(t)
            ok=t['status']=='passed'
            if name=='explore':
                ok=ok and t['summary']=='-'
            rows.append(dict(case=name,passed=ok,seconds=t['seconds'],tokens=t['tokens'],id=uid))
    return rows


def main():
    parser=argparse.ArgumentParser()
    for arg,default in [('models','small'),('devices','gpu,cpu'),('threads','12'),('contexts','16384'),
                        ('slots','2'),('kv','q8_0')]:
        parser.add_argument('--'+arg,default=default)
    parser.add_argument('--quick',action='store_true')
    args=parser.parse_args()
    engine=Engine()
    lai.demo()
    with FileLock(store.S/'worker.lock',timeout=0):
        for model,dev,t,c,n,kv in product(*(v.split(',') for k,v in vars(args).items() if k!='quick')):
            CFG.update(threads=int(t),context=int(c),slots=int(n),kv=kv,
                       context_pool=int(c)*int(n),max_context=int(c),role_context={})
            row=dict(model=model,device=dev,threads=int(t),context=int(c),slots=int(n),kv=kv)
            try:
                if dev=='gpu':
                    allocation(model,'development')
                start=time.perf_counter()
                engine.load(model,dev)
                row['load_s']=time.perf_counter()-start
                rows=suite(model,int(c),int(n),args.quick)
                row.update(cases=rows,elapsed=time.perf_counter()-start,
                           passed=sum(r['passed'] for r in rows),escalations=sum(not r['passed'] for r in rows),
                           tokens=sum(r.get('tokens',0) for r in rows),cloud_tokens=None)
                row['successes_per_second']=row['passed']/row['elapsed']
            except Exception as e:
                row['error']=str(e)[:150]
            finally:
                engine.stop()
            print(json.dumps({k:v for k,v in row.items() if k!='cases'}),flush=True)
            with (store.S/'benchmark.jsonl').open('a') as f:
                f.write(json.dumps(row)+'\n')


if __name__=='__main__':
    main()
