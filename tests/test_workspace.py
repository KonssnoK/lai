import json
import tempfile
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import agent
import lai
import runner
import store
import permissions
import workspace


class WorkspaceTests(TestCase):
    def setUp(self):
        state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',state))
        self.repo=state/'demo'
        self.enterContext(patch.dict(lai.CFG['projects']['demo'],path=str(self.repo),permissions={}))
        lai.demo()
        self.path=self.repo/'calc.py'
        self.path.write_text('dirty = 42\n')
        self.answer=dict(action='finish',summary='ok')
        self.edit=dict(action='write',path='calc.py',text='updated = 42\n')

    def execute(self,uid,*actions,decision=None):
        folder=lai.folder(uid)
        task=lai.read(folder/'task.json')
        task.update(status='running',start=time.time())
        save=lai.save
        calls=[]
        def record(t):
            save(t)
            request=t.get('approval')
            if request:
                allow=True if not decision else decision(request)
                permissions.decide(folder,request['id'],allow)
        replies=iter(actions)
        def infer(messages,*args):
            calls.append([m['content'] for m in messages])
            return json.dumps(next(replies)),dict(total_tokens=5),{}
        with patch.object(agent,'infer',infer),patch.object(runner,'save',record),\
                patch.object(agent,'check',return_value=[{'exit':0}]):
            lai.run(task)
        return lai.result(uid),calls

    def test_read_only_live(self):
        (self.repo/'draft.txt').write_text('draft')
        (self.repo/'.gitignore').write_text('hidden.txt\n')
        (self.repo/'hidden.txt').write_text('hidden')
        (self.repo/'secret.txt').write_text('password=private')
        uid=lai.chat('demo','Read the workspace',model='small')
        t,calls=self.execute(uid,self.edit,dict(action='read',path='calc.py'),self.answer)
        self.assertEqual(t['answer'],'ok')
        self.assertIn('draft.txt',calls[0][1])
        self.assertNotIn('hidden.txt',calls[0][1])
        self.assertNotIn('secret.txt',calls[0][1])
        self.assertIn('dirty = 42',calls[-1][-1])
        self.assertNotIn('reviews',t)
        self.assertEqual(self.path.read_text(),'dirty = 42\n')
        child=lai.chat('demo','Follow up',parent_id=uid)
        self.assertEqual(lai.result(child)['mode'],'read_only')
        with self.assertRaises(ValueError):
            lai.prompt('Follow up',parent_id=uid,mode='workspace_write')

    def test_publish_after_review(self):
        uid=lai.submit('demo','Edit',mode='workspace_write')
        t,_=self.execute(uid,self.edit,self.answer)
        self.assertEqual(t['status'],'passed',t.get('escalation'))
        self.assertEqual([r['kind'] for r in t['reviews']],['docker','live_edit'])
        self.assertEqual(self.path.read_text(),'updated = 42\n')
        self.assertEqual(agent.git(self.repo,'diff','--cached'),'')

    def test_deny_or_concurrent_edit(self):
        for conflict in (False,True):
            def decide(request,conflict=conflict):
                if request['kind']=='live_edit':
                    if conflict:
                        self.path.write_text('concurrent edit')
                    return conflict
                return True
            uid=lai.prompt('edit',project='demo',mode='workspace_write')
            t,_=self.execute(uid,self.edit,self.answer,decision=decide)
            self.assertEqual(t['status'],'escalated')
            self.assertIn('changed' if conflict else 'denied',t['escalation'])
            self.assertEqual(self.path.read_text(),'concurrent edit' if conflict else 'dirty = 42\n')

    def test_isolated_branch(self):
        uid=lai.prompt('Edit',project='demo',mode='worktree')
        t,_=self.execute(uid,self.edit,self.answer)
        self.assertEqual(t['status'],'passed',t.get('escalation'))
        self.assertNotIn('answer',t)
        next_id=lai.prompt('Read',parent_id=uid)
        t,calls=self.execute(next_id,dict(action='read',path='calc.py'),self.answer)
        self.assertEqual(t['status'],'passed',t.get('escalation'))
        self.assertIn('updated = 42',calls[-1][-1])
        self.assertIn('ok',calls[0])
        self.assertTrue(t['artifacts'])
        self.assertEqual(self.path.read_text(),'dirty = 42\n')

    def test_scope_and_retry(self):
        with self.assertRaises(ValueError):
            lai.prompt('test',project='../demo')
        with self.assertRaises(ValueError):
            lai.submit('demo','test',mode='unsafe')
        uid=lai.chat('demo','edit',mode='workspace_write')
        self.execute(uid,self.edit,self.answer,decision=lambda r:False)
        self.assertEqual(lai.result(lai.retry(uid))['mode'],'workspace_write')

    def test_new_and_ignored_files(self):
        (self.repo/'.gitignore').write_text('ignored.py\n')
        with patch.dict(lai.CFG['projects']['demo'],editable=['*.py']):
            for name in ('ignored.py','fresh.py'):
                uid=lai.submit('demo','Create',mode='workspace_write')
                t,_=self.execute(uid,dict(self.edit,path=name),self.answer)
                if name=='ignored.py':
                    self.assertEqual(t['status'],'escalated')
                    self.assertFalse((self.repo/name).exists())
                else:
                    self.assertEqual(t['status'],'passed',t.get('escalation'))
                    self.assertEqual((self.repo/name).read_text(),'updated = 42\n')

    def test_partial_publish_rolls_back(self):
        (self.repo/'other.py').write_text('other = 1\n')
        calls=[]
        original=workspace.write_one
        def flaky(repo,name,data,old):
            calls.append(name)
            if len(calls)==2:
                raise RuntimeError('Live file changed. Retry with a fresh snapshot: '+name)
            original(repo,name,data,old)
        with patch.dict(lai.CFG['projects']['demo'],editable=['*.py']),patch.object(workspace,'write_one',flaky):
            uid=lai.submit('demo','Edit both',mode='workspace_write')
            t,_=self.execute(uid,self.edit,dict(self.edit,path='other.py'),self.answer)
        self.assertEqual(t['status'],'escalated')
        self.assertEqual(len(calls),2)
        self.assertEqual(self.path.read_text(),'dirty = 42\n')
        self.assertEqual((self.repo/'other.py').read_text(),'other = 1\n')
        self.assertEqual(t['modified'],[])
