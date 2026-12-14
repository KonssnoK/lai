from pathlib import Path
import tempfile
import threading
import time
from unittest import TestCase
from unittest.mock import patch

import agent
import dashboard
import lai
import runner
import store
import permissions
import sandbox
import toolbox


class ToolTests(TestCase):
    def setUp(self):
        state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',state))
        self.enterContext(patch.dict(lai.CFG,tools=dict(web=True,max_calls=2)))
        uid=lai.prompt('Compute six times seven',model='small',tools=['python'])
        self.folder=lai.folder(uid)
        self.task=lai.read(self.folder/'task.json')
        self.task.update(status='running',start=time.time())
        self.action=dict(action='python',code='print(6*7)')

    def decision(self,allow):
        def save(task):
            lai.save(task)
            if 'approval' not in task:
                return
            pending,=dashboard.action('pending',{})
            self.assertEqual(set(lai.result(task['id'])['approval']),{'kind','expires'})
            params=dict(task_id=task['id'],request_id=pending['id'],allow=allow)
            with self.assertRaises(ValueError):
                dashboard.action('review',dict(params,request_id='stale'))
            dashboard.action('review',params)
            with self.assertRaises(ValueError):
                dashboard.action('review',params)
        return save

    def test_denial_stops_execution(self):
        with patch.object(sandbox,'check') as run,self.assertRaisesRegex(RuntimeError,'denied'):
            toolbox.invoke(self.task,self.folder,self.decision(False),lambda:2,self.action)
        run.assert_not_called()
        self.assertEqual(self.task['reviews'][0]['outcome'],'denied')
        self.assertFalse(dashboard.action('pending',{}))

    def test_expiry_cancel_and_policy(self):
        self.enterContext(patch.object(permissions,'window',return_value=.3))
        for kind in ('edit','docker'):
            with self.assertRaisesRegex(RuntimeError,'expired'):
                permissions.review(self.task,self.folder,lai.save,lambda:0,kind,{})
            with self.assertRaisesRegex(RuntimeError,'Blocked'):
                permissions.review(self.task,self.folder,lai.save,lambda:1,kind,{},'deny')
        with self.assertRaisesRegex(RuntimeError,'Blocked'):
            permissions.review(self.task,self.folder,lai.save,lambda:1,'host_python',{},'allow')
        (self.folder/'cancel').touch()
        with self.assertRaises(InterruptedError):
            permissions.review(self.task,self.folder,lai.save,lambda:1,'python',{})
        self.assertNotIn('approval',self.task)

    def test_chat_tool_roundtrip(self):
        usage=dict(total_tokens=12,completion_tokens=4)
        turns=[('{"action":"python","code":"print(6*7)"}',usage,{}),
               ('{"action":"finish"}',usage,{}),('42',usage,{})]
        save=lai.save
        def approve(task):
            save(task)
            if 'approval' in task:
                self.assertEqual(task['approval']['details']['code'],'print(6*7)')
                permissions.decide(self.folder,task['approval']['id'],True)
        with patch.object(runner,'infer',side_effect=turns),patch.object(runner,'save',approve),\
                patch.object(sandbox,'check',return_value=[{'exit':0,'output':'42'}]) as run:
            lai.answer(self.task)
        run.assert_called_once()
        self.assertEqual(self.task['tokens'],36)
        self.assertEqual(lai.read(self.folder/'answer.json'),'42')
        self.assertFalse(list(self.folder.glob('decision-*')))
        self.assertEqual(self.task['reviews'][0]['outcome'],'allowed')

    def test_project_edit_and_final_check_need_approval(self):
        with patch.dict(lai.CFG['projects']['demo'],path=str(store.S/'demo'),permissions={}):
            lai.demo()
            for kind,reply in [('edit','{"action":"write","path":"calc.py","text":"pass"}'),
                               ('docker','{"action":"finish","summary":"ok"}')]:
                uid=lai.submit('demo','fix',model='small')
                folder=lai.folder(uid)
                task=lai.read(folder/'task.json')
                task['status']='running'
                with patch.object(agent,'infer',return_value=(reply,dict(total_tokens=5),{})), \
                        patch.object(agent,'check') as run,self.assertRaisesRegex(RuntimeError,'denied: '+kind):
                    agent.execute(task,folder,self.decision(False))
                run.assert_not_called()
                self.assertEqual((folder/'tree/calc.py').read_bytes(),(store.S/'demo/calc.py').read_bytes())

    def test_tools_are_scoped(self):
        for name in ('host_python','mcp_unknown','shell'):
            with self.assertRaises(ValueError):
                toolbox.validate([name])
        with self.assertRaises(ValueError):
            toolbox.validate(['python'],dict(tools=[]))
        lai.CFG['tools']['host_python']=True
        with self.assertRaises(ValueError):
            toolbox.validate(['host_python'],{})
        self.assertEqual(toolbox.validate(['host_python'],dict(tools=['host_python'])),['host_python'])
        with self.assertRaisesRegex(RuntimeError,'unavailable'):
            toolbox.invoke(self.task,self.folder,lai.save,lambda:0,dict(action='web_search'))
        self.task['tool_calls']=2
        with self.assertRaisesRegex(RuntimeError,'limit'):
            toolbox.invoke(self.task,self.folder,lai.save,lambda:1,self.action)

    def test_outbound_requests(self):
        lai.CFG['tools']['domains']=['example.org']
        for url in ('file:///x','https://user@example.org','https://example.net','https://example.org:8080'):
            with self.assertRaises(ValueError):
                toolbox.public_url(url)
        self.task['tools']=['fetch_page']
        with patch.object(toolbox,'external',return_value='Example') as call:
            result=toolbox.invoke(self.task,self.folder,self.decision(True),lambda:2,
                                  dict(action='fetch_page',url='https://example.org/'))
        self.assertEqual(result,'Example')
        self.assertEqual(call.call_args.args[1],'fetch_content')

    def test_approval_window_and_paused_clock(self):
        from common import task_clock
        with patch.dict(lai.CFG['projects']['demo'],permissions={'approval_minutes':60}):
            task=dict(self.task,project='demo')
            self.assertEqual(permissions.window(task),3600)
            remaining=task_clock(task,self.folder,.5)
            def save(t):
                lai.save(t)
                if t.get('approval'):
                    self.assertGreater(t['approval']['expires']-time.time(),3500)
                    def later():
                        time.sleep(.8)
                        permissions.decide(self.folder,t['approval']['id'],True)
                    threading.Thread(target=later).start()
            permissions.review(task,self.folder,save,remaining,'edit',{})
            # The 0.8 s wait for the owner did not use the 0.5 s task budget.
            self.assertGreater(remaining(),.1)
            self.assertGreater(task['paused_seconds'],.7)
        with patch.dict(lai.CFG['projects']['demo'],permissions={'approval_minutes':0}),self.assertRaises(RuntimeError):
            permissions.window(dict(project='demo'))
