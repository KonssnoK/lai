"""The vision chain step: yes/no questions per exported image, answered through internal compare jobs."""
import json
import tempfile
import threading
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

import lai
import runner
import script_job
import store


class VisionStepTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        self.art=self.d/'art'
        self.art.mkdir()
        Image.new('RGB',(32,32),'red').save(self.art/'ref.png')
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),image='img',permissions=dict(docker='allow'),
                             commands={'render':['python','r.py'],'sheet':['python','s.py']},
                             live_mounts={'art':{'path':str(self.art)}})):
            p.start()
            self.addCleanup(p.stop)
        self.vision_model=next(k for k,m in lai.CFG['models'].items() if m.get('mmproj'))
        self.spec={'questions':[{'q':'Is the arm raised?','pass_if':'yes','check':'raised_arm'},{'q':'Any extra object?','pass_if':'no'}],
                   'reference':'/live/art/ref.png','model':self.vision_model}
        lai.demo()

    def test_validation(self):
        for bad in ({'questions':[]},{'questions':[{'q':'x','pass_if':'maybe'}]},
                    dict(self.spec,reference='/live/art/../secret.png'),dict(self.spec,reference='/etc/passwd'),
                    dict(self.spec,model='small')):
            with self.assertRaises(ValueError,msg=str(bad)[:60]):
                lai.run_script('demo','render',then=['vision'],vision=bad)
        with self.assertRaises(ValueError):
            lai.run_script('demo','vision')  # not a first step
        with self.assertRaises(ValueError):
            store.enqueue('demo','x','reviewer',self.vision_model,4096,'off',compare=[{'file':str(self.art/'ref.png')}])  # fine to queue...
            runner.compare(dict(lai.read(lai.folder(lai.tasks()[-1]['id'])/'task.json'),questions=None))  # ...but not to run as a client view

    def test_questions_mode_answers_each_question(self):
        uid=store.enqueue('demo','q','reviewer',self.vision_model,4096,'off',compare=[{'file':str(self.art/'ref.png'),'label':'candidate'}],
                          questions=self.spec['questions'],internal=True,mode='read_only')
        task=lai.read(lai.folder(uid)/'task.json')
        reply={'answers':[{'answer':'yes','confidence':.9,'notes':'arm up'},{'answer':'yes','confidence':.8,'notes':'a bag'}]}
        with patch.object(runner,'infer',return_value=(json.dumps(reply),{'total_tokens':5},{})):
            runner.compare(task)
        self.assertEqual(task['status'],'rejected')
        self.assertEqual([a['ok'] for a in task['answers']],[True,False])
        self.assertEqual(task['answers'][0]['trust'],'unverified')
        self.assertIn('Any extra object? -> yes',task['summary'])

    def test_chain_render_vision_sheet(self):
        uid=lai.run_script('demo','render',then=['vision','sheet'],vision=self.spec)
        task=lai.read(lai.folder(uid)/'task.json')
        calls=[]
        def fake_check(folder,root,files,spec,remaining,cancel=None,live=False,keep_failed=False,step=None):
            n=len(calls)
            calls.append(spec['checks'][0][1])
            if n==0:
                out=folder/'render-0'
                out.mkdir()
                for name in ('a.png','b.png','a_mask.png'):
                    Image.new('RGB',(16,16),'blue').save(out/name)
                return [dict(command=spec['checks'][0],exit=0,output='ok',images=[f'render-0/{x}' for x in ('a.png','b.png','a_mask.png')])]
            shelf=folder/'inputs'/'steps'/'1'/'result.json'
            calls.append(json.loads(shelf.read_text()))
            return [dict(command=spec['checks'][0],exit=0,output='sheet',images=[])]
        def answer_jobs():
            for _ in range(200):
                kids=[t for t in lai.tasks() if t.get('parent_task')==uid]
                if len(kids)==2:
                    break
                time.sleep(.05)
            for t in kids:
                ok=t['compare'][-1]['label'].endswith('a.png')
                t.update(status='passed' if ok else 'rejected',answers=[{'q':'Is the arm raised?','answer':'yes' if ok else 'no','ok':ok}])
                lai.save(t)
        threading.Thread(target=answer_jobs).start()
        task.update(status='running',start=time.time())
        with patch.object(script_job,'check',fake_check),patch.object(script_job,'VISION_POLL',.05),patch.object(runner.assets,'publish'):
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'passed',task.get('escalation'))
        self.assertEqual(calls[0],'r.py')
        report={e['file']:e['pass'] for e in task['script_result']['vision']['images']}
        self.assertEqual(report,{'a.png':True,'b.png':False})  # the mask was skipped
        self.assertEqual({e['file'] for e in calls[2]['images']},{'a.png','b.png'})  # sheet saw the vision result
        kid=lai.read(lai.folder(task['vision_tasks']['a.png'])/'task.json')
        self.assertEqual(kid['compare'][0]['label'],'reference /live/art/ref.png')
