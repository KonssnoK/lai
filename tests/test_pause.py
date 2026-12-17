import tempfile
import threading
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import httpx

import common
import engine
import lai
import pause
import scheduler
import store


class PauseTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))
        self.enterContext(patch.object(lai,'start_worker'))

    def test_modes_and_paused_time(self):
        self.assertEqual(pause.mode(),'normal')
        with patch.object(pause.time,'time',return_value=1000):
            pause.set_mode('pause','gaming')
        with patch.object(pause.time,'time',return_value=1030):
            self.assertEqual(pause.total(),30)
            self.assertEqual(pause.clock(),1000)
            self.assertEqual(lai.metrics()['owner_pause']['paused_for'],30)
            pause.set_mode('background')
        with patch.object(pause.time,'time',return_value=1100):
            self.assertEqual(pause.total(),30)  # background time is not paused time
            self.assertEqual(pause.mode(),'background')
            pause.set_mode('normal')
        self.assertEqual(lai.pause('normal')['mode'],'normal')
        with self.assertRaises(ValueError):
            pause.set_mode('stop')

    def test_task_clock_does_not_count_a_pause(self):
        total=[0]
        with patch.object(pause,'total',lambda: total[0]):
            remaining=common.task_clock({},self.state,10)
            total[0]=1000  # the owner paused for 1000 s
            self.assertGreater(remaining(),9)

    def test_wait_timeout_stands_still_while_paused(self):
        uid=lai.submit('demo','x')
        pause.set_mode('pause')
        start=time.time()
        def resume():
            time.sleep(1.5)
            pause.set_mode('normal')
        threading.Thread(target=resume).start()
        code,_=lai.wait_tasks([uid],timeout=1,poll=.1)
        self.assertEqual(code,2)
        self.assertGreater(time.time()-start,2.3)  # 1.5 s paused plus the 1 s timeout

    def test_infer_waits_and_retries_a_request_cut_by_a_pause(self):
        calls=[]
        def request(*args,**kwargs):
            calls.append(1)
            if len(calls)==1:
                pause.set_mode('pause')
                threading.Timer(.3,pause.set_mode,('normal',)).start()
                raise httpx.ReadTimeout('suspended')
            return 'ok',{},{}
        with patch.object(engine,'request_model',request):
            self.assertEqual(engine.infer([],10,30)[0],'ok')
        self.assertEqual(len(calls),2)
        with patch.object(engine,'request_model',side_effect=httpx.ReadTimeout('down')):
            with self.assertRaises(httpx.ReadTimeout):
                engine.infer([],10,30)  # no pause: the error stands

    def test_gateway_refuses_while_paused(self):
        import gateway
        pause.set_mode('pause')
        handler=gateway.Handler.__new__(gateway.Handler)
        sent=[]
        handler.path='/v1/chat/completions'
        handler.authorized=lambda: True
        handler.error=lambda status,message: sent.append(status)
        handler.do_POST()
        self.assertEqual(sent,[503])

    def test_worker_starts_nothing_while_paused(self):
        uid=lai.submit('demo','one')
        ran=threading.Event()
        def run(task):
            ran.set()
            task['status']='passed'
            lai.save(task)
        def load(engine,t,key,reason):
            engine.key=key
            t.update(status='running',start=time.time(),device=key[1])
            lai.save(t)
        pause.set_mode('pause')
        with patch.dict(lai.CFG,slots=1),patch.object(scheduler,'run',run),patch.object(scheduler,'load_for_task',load), \
                patch.object(scheduler,'device_choice',return_value=('cpu','test')),patch.object(pause,'priority'):
            thread=threading.Thread(target=lai.worker,kwargs=dict(exit_when_idle=True))
            thread.start()
            time.sleep(1)
            self.assertFalse(ran.is_set())
            self.assertIn('Paused by the owner',lai.read(lai.folder(uid)/'task.json')['queue_reason'])
            self.assertEqual(lai.read(self.state/'engine.json')['owner_mode'],'pause')
            pause.set_mode('normal')
            self.assertTrue(ran.wait(5))
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(lai.result(uid)['status'],'passed')


class EngineHoldTests(TestCase):
    def test_suspend_and_resume_the_server(self):
        proc=type('P',(),dict(pid=5,poll=lambda self: None))()
        server=engine.Engine()
        server.proc=proc
        with patch.object(engine.psutil,'Process') as process:
            server.hold(True)
            server.hold(True)
            process.return_value.suspend.assert_called_once()
            server.hold(False)
            process.return_value.resume.assert_called_once()
        self.assertFalse(server.suspended)


class CommandTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))

    def test_pause_resume_and_unknown_commands(self):
        with patch('builtins.print'):
            lai.main(['lai.py','pause','--background','gaming'])
            self.assertEqual(pause.state()['reason'],'gaming')
            self.assertEqual(pause.mode(),'background')
            lai.main(['lai.py','pause'])
            self.assertEqual(pause.mode(),'pause')
            lai.main(['lai.py','resume'])
            self.assertEqual(pause.mode(),'normal')
            lai.main(['lai.py','help'])
            with self.assertRaises(SystemExit) as stop:
                lai.main(['lai.py','bogus'])
        self.assertEqual(stop.exception.code,2)


class SleepTests(TestCase):
    def setUp(self):
        # infer() holds while LAI is paused: use an empty state folder, not the machine's real pause.json.
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        override=patch.object(store,'S',Path(tmp.name))
        override.start()
        self.addCleanup(override.stop)

    def test_a_timeout_after_the_computer_slept_is_retried_once(self):
        calls=[]
        clock=[1000.0]
        def request(*args,**kwargs):
            calls.append(1)
            if len(calls)==1:
                clock[0]+=9*3600  # the machine slept through the request
                raise TimeoutError()
            return 'ok',{},{}
        with patch.object(engine,'request_model',request),patch.object(engine.time,'time',lambda: clock[0]):
            self.assertEqual(engine.infer([],10,3600)[0],'ok')
        self.assertEqual(len(calls),2)
        with patch.object(engine,'request_model',side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                engine.infer([],10,3600)  # an ordinary timeout still fails
