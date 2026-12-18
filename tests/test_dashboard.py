from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx

import dashboard
import lai
import runner
import scheduler
import store
from engine import CFG, tuning


class DashboardTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state=Path(tmp.name)
        for override in (patch.object(store,'S',self.state),patch.dict(CFG)):
            override.start()
            self.addCleanup(override.stop)
        self.server=dashboard.Console(0)
        threading.Thread(target=self.server.serve_forever,args=(.02,),daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.client=httpx.Client(base_url='http://127.0.0.1:'+str(self.server.server_port),
                                 trust_env=False,headers={'X-LAI':self.server.token})
        self.addCleanup(self.client.close)

    def call(self,op,**params):
        return self.client.post('/api/'+op,json=params).raise_for_status().json()['result']

    def test_browser_boundaries(self):
        page=self.client.get('/')
        self.assertIn(self.server.token,page.text)
        self.assertIn("frame-ancestors 'none'",page.headers['Content-Security-Policy'])
        for headers in [{'Origin':'https://example.com'},{'X-LAI':'no'},{'Sec-Fetch-Site':'cross-site'}]:
            self.assertEqual(self.client.post('/api/profile',json={'mode':'mixed'},headers=headers).status_code,403)
        self.assertEqual(self.client.get('/',headers={'Host':'elsewhere.test'}).status_code,403)
        # Opening the page from a link in another app is a cross-site navigation: the page loads, the data does not.
        nav={'Sec-Fetch-Site':'cross-site','Sec-Fetch-Mode':'navigate','Sec-Fetch-Dest':'document'}
        self.assertEqual(self.client.get('/',headers=nav).status_code,200)
        self.assertEqual(self.client.get('/api/state',headers=nav).status_code,403)
        self.assertEqual(self.client.get('/',headers={'Sec-Fetch-Site':'cross-site'}).status_code,403)
        self.assertEqual(self.client.get('/',headers=dict(nav,Host='elsewhere.test')).status_code,403)
        self.assertEqual(self.client.get('/config.json').status_code,404)
        self.assertFalse((self.state/'profile.json').exists())
        self.assertEqual(self.call('profile',mode='mixed'),'mixed')

    def test_queue_and_settings(self):
        limits=dict(tuning(),slots=3)
        self.assertEqual(self.call('settings',**limits),limits)
        self.assertEqual(self.client.post('/api/settings',json=dict(limits,slots=500)).status_code,400)
        uid=self.call('submit',project='demo',goal='Test fixture',role='debugger')
        self.assertEqual(self.call('task',task_id=uid)['status'],'queued')
        self.assertEqual(self.client.post('/api/settings',json=limits).status_code,400)
        self.assertEqual(self.call('cancel',task_id=uid),'requested')
        task=lai.read(lai.folder(uid)/'task.json')
        task['status']='cancelled'
        lai.save(task)
        retry=self.call('retry',task_id=uid,model='small')
        self.assertEqual(self.call('task',task_id=retry)['model'],'small')

    def test_artifacts(self):
        uid=self.call('submit',project='demo',goal='test')
        path=lai.folder(uid)/'change.patch'
        path.write_bytes(b'patch')
        task=lai.read(lai.folder(uid)/'task.json')
        task['artifacts']=[str(path),str(Path.cwd()/'config.json')]
        lai.save(task)
        self.assertEqual(self.call('detail',task_id=uid,kind='patch'),'patch')
        self.assertEqual(self.client.get(f'/artifact/{uid}/0').content,b'patch')
        self.assertEqual(self.client.get(f'/artifact/{uid}/1').status_code,404)
        self.assertEqual(self.client.post('/api/detail',json={'task_id':'../','kind':'log'}).status_code,400)

    def test_stop(self):
        self.assertEqual(self.call('stop'),'stopping')

    def test_restart_needs_the_launcher(self):
        response=self.client.post('/api/restart',json={})
        self.assertEqual(response.status_code,400)
        self.assertIn('lai.cmd dashboard',response.json()['error'])
        self.assertFalse(self.server.restart)
        with patch.object(dashboard,'RESTARTABLE',True):
            self.assertEqual(self.call('restart'),'restarting')
        self.assertTrue(self.server.restart)

    def test_bulk_chats(self):
        def finish(uid):
            task=lai.read(lai.folder(uid)/'task.json')
            task.update(status='passed')
            lai.write(lai.folder(uid)/'answer.json','test')
            lai.save(task)
            return uid
        root=finish(lai.prompt('first'))
        child=finish(lai.prompt('second',parent_id=root))
        other=finish(lai.prompt('another chat'))
        args=dict(scope='chats',ids=[child,other])
        self.assertEqual(len(self.call('bulk',operation='archive',**args)['affected']),3)
        self.assertEqual(self.call('chats'),[])
        self.call('bulk',operation='restore',**args)
        self.assertEqual(len(self.call('chats')),2)
        args['operation']='delete'
        preview=self.call('bulk',**args)
        self.assertEqual(preview['count'],3)
        self.assertEqual(len(lai.tasks()),3)
        branch=finish(lai.prompt('branch',parent_id=root))
        args['confirmation']=preview['confirmation']
        self.assertEqual(self.client.post('/api/bulk',json=args).status_code,400)
        self.assertEqual(len(lai.tasks()),4)
        args.pop('confirmation')
        self.call('bulk',operation='archive',scope='chats',ids=[child,other])
        self.assertEqual(self.call('chats'),[])
        result=self.call('bulk',confirmation=self.call('bulk',**args)['confirmation'],**args)
        self.assertEqual(set(result['affected']),{root,child,other,branch})
        self.assertEqual(lai.tasks(),[])
        self.assertFalse(lai.folder(child).exists())

    def test_bulk_task_boundaries(self):
        one,two=[lai.submit('demo',name) for name in ('one','two')]
        args=dict(ids=[one,two],scope='tasks')
        self.assertEqual(self.client.post('/api/bulk',json=dict(operation='delete',**args)).status_code,400)
        self.assertEqual(len(self.call('bulk',operation='stop',**args)['affected']),2)
        for task in lai.tasks():
            self.assertTrue((lai.folder(task['id'])/'cancel').exists())
            task.update(status='cancelled')
            lai.save(task)
        for ids in ([one,'../bad'],[],['x'*32]):
            self.assertEqual(self.client.post('/api/bulk',json=dict(operation='delete',scope='tasks',ids=ids)).status_code,400)
        self.assertEqual(len(lai.tasks()),2)
        patchfile=lai.folder(one)/'change.patch'
        patchfile.write_bytes(b'preserve')
        args['operation']='delete'
        self.call('bulk',confirmation=self.call('bulk',**args)['confirmation'],**args)
        self.assertEqual(patchfile.read_bytes(),b'preserve')
        self.assertEqual(lai.tasks(),[])

    def test_chat_archive_and_parallel_isolation(self):
        lai.write(self.state/'engine.json',dict(direct=True))
        one,two=[self.call('prompt',goal=goal) for goal in ['First','Second']]
        self.assertEqual(len(self.call('chats')),2)
        task=lai.read(lai.folder(one)/'task.json')
        task.update(status='running',start=lai.time.time())
        lai.save(task)
        lai.write(lai.folder(one)/'partial.json','Hello')
        self.assertEqual(self.call('task',task_id=one)['partial'],'Hello')
        self.assertNotIn('partial',self.call('task',task_id=two))
        self.call('cancel',task_id=two)
        self.assertFalse((lai.folder(one)/'cancel').exists())
        task.update(status='passed')
        lai.save(task)
        lai.write(lai.folder(one)/'answer.json','Hello there')
        child=self.call('prompt',goal='Follow up',parent_id=one)
        self.assertEqual(self.client.post('/api/archive',json=dict(task_id=one,archived=True)).status_code,400)
        task=lai.read(lai.folder(child)/'task.json')
        task.update(status='cancelled')
        lai.save(task)
        self.assertEqual(self.call('archive',task_id=child,archived=True),one)
        self.assertEqual([c['id'] for c in self.call('chats')],[two])
        self.assertEqual(self.client.post('/api/prompt',json=dict(goal='hidden',parent_id=one)).status_code,400)
        self.call('archive',task_id=one,archived=False)
        self.assertEqual(self.call('chats')[0]['title'],'First')
        self.assertEqual(self.call('task',task_id=child)['history'][1]['content'],'Hello there')
        self.assertEqual(self.call('chat_titles')[child],'Follow up')

    def test_queue_and_load_timing(self):
        uid=self.call('submit',project='demo',goal='test timing',model='small')
        task=lai.tasks()[0]
        queued=self.call('task',task_id=uid)
        self.assertIsNone(queued['start'])
        self.assertLessEqual(queued['created'],queued['now'])
        with patch.object(scheduler,'Engine') as engine:
            engine.key=None
            def loading(*args):
                detail=self.call('task',task_id=uid)
                self.assertEqual(detail['status'],'queued')
                self.assertEqual(detail['queue_reason'],'Loading model on CPU')
                self.assertGreaterEqual(detail['loading_at'],detail['created'])
            engine.load.side_effect=loading
            lai.load_for_task(engine,task,('small','cpu'),'test')
        running=self.call('task',task_id=uid)
        self.assertLessEqual(running['loading_at'],running['start'])
        self.assertLessEqual(running['start'],running['now'])
        self.assertGreaterEqual(running['load_seconds'],0)
        self.assertNotIn('queue_reason',running)
        self.assertNotIn('created',lai.result(uid))

    def test_warm_dispatch_and_cancel_during_load(self):
        uid=self.call('submit',project='demo',goal='test timing',model='small')
        task=lai.tasks()[0]
        with patch.object(scheduler,'Engine') as engine:
            engine.key=('small','cpu')
            engine.proc.poll.return_value=None
            lai.load_for_task(engine,task,engine.key,'test')
            engine.load.assert_not_called()
            self.assertNotIn('loading_at',task)
            uid=self.call('submit',project='demo',goal='cancel loading',model='qwen4')
            task=lai.read(lai.folder(uid)/'task.json')
            engine.load.side_effect=lambda *args: lai.cancel(uid)
            with self.assertRaises(InterruptedError):
                lai.load_for_task(engine,task,('qwen4','cpu'),'test')
            self.assertNotIn('start',task)

    def test_chat_tool_payloads(self):
        lai.write(self.state/'engine.json',dict(direct=True))
        for extra in ({},{'tools':[]},{'tools':['python']}):
            uid=self.call('prompt',goal='Test',model='small',context=None,parent_id=None,
                          reasoning_effort='off',**extra)
            self.assertEqual(self.call('task',task_id=uid)['tools'],extra.get('tools',[]))

    def test_direct_prompt(self):
        lai.write(self.state/'engine.json',dict(direct=True))
        with patch.dict(CFG,projects={}):
            uid=self.call('prompt',goal='Say hello',model='small',context=2048)
            task=lai.tasks()[0]
            task.update(status='running',start=lai.time.time())
            reply='Hello\n'+'world '*200
            with patch.object(runner,'infer',return_value=(reply,dict(total_tokens=250,completion_tokens=208),
                    dict(finish_reason='length'))) as infer,patch.object(runner,'execute') as agent:
                lai.run(task)
                self.assertTrue(infer.call_args.kwargs['plain'])
                agent.assert_not_called()
            detail=self.call('task',task_id=uid)
            self.assertEqual(detail['answer'],reply)
            self.assertTrue(detail['truncated'])
            self.assertNotIn('answer',lai.result(uid))
            self.assertFalse((lai.folder(uid)/'tree').exists())

    def test_prompt_validation_cancel_retry(self):
        url='/api/prompt'
        self.assertEqual(self.client.post(url,json=dict(goal='test')).status_code,400)
        lai.write(self.state/'engine.json',dict(direct=True))
        for goal in [' ','password=example','x'*32001]:
            self.assertEqual(self.client.post(url,json=dict(goal=goal)).status_code,400)
        uid=self.call('prompt',goal='hello')
        self.call('cancel',task_id=uid)
        task=lai.tasks()[0]
        task.update(start=lai.time.time())
        with patch.object(runner,'infer') as infer:
            lai.run(task)
            infer.assert_not_called()
        self.assertEqual(lai.result(uid)['status'],'cancelled')
        retry=self.call('retry',task_id=uid,model='small')
        self.assertTrue(lai.result(retry)['direct'])
        self.assertEqual(lai.result(retry)['model'],'small')

    def test_follow_up_isolation_and_context(self):
        lai.write(self.state/'engine.json',dict(direct=True))
        def finish(uid,text):
            task=lai.read(lai.folder(uid)/'task.json')
            task.update(start=lai.time.time())
            with patch.object(runner,'infer',return_value=(text,dict(total_tokens=80,completion_tokens=10),{})) as infer:
                lai.run(task)
            return infer.call_args.args
        first=self.call('prompt',goal='Remember blue',model='qwen4',reasoning_effort='low')
        self.assertEqual(finish(first,'OK')[3],'low')
        second=self.call('prompt',goal='Which color?',model='qwen4',parent_id=first,reasoning_effort='high')
        args=finish(second,'blue')
        self.assertEqual([m['content'] for m in args[0]],['Remember blue','OK','Which color?'])
        self.assertEqual(args[3],'high')
        self.assertEqual(self.call('task',task_id=second)['history'],args[0][:-1])
        branch=self.call('prompt',goal='Branch',parent_id=first)
        self.assertEqual(len(finish(branch,'x'*1200)[0]),3)
        fresh=self.call('prompt',goal='New')
        self.assertEqual(len(finish(fresh,'Hello')[0]),1)
        for parent in (branch,'../bad',self.call('submit',project='demo',goal='task')):
            response=self.client.post('/api/prompt',json=dict(goal='continue',context=1024,parent_id=parent))
            self.assertEqual(response.status_code,400)

    def test_effort_per_model(self):
        self.assertEqual(lai.options()['reasoning_effort']['qwen4'],['off','low','high','xhigh'])
        with self.assertRaises(ValueError):
            lai.submit('demo','test',model='qwen4',reasoning_effort='medium')
        with self.assertRaises(ValueError):
            lai.submit('demo','test',role='creative',workflow='diagnostic',reasoning_effort='low')
        ids=lai.parallel([dict(project='demo',goal='first',model='qwen4'),
                          dict(project='demo',goal='second',model='small',reasoning_effort='on')],
                         reasoning_effort='low')
        self.assertEqual([lai.result(uid)['reasoning_effort'] for uid in ids],['low','on'])
        task=lai.read(lai.folder(ids[0])/'task.json')
        task.update(status='cancelled')
        lai.save(task)
        self.assertEqual(lai.result(lai.retry(ids[0]))['reasoning_effort'],'low')
        self.assertEqual(lai.result(lai.retry(ids[0],reasoning_effort='high'))['reasoning_effort'],'high')

    def test_preview(self):
        from PIL import Image
        from io import BytesIO
        uid=self.call('submit',project='demo',goal='preview')
        path=lai.folder(uid)/'output-0.png'
        Image.new('RGB',(480,480)).save(path)
        task=lai.read(lai.folder(uid)/'task.json')
        task['artifacts']=[str(path),str(Path.cwd()/'config.json')]
        lai.save(task)
        response=self.client.get(f'/preview/{uid}/0').raise_for_status()
        self.assertEqual(response.headers['Content-Type'],'image/png')
        with Image.open(BytesIO(response.content)) as preview:
            self.assertEqual(preview.size,(140,140))
        self.assertEqual(self.client.get(f'/preview/{uid}/1').status_code,404)
