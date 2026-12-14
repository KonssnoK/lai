"""Script jobs: an approved command with no model, its outputs collected, cancellable while it runs."""
import io
import tempfile
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import lai
import runner
import sandbox
import script_job
import store


class ScriptJobTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),image='img',permissions=dict(docker='allow'),
                             commands={'filler':['python','loop.py']},script_timeout=7200)):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()

    def test_runs_without_a_model_and_collects_outputs(self):
        uid=lai.run_script('demo','filler',note='backlog',priority=-1)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual((task['script'],task['context'],task['priority']),('filler',0,-1))
        seen={}
        def fake_check(folder,root,files,spec,remaining,cancel=None):
            seen.update(checks=spec['checks'],timeout=spec['command_timeout'],limit=remaining(),cancel=cancel is not None)
            png=folder/'render-x'/'a.png'
            png.parent.mkdir()
            png.write_bytes(b'png')
            return [dict(command=spec['checks'][0],exit=0,output='did 3 items',images=['render-x/a.png'])]
        task.update(status='running',start=time.time())
        with patch.object(script_job,'check',fake_check),patch.object(runner,'infer',side_effect=AssertionError('no model')), \
                patch.object(runner.assets,'publish'):
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'passed')
        self.assertEqual(seen,dict(checks=[['python','loop.py']],timeout=7200,limit=7200,cancel=True))
        self.assertEqual(task['summary'],'did 3 items')
        self.assertEqual(task['image_names'],{'output-0.png':'a.png'})

    def test_unknown_command_is_refused(self):
        with self.assertRaises(ValueError):
            lai.run_script('demo','rm_everything')

    def test_cancel_stops_a_running_command(self):
        class Proc:
            killed=False
            def __init__(self,*a,**k):
                self.stdout=io.BytesIO(b'')
                self.stderr=io.BytesIO(b'')
            def __enter__(self):
                return self
            def __exit__(self,*a):
                pass
            def poll(self):
                return None
            def kill(self):
                Proc.killed=True
        calls=[]
        def cancel():
            calls.append(1)
            if len(calls)>=2:
                raise InterruptedError()
        folder=self.d/'job'
        folder.mkdir()
        project={'checks':[['python','x.py']],'image':'img','command_timeout':7200}
        with patch.object(sandbox.sp,'Popen',Proc),patch.object(sandbox.sp,'run'),patch.object(sandbox.time,'sleep'):
            with self.assertRaises(InterruptedError):
                sandbox.check(folder,self.d,[],project,lambda:7200,cancel=cancel)
        self.assertTrue(Proc.killed)


class ResultFileTests(TestCase):
    def test_result_json_is_exported_beside_pngs(self):
        import tarfile
        import assets
        with tempfile.TemporaryDirectory() as tmp:
            tmp=Path(tmp)
            blob=io.BytesIO()
            with tarfile.open(fileobj=blob,mode='w:') as tar:
                data=b'{"done": ["jas1"]}'
                info=tarfile.TarInfo('./result.json')
                info.size=len(data)
                tar.addfile(info,io.BytesIO(data))
            self.assertEqual(assets.unpack_images(blob.getvalue(),tmp,{}),[])
            self.assertEqual(lai.read(tmp/'result.json'),{'done':['jas1']})
            with self.assertRaises(ValueError):
                assets.unpack_images(blob.getvalue(),tmp/'x')  # no project: only PNGs
