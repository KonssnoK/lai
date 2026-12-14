"""Exercise context admission, mixed role sizes and Docker with an isolated CPU worker."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))  # Import LAI modules when run from bench/.

import uuid

import engine
import lai
import store
from agent import check
from engine import CFG


def main():
    run=engine.S/'pool-smoke'/uuid.uuid4().hex
    run.mkdir(parents=True)
    store.S=engine.S=run
    CFG.update(port=CFG['port']+2,slots=4,context_pool=32768,max_context=32768)
    engine.API=f"http://127.0.0.1:{CFG['port']}"
    CFG['projects']['demo']['path']=str(run/'demo')
    lai.demo()
    lai.profile('creative')
    # Validation must observe the original bug even before the model edits.
    spec=CFG['projects']['demo']
    spec['permissions']=dict(edit='allow',docker='allow')
    output=check(run,run/'demo',{'calc.py','test_calc.py'},
                 dict(spec,checks=[spec['commands']['inspect']]),lambda:30)
    assert output[0]['exit']==1 and 'AssertionError' in output[0]['output'],output
    jobs=[dict(project='demo',model='small',role='debugger',context=n,
               goal='Read calc.py and fix add to sum its inputs. Write the corrected file then finish.')
          for n in (8192,8192,8192,8192,32768)]
    ids=lai.parallel(jobs)
    lai.worker(exit_when_idle=True)
    tasks=[lai.read(lai.folder(uid)/'task.json') for uid in ids]
    for t in tasks:
        print(t['context'],t['status'],t['tokens'],t['seconds'],t['escalation'])
    assert all(t['status']=='passed' for t in tasks)
    first=tasks[:4]
    assert max(t['start'] for t in first)<min(t['start']+t['seconds'] for t in first)
    assert tasks[-1]['start']>=max(t['start']+t['seconds'] for t in first)-.001
    print('Four 8K tasks overlapped. The 32K task waited until all four finished.')


if __name__=='__main__':
    main()
