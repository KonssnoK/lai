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


class LiveReadTests(AccessTests):
    def test_agent_reads_granted_live_files_only(self):
        art=self.d/'art'
        (art/'jobs').mkdir(parents=True)
        (art/'jobs'/'r1.json').write_text('{"seeds": 8}')
        (art/'private.json').write_text('{"no": 1}')
        with patch.dict(lai.CFG['projects']['demo'],access={'read':['*'],'write':['*']},live_mounts={'art':{'path':str(art)}}):
            with self.assertRaisesRegex(ValueError,'no live mount'):
                lai.submit('demo','Fix add.',access={'read':['/live/other/*.json']})
            with self.assertRaises(ValueError):
                lai.submit('demo','Fix add.',access={'write':['/live/art/x.json']})  # live paths are read-only
            uid=lai.submit('demo','Fix add.',access={'read':['/live/art/jobs/*.json']})
            seen=[]
            replies=iter([dict(action='read',path='/live/art/jobs/r1.json'),dict(action='read',path='/live/art/private.json'),
                          dict(action='read',path='/live/art/../escape.json'),dict(action='write',path='calc.py',text=FIX),
                          dict(action='finish',summary='done'),dict(action='finish',summary='done')])
            def infer(messages,*a,**k):
                seen.append(messages[-1]['content'] if isinstance(messages[-1]['content'],str) else '')
                if len(seen)==1:
                    seen.append(messages[0]['content'])
                return json.dumps(next(replies)),dict(total_tokens=1),{}
            task=lai.read(lai.folder(uid)/'task.json')
            with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
                agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn('/live/art/jobs/*.json',seen[1])          # the prompt names the granted live files
        self.assertEqual(seen[2],'{"seeds": 8}')
        self.assertIn('not in this task\'s read access',seen[3])
        self.assertIn('not in this task\'s read access',seen[4])
        self.assertIn('live_mounts',lai.options())

    def test_agent_lists_task_and_granted_live_folders(self):
        art=self.d/'art'
        (art/'jobs'/'old').mkdir(parents=True)
        (art/'jobs'/'r1.json').write_text('{}')
        (art/'private.json').write_text('{}')
        with patch.dict(lai.CFG['projects']['demo'],access={'read':['*'],'write':['*']},live_mounts={'art':{'path':str(art)}}):
            uid=lai.submit('demo','Fix add.',access={'read':['/live/art/jobs']})
            seen=[]
            replies=iter([dict(action='list',path='/live/art/jobs'),dict(action='list',path='/live/art'),
                          dict(action='list',path='/live/art/../..'),dict(action='list',path='missing_dir'),
                          dict(action='write',path='calc.py',text=FIX),dict(action='finish',summary='done'),
                          dict(action='finish',summary='done')])
            def infer(messages,*a,**k):
                seen.append(messages[-1]['content'] if isinstance(messages[-1]['content'],str) else '')
                return json.dumps(next(replies)),dict(total_tokens=1),{}
            task=lai.read(lai.folder(uid)/'task.json')
            with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
                agent.execute(task,lai.folder(uid),lai.save)
        self.assertEqual(seen[1],'/live/art/jobs/old/\n/live/art/jobs/r1.json')
        self.assertEqual(seen[2],'/live/art/jobs/')  # private.json is outside the grant
        self.assertIn('list a /live/<alias>/<folder>',seen[3])
        self.assertIn('No task files under missing_dir/',seen[4])
