import tempfile
import threading
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import lai
import scheduler
import store
import version


class WorkerVersionTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))
        self.enterContext(patch.object(lai,'start_worker'))

    def test_status_flags(self):
        now=dict(commit='abc',fingerprint=version.fingerprint())
        self.assertFalse(version.status(None)['worker_running'])
        old=version.status(dict(loaded=None,heartbeat=time.time()))
        self.assertTrue(old['restart_needed']['worker'])
        self.assertFalse(version.status(dict(loaded=None,code=now))['restart_needed']['worker'])
        self.assertTrue(version.status(dict(loaded=None,code=dict(now,fingerprint='0'*12)))['restart_needed']['worker'])
        self.assertFalse(version.status(dict(loaded=None,stopped=True,code=now))['worker_running'])
        self.assertIn('restart_needed',lai.options()['code'])
        with patch.object(version,'RUNNING',dict(now,fingerprint='0'*12)),patch.object(version,'MODULES',None):
            self.assertTrue(version.status(None)['restart_needed']['mcp_server'])

    def test_result_warns_about_stale_code(self):
        uid=lai.submit('demo','x')
        self.assertNotIn('code_warning',lai.result(uid))
        lai.write(self.state/'engine.json',dict(loaded=None,heartbeat=time.time()))
        self.assertIn('restart_worker',lai.result(uid)['code_warning'])
        with patch.object(version,'RUNNING',dict(version.RUNNING,fingerprint='0'*12)),patch.object(version,'MODULES',None):
            self.assertIn('Reconnect',lai.result(uid)['code_warning'])

    def test_restart_tool(self):
        self.assertEqual(lai.restart_worker()['status'],'started')
        lai.write(self.state/'engine.json',dict(loaded=None,heartbeat=time.time()))
        self.assertEqual(lai.restart_worker()['status'],'unsupported')
        lai.write(self.state/'engine.json',dict(loaded=None,heartbeat=time.time(),code=version.RUNNING,pid=7))
        result=lai.restart_worker()
        self.assertEqual((result['status'],result['draining_pid']),('requested',7))
        self.assertTrue((self.state/scheduler.RESTART).exists())
        lai.start_worker.assert_called_with(wait=3600)

    def test_drain_finishes_running_jobs_and_starts_none(self):
        first=lai.submit('demo','one',priority=5)
        second=lai.submit('demo','two')
        started=threading.Event()
        release=threading.Event()
        def run(task):
            started.set()
            release.wait(5)
            task['status']='passed'
            lai.save(task)
        def load(engine,t,key,reason):
            engine.key=key
            t.update(status='running',start=time.time(),device=key[1])
            lai.save(t)
        with patch.dict(lai.CFG,slots=1),patch.object(scheduler,'run',run),patch.object(scheduler,'load_for_task',load), \
                patch.object(scheduler,'device_choice',return_value=('cpu','test')):
            thread=threading.Thread(target=lai.worker)
            thread.start()
            self.assertTrue(started.wait(5))
            scheduler.request_restart()
            time.sleep(.5)
            release.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(lai.result(first)['status'],'passed')
        self.assertEqual(lai.result(second)['status'],'queued')
        record=lai.read(self.state/'engine.json')
        self.assertTrue(record['stopped'])
        self.assertFalse((self.state/scheduler.RESTART).exists())


class VisionFallbackTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))
        self.enterContext(patch.dict(lai.CFG['projects']['demo'],vision_fallback='vision'))
        self.task=dict(project='demo',model='qwen4-vision',reasoning_effort='off')

    def choice(self,fits):
        return lambda name,mode,current:('gpu','fits') if name in fits else ('cpu','14000 MiB VRAM free, need 15300')

    def test_fallback_only_in_mixed_when_needed(self):
        with patch.object(scheduler,'device_choice',self.choice({'vision'})):
            self.assertEqual(scheduler.vision_fallback(self.task,'mixed',None),'fits')
            self.assertIsNone(scheduler.vision_fallback(self.task,'auto',None))
            self.assertIsNone(scheduler.vision_fallback(dict(self.task,reasoning_effort='high'),'mixed',None))
            self.assertIsNone(scheduler.vision_fallback(dict(self.task,model='small'),'mixed',None))
        with patch.object(scheduler,'device_choice',self.choice({'vision','qwen4-vision'})):
            self.assertIsNone(scheduler.vision_fallback(self.task,'mixed',None))
        with patch.object(scheduler,'device_choice',self.choice(set())):
            self.assertIsNone(scheduler.vision_fallback(self.task,'mixed',None))

    def test_retry_uses_requested_model(self):
        uid=lai.submit('demo','review',role='reviewer',model='qwen4-vision')
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='escalated',model='vision',model_fallback=dict(requested='qwen4-vision',model='vision',reason='x'))
        lai.save(task)
        self.assertEqual(lai.result(lai.retry(uid))['model'],'qwen4-vision')

    def test_worker_swaps_model_and_records_it(self):
        lai.profile('mixed')
        uid=lai.submit('demo','review',role='reviewer',model='qwen4-vision')
        loaded=[]
        def load(engine,t,key,reason):
            loaded.append(key)
            engine.key=key
            t.update(status='running',start=time.time(),device=key[1])
            lai.save(t)
        def run(task):
            task['status']='passed'
            lai.save(task)
        with patch.object(scheduler,'device_choice',self.choice({'vision'})),patch.object(scheduler,'load_for_task',load), \
                patch.object(scheduler,'run',run):
            lai.worker(exit_when_idle=True)
        result=lai.result(uid)
        self.assertEqual(loaded,[('vision','gpu')])
        self.assertEqual((result['model'],result['model_fallback']['requested']),('vision','qwen4-vision'))


class AgentFallbackTests(VisionFallbackTests):
    def test_text_task_swaps_to_the_small_model_with_a_warning(self):
        lai.profile('mixed')
        with patch.dict(lai.CFG['projects']['demo'],agent_fallback='small'):
            uid=lai.submit('demo','fix',model='qwen4')
            self.assertIsNone(scheduler.vision_fallback(dict(self.task,model='qwen4'),'mixed',None))  # vision key unset here
            def load(engine,t,key,reason):
                engine.key=key
                t.update(status='running',start=time.time(),device=key[1])
                lai.save(t)
            def run(task):
                task['status']='passed'
                lai.save(task)
            with patch.object(scheduler,'device_choice',self.choice({'small'})),patch.object(scheduler,'load_for_task',load), \
                    patch.object(scheduler,'run',run):
                lai.worker(exit_when_idle=True)
            result=lai.result(uid)
            self.assertEqual((result['model'],result['model_fallback']['requested']),('small','qwen4'))
            self.assertIn('LOW QUALITY',result['quality_warning'])
            self.assertIn('far weaker',result['quality_warning'])
            self.assertTrue(lai.project_events('demo',0)['headlines'][0].startswith('[LOW QUALITY: small fallback model small]'))
            self.assertEqual(lai.options()['agent_fallback']['demo']['model'],'small')
            task=lai.read(lai.folder(uid)/'task.json')
            task['status']='escalated'
            lai.save(task)
            again=lai.result(lai.retry(uid))
            self.assertEqual((again['model'],again.get('no_fallback')),('qwen4',True))  # the retry insists on qwen4
            insist=lai.submit('demo','fix',model='qwen4',fallback=False)
            self.assertIsNone(scheduler.vision_fallback(lai.read(lai.folder(insist)/'task.json'),'mixed',None))
            # A vision model is never an agent fallback, and a text model never a vision one.
            with patch.dict(lai.CFG['projects']['demo'],agent_fallback='vision'), \
                    patch.object(scheduler,'device_choice',self.choice({'vision'})):
                self.assertIsNone(scheduler.vision_fallback(dict(self.task,model='qwen4'),'mixed',None))


class ScriptLaneTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))
        self.enterContext(patch.dict(lai.CFG['projects']['demo'],image='img',commands={'filler':['python','loop.py']}))

    def test_scripts_take_no_agent_slot_and_load_no_model(self):
        with patch.dict(lai.CFG,slots=1):
            script=lai.run_script('demo','filler')
            agent_job=lai.submit('demo','fix')
        loaded,started=[],{}
        release=threading.Event()
        def load(engine,t,key,reason):
            loaded.append(t['id'])
            t.update(status='running',start=time.time())
            lai.save(t)
        def run(task):
            started[task['id']]=time.time()
            if task.get('script'):
                release.wait(5)  # Still running while the agent job is dispatched
            task['status']='passed'
            lai.save(task)
            if not task.get('script'):
                release.set()
        with patch.dict(lai.CFG,slots=1),patch.object(scheduler,'load_for_task',load),patch.object(scheduler,'run',run):
            lai.worker(exit_when_idle=True)
        self.assertEqual(loaded,[agent_job])  # only the agent job loaded a model
        self.assertEqual({lai.result(i)['status'] for i in (script,agent_job)},{'passed'})
        self.assertTrue(release.is_set())  # the agent job ran while the script held its own lane


    def test_comfyui_script_waits_for_the_training_lock(self):
        script=lai.run_script('demo','filler')
        lock=[True]
        reasons=[]
        def busy():
            reasons.append(lai.read(lai.folder(script)/'task.json').get('queue_reason'))
            if len(reasons)>=3:
                lock[0]=False  # training ends
            return lock[0]
        def run(task):
            self.assertFalse(lock[0])  # never started while the lock was present
            task['status']='passed'
            lai.save(task)
        with patch.dict(lai.CFG['projects']['demo'],network={'comfyui':True}),patch.object(scheduler,'training_busy',busy), \
                patch.object(scheduler,'run',run):
            lai.worker(exit_when_idle=True)
        self.assertEqual(lai.result(script)['status'],'passed')
        self.assertIn('Waiting for GPU training to finish: this job uses ComfyUI',reasons)


class ReplacementWorkerTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))

    def test_stale_replacement_starts_fresh_code(self):
        with patch.object(lai,'worker') as run,patch.object(lai.sp,'Popen') as spawn, \
                patch.object(version,'fingerprint',return_value='changed'):
            lai.main(['lai.py','worker','--exit-when-idle','--wait','5'])
        run.assert_not_called()
        self.assertEqual(spawn.call_args[0][0][2:],['worker','--exit-when-idle'])

    def test_current_replacement_runs(self):
        with patch.object(lai,'worker') as run,patch.object(lai.sp,'Popen') as spawn, \
                patch.object(version,'fingerprint',return_value=version.RUNNING['fingerprint']):
            lai.main(['lai.py','worker','--exit-when-idle','--wait','5'])
        run.assert_called_once_with(exit_when_idle=True,wait=5.0)
        spawn.assert_not_called()


class HandoverTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))
        self.enterContext(patch.dict(lai.CFG['projects']['demo'],image='img',commands={'filler':['python','loop.py']}))

    def test_draining_worker_hands_over_while_its_script_runs(self):
        from filelock import FileLock
        uid=lai.run_script('demo','filler')
        started,release=threading.Event(),threading.Event()
        def run(task):
            started.set()
            release.wait(10)
            task['status']='passed'
            lai.save(task)
        with patch.object(scheduler,'run',run):
            thread=threading.Thread(target=lai.worker)
            thread.start()
            self.assertTrue(started.wait(10))
            self.assertEqual(lai.read(lai.folder(uid)/'task.json')['worker_pid'],__import__('os').getpid())
            scheduler.request_restart()
            for _ in range(100):
                if (lai.read(self.state/'engine.json') or {}).get('handed_off_scripts'):
                    break
                time.sleep(.1)
            # The lock is free while the script still runs, so a successor can take the queue.
            with FileLock(self.state/'worker.lock',timeout=2):
                self.assertEqual(lai.result(uid)['status'],'running')
            release.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(lai.result(uid)['status'],'passed')


