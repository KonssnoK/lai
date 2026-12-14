"""Per-task access requests within an owner's ceiling."""
import json
import tempfile
import threading
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import access
import agent
import lai
import permissions
import store

FIX='def add(a, b):\n    return a + b\n'


class AccessTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),permissions=dict(edit='allow',docker='allow'),
                             editable=['calc.py'])):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()

    def test_resolve_ceiling_and_deny(self):
        project={'files':['*.py'],'editable':['lai_*.py'],'access':{'read':['*'],'write':['tools/*']}}
        granted,pending=access.resolve(project,{'read':['planning/*.md'],'write':['tools/x.py','game/y.rpy']})
        self.assertEqual(granted,{'read':['planning/*.md'],'write':['tools/x.py']})
        self.assertEqual(pending,{'write':['game/y.rpy']})
        with self.assertRaisesRegex(ValueError,'deny list'):
            access.resolve(project,{'read':['config/.env']})
        with self.assertRaises(ValueError):
            access.validate({'read':['../outside']})
        self.assertIn('access',lai.options())

    def test_submit_refuses_unreachable_paths_and_grants_inside_ceiling(self):
        with self.assertRaisesRegex(ValueError,'tools/new.py .new file, but not editable'):
            lai.submit('demo','Create tools/new.py.')
        with patch.dict(lai.CFG['projects']['demo'],access={'read':['*'],'write':['*']}):
            uid=lai.submit('demo','Create tools/new.py.',access={'write':['tools/new.py']})
        record=lai.result(uid)['access']
        self.assertEqual((record['granted'],record['pending']),({'write':['tools/new.py']},{}))

    def run_agent(self,uid,replies):
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='running',start=time.time())
        lai.save(task)
        def infer(messages,*a,**k):
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        return task

    def test_granted_write_lets_the_agent_create_the_file(self):
        with patch.dict(lai.CFG['projects']['demo'],access={'read':['*'],'write':['*']}):
            uid=lai.submit('demo','Create tools/new.py.',access={'write':['tools/new.py']})
            task=self.run_agent(uid,iter([dict(action='write',path='tools/new.py',text='x=1\n'),
                                          dict(action='finish',summary='done'),dict(action='finish',summary='done')]))
        self.assertEqual(task['status'],'passed')
        self.assertIn('tools/new.py',task['modified'])

    def test_beyond_ceiling_waits_for_owner(self):
        uid=lai.submit('demo','Create tools/new.py.',access={'write':['tools/new.py']})
        self.assertEqual(lai.result(uid)['access']['pending'],{'write':['tools/new.py']})
        def approve():
            for _ in range(100):
                t=lai.read(lai.folder(uid)/'task.json')
                if t.get('approval'):
                    self.assertEqual(t['approval']['kind'],'access')
                    permissions.decide(lai.folder(uid),t['approval']['id'],True)
                    return
                time.sleep(.05)
        threading.Thread(target=approve).start()
        task=self.run_agent(uid,iter([dict(action='write',path='tools/new.py',text='x=1\n'),
                                      dict(action='finish',summary='done'),dict(action='finish',summary='done')]))
        self.assertEqual(task['status'],'passed')
        self.assertEqual((task['access']['granted'],task['access']['approved']),({'write':['tools/new.py']},True))

    def test_deny_list_wins_inside_the_task(self):
        with patch.dict(lai.CFG['projects']['demo'],access={'read':['*'],'write':['*']}):
            uid=lai.submit('demo','Fix add.',access={'write':['*']})
            seen=[]
            def infer(messages,*a,**k):
                seen.append(messages[-1]['content'])
                return json.dumps([dict(action='write',path='app.secret.txt',text='x'),dict(action='finish',summary='done')][min(len(seen)-1,1)]),dict(total_tokens=1),{}
            task=lai.read(lai.folder(uid)/'task.json')
            with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
                try:
                    agent.execute(task,lai.folder(uid),lai.save)
                except RuntimeError:
                    pass
        self.assertIn('deny list',seen[1])