class DrainScriptTests(HandoverTests):
    def test_scripts_still_start_while_draining_for_agents(self):
        agent_job=lai.submit('demo','long agent job')
        agent_running,release=threading.Event(),threading.Event()
        script_started=threading.Event()
        def load(engine,t,key,reason):
            t.update(status='running',start=time.time(),worker_pid=__import__('os').getpid())
            lai.save(t)
        def run(task):
            if task.get('script'):
                script_started.set()
            else:
                agent_running.set()
                release.wait(10)
            task['status']='passed'
            lai.save(task)
        with patch.object(scheduler,'load_for_task',load),patch.object(scheduler,'run',run):
            thread=threading.Thread(target=lai.worker)
            thread.start()
            self.assertTrue(agent_running.wait(10))
            scheduler.request_restart()
            time.sleep(.5)
            other=lai.submit('demo','another agent job')
            script=lai.run_script('demo','filler')
            self.assertTrue(script_started.wait(10))  # the script started although the worker drains
            self.assertIn('Worker restarting',lai.read(lai.folder(other)/'task.json').get('queue_reason',''))
            release.set()
            thread.join(10)
        self.assertEqual(lai.result(script)['status'],'passed')
        self.assertEqual(lai.result(agent_job)['status'],'passed')


class ClientVersionTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))

    def test_markers_report_versions_and_dead_ones_are_removed(self):
        import json
        import os
        version.stamp(self.state/f'{os.getpid()}.client','mcp')
        (self.state/'999999.client').write_text('')  # a process that is gone
        old=self.state/f'{os.getppid()}.client'
        old.write_text(json.dumps(dict(pid=os.getppid(),kind='mcp',started=time.time(),commit='abc1234',fingerprint='0'*12)))
        rows={c['pid']:c for c in version.clients(self.state)}
        self.assertTrue(rows[os.getpid()]['current'])
        self.assertEqual(rows[os.getpid()]['kind'],'mcp')
        self.assertFalse(rows[os.getppid()]['current'])
        self.assertNotIn(999999,rows)
        self.assertFalse((self.state/'999999.client').exists())
        self.assertIn('clients',lai.metrics())

    def test_only_loaded_files_count(self):
        code=dict(version.running(),fingerprint='0'*12)
        self.assertFalse(version.behind(code))  # an unrelated change elsewhere in the checkout does not matter
        self.assertTrue(version.behind(dict(code,modules={'lai.py':'0'*12})))
        self.assertEqual(version.changed(dict(code,modules={'lai.py':'0'*12})),['lai.py'])
        self.assertTrue(version.behind(None))


class MemoryWaitTests(TestCase):
    def test_shortage_waits_then_escalates_after_cap(self):
        t={'id':'x','allocation_reason':'2737 MiB VRAM free, need 13848'}
        error=scheduler.Shortage('Free more RAM before loading model: 39177 MiB RAM free, need 39829')
        with patch.object(scheduler,'save'):
            self.assertTrue(scheduler.memory_wait(t,error))
            self.assertIn('Waiting for memory',t['queue_reason'])
            self.assertIn('need 13848',t['queue_reason'])
            t['memory_wait_since']-=scheduler.MEMORY_WAIT+1
            self.assertFalse(scheduler.memory_wait(t,error))
        self.assertIn('waited 2.0 h',str(error))

    def test_interactive_requests_do_not_wait(self):
        with patch.object(scheduler,'save'):
            self.assertFalse(scheduler.memory_wait({'id':'x','provider':'ide'},scheduler.Shortage('short')))


class FreeGpuTests(TestCase):
    def test_refuses_while_comfy_busy_and_frees_when_idle(self):
        import engine
        class Reply:
            def __init__(self,data): self.data=data
            def raise_for_status(self): return self
            def json(self): return self.data
        posts=[]
        with patch.object(engine,'training_busy',return_value=False),\
             patch.object(engine,'hardware',side_effect=[{'gpu_free_mb':2000},{'gpu_free_mb':2000},{'gpu_free_mb':14000}]),\
             patch.object(engine.HTTP,'get',side_effect=[Reply({'queue_running':[1],'queue_pending':[]}),
                                                         Reply({'queue_running':[],'queue_pending':[]})]),\
             patch.object(engine.HTTP,'post',side_effect=lambda *a,**k:posts.append(k) or Reply({})),\
             patch.object(engine.time,'sleep'):
            self.assertFalse(engine.free_gpu()['freed'])
            self.assertEqual(posts,[])
            result=engine.free_gpu()
        self.assertTrue(result['freed'])
        self.assertEqual(result['gpu_free_mb'],14000)
        self.assertEqual(posts[0]['json'],{'unload_models':True,'free_memory':True})
