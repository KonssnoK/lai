"""Script jobs: an approved command with no model, its outputs collected, cancellable while it runs."""
import io
import json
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
        def fake_check(folder,root,files,spec,remaining,cancel=None,live=False,keep_failed=False,step=None,progress=None):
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

    def test_pngs_left_out_of_the_export_escalate(self):
        uid=lai.run_script('demo','filler')
        task=lai.read(lai.folder(uid)/'task.json')
        def fake_check(folder,root,files,spec,remaining,cancel=None,live=False,keep_failed=False,step=None,progress=None):
            return [dict(command=spec['checks'][0],exit=0,output='rendered 150',images=[],lost_png=150,
                         skipped=['a/b/c/d/x.png','log.txt'])]
        task.update(status='running',start=time.time())
        with patch.object(script_job,'check',fake_check),patch.object(runner.assets,'publish'):
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'escalated')
        self.assertIn('Script filler wrote 150 PNGs that were not exported (a/b/c/d/x.png)',task['escalation'])

    def test_a_renderer_that_exports_nothing_escalates(self):
        def fake_check(folder,root,files,spec,remaining,cancel=None,live=False,keep_failed=False,step=None,progress=None):
            png=folder/'render-x'/'_prep__mask.png'  # a working file, not a render
            png.parent.mkdir(exist_ok=True)
            png.write_bytes(b'png')
            return [dict(command=spec['checks'][0],exit=0,output='GIVE UP',images=['render-x/_prep__mask.png'])]
        for listed,status in ((['filler'],'escalated'),([],'passed')):
            with patch.dict(lai.CFG['projects']['demo'],image_commands=listed):
                uid=lai.run_script('demo','filler')
                task=lai.read(lai.folder(uid)/'task.json')
                task.update(status='running',start=time.time())
                with patch.object(script_job,'check',fake_check),patch.object(runner.assets,'publish'):
                    runner.run(task)
            task=lai.read(lai.folder(uid)/'task.json')
            self.assertEqual(task['status'],status)

    def test_copies_make_files_from_a_template_with_exact_edits(self):
        template=self.d/'demo'/'runs'/'r1'
        template.mkdir(parents=True)
        (template/'runner.py').write_text('SEEDS = [1, 2]\nWORDS = "smile"\nprint(SEEDS, WORDS)\n',encoding='utf8')
        copies={'runs/r2/runner.py':{'from':'runs/r1/runner.py','edits':[{'old':'SEEDS = [1, 2]','text':'SEEDS = [7]'},
                                                                         {'old':'"smile"','text':'"frown"'}]}}
        uid=lai.run_script('demo','filler',args=['runs/r2/runner.py'],copies=copies)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['files'],{'runs/r2/runner.py':'SEEDS = [7]\nWORDS = "frown"\nprint(SEEDS, WORDS)\n'})
        for edits,why in (([{'old':'SEEDS = [1, 2]','text':'X'},{'old':'SEEDS = [1, 2]','text':'Y'}],'edit 2: "old" occurs 0 times'),
                          ([{'old':'nope','text':'x'}],'edit 1: "old" occurs 0 times'),
                          ([{'old':'S','text':'x'}],'occurs 6 times')):
            with self.assertRaisesRegex(ValueError,why):
                lai.run_script('demo','filler',copies={'runs/r3/runner.py':{'from':'runs/r1/runner.py','edits':edits}})
        for source in ('../outside.py','runs/r1/missing.py','.git/config'):
            with self.assertRaises(ValueError):
                lai.run_script('demo','filler',copies={'x.py':{'from':source,'edits':[]}})
        with self.assertRaisesRegex(ValueError,'both write'):
            lai.run_script('demo','filler',files={'x.py':''},copies={'x.py':{'from':'runs/r1/runner.py'}})

    def test_a_renderer_needs_comfyui_running(self):
        with patch.dict(lai.CFG['projects']['demo'],image_commands=['filler'],network={'comfyui':True}):
            uid=lai.run_script('demo','filler')
            task=lai.read(lai.folder(uid)/'task.json')
            task.update(status='running',start=time.time())
            with (patch.object(script_job,'comfy_up',return_value=False),
                  patch.object(script_job,'check',side_effect=AssertionError('must not run'))):
                runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'escalated')
        self.assertIn('ComfyUI is not running',task['escalation'])

    def test_a_failed_script_job_retries_as_a_script_job(self):
        uid=lai.run_script('demo','filler',note='backlog',args=['a'],files={'x.json':'[]'},priority=2)
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='escalated',escalation='RuntimeError Could not create the sandbox network')
        lai.save(task)
        again=lai.read(lai.folder(lai.retry(uid))/'task.json')
        self.assertEqual((again['script'],again['args'],again['files'],again['priority'],again['context'],again['retry_of']),
                         ('filler',['a'],{'x.json':'[]'},2,0,uid))
        self.assertTrue(again['goal'].endswith(': backlog'))

    def test_unknown_command_is_refused(self):
        with self.assertRaises(ValueError):
            lai.run_script('demo','rm_everything')

    def test_cancel_stops_a_running_command(self):
        class Proc:
            killed=False
            def __init__(self,*a,**k):
                self.stdout=io.BytesIO(b'start: 40 jobs\nwaiting on lock\n')
                self.stderr=io.BytesIO(b'start: 40 jobs\nwaiting on lock\n')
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
        self.assertIn('waiting on lock',(folder/'stopped_output.txt').read_text('utf8'))  # where it was when stopped


class TimeoutExportTests(TestCase):
    def test_a_timed_out_script_step_keeps_its_finished_pngs(self):
        import tarfile
        import sandbox
        from PIL import Image
        png=io.BytesIO()
        Image.new('RGB',(4,4)).save(png,'PNG')
        blob=io.BytesIO()
        with tarfile.open(fileobj=blob,mode='w:') as tar:
            info=tarfile.TarInfo('./a.png')
            info.size=len(png.getvalue())
            tar.addfile(info,io.BytesIO(png.getvalue()))
        class Proc:
            returncode=None
            def __init__(self,*a,**k):
                self.stdout=io.BytesIO(blob.getvalue())
                self.stderr=io.BytesIO(b'saved a.png\n')
            def __enter__(self):
                return self
            def __exit__(self,*a):
                pass
            def poll(self):
                return self.returncode
        def stop(container,proc):
            proc.returncode=124
            return True
        with tempfile.TemporaryDirectory() as tmp, patch.object(sandbox.sp,'Popen',Proc), \
                patch.object(sandbox,'stop_gracefully',stop),patch.object(sandbox.time,'sleep'):
            folder=Path(tmp)/'job'
            folder.mkdir()
            project={'checks':[['python','x.py']],'image':'img','export_png':True,'command_timeout':0}
            out=sandbox.check(folder,Path(tmp),[],project,lambda:0,cancel=lambda:None,keep_failed=True)[0]
        self.assertEqual((out['exit'],out['timed_out']),(124,0))
        self.assertEqual(len(out['images']),1)
        self.assertIn('timed out after 0 s',out['output'])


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


class ChainTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),image='img',permissions=dict(docker='allow'),
                             commands={'render':['python','render.py'],'gate':['python','gate.py']})):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()

    def test_args_files_and_chain(self):
        uid=lai.run_script('demo','render',args=['--job','jobs/r1.json'],files={'jobs/r1.json':'{"seeds": 8}'},then=['gate'])
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(lai.result(uid)['file_names'],['jobs/r1.json'])
        self.assertNotIn('files',lai.result(uid))
        calls=[]
        def fake_check(folder,root,files,spec,remaining,cancel=None,live=False,keep_failed=False,step=None,progress=None):
            command=spec['checks'][0]
            calls.append(dict(command=command,job=(root/'jobs/r1.json').read_text(),staged='jobs/r1.json' in files,
                              shelf=sorted(p.name for p in (folder/'inputs'/'steps'/'0').glob('*')) if (folder/'inputs').exists() else []))
            out=folder/f'render-{len(calls)}'
            out.mkdir()
            (out/f'step{len(calls)}.png').write_bytes(b'png')
            (out/'result.json').write_text(json.dumps({'step':len(calls)}))
            return [dict(command=command,exit=0,output='ok',images=[f'render-{len(calls)}/step{len(calls)}.png'],
                         result=f'render-{len(calls)}/result.json',prompts=[('p1',100.0)] if len(calls)==1 else [])]
        task.update(status='running',start=time.time())
        with patch.object(script_job,'check',fake_check),patch.object(script_job,'comfy_timing',return_value={'gpu_seconds':12.5}), \
                patch.object(runner.assets,'publish'):
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'passed')
        self.assertEqual(calls[0]['command'],['python','render.py','--job','jobs/r1.json'])
        self.assertEqual(calls[1]['command'],['python','gate.py'])
        self.assertTrue(calls[0]['staged'] and calls[0]['job']=='{"seeds": 8}')
        self.assertEqual(calls[1]['shelf'],['result.json','step1.png'])
        self.assertEqual(task['script_result'],{'render':{'step':1},'gate':{'step':2}})
        self.assertEqual(task['comfy'],{'gpu_seconds':12.5})
        self.assertEqual([v['step'] for v in task['validation']],['render','gate'])

    def test_validation(self):
        for bad in (dict(then=['nope']),dict(args=['x']*33),dict(files={'../x':'a'}),dict(files={'.git/config':'a'}),
                    dict(files={'a.txt':'x'*70000}),dict(args=['password=hunter2'])):
            with self.assertRaises(ValueError,msg=str(bad)[:40]):
                lai.run_script('demo','render',**bad)

    def test_comfy_timing_from_history(self):
        history={'p1':{'status':{'messages':[['execution_start',{'timestamp':105000}],['execution_success',{'timestamp':125000}]]}}}
        class R:
            def json(self):
                return history
        with patch.object(script_job.HTTP,'get',return_value=R()):
            self.assertEqual(script_job.comfy_timing([('p1',100.0)]),
                             dict(prompts=1,finished=1,unfinished=0,gpu_seconds=20.0,queue_seconds=5.0))


class WaitProjectTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p=patch.object(store,'S',Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_catches_tasks_submitted_later(self):
        import threading
        old=lai.submit('demo','old')
        t=lai.read(lai.folder(old)/'task.json')
        t['status']='passed'
        lai.save(t)  # finished before waiting: ignored
        def later():
            time.sleep(.3)
            uid=lai.submit('demo','new')
            t=lai.read(lai.folder(uid)/'task.json')
            t['status']='escalated'
            lai.save(t)
        threading.Thread(target=later).start()
        code,out=lai.wait_project('demo',timeout=5,poll=.05)
        self.assertEqual((code,out[0]['goal'] if 'goal' in out[0] else out[0]['status']),(1,'escalated'))


class VerdictNotesTests(TestCase):
    def test_notes_are_kept(self):
        import assets
        v=assets.verdict({'pass':False,'defects':['outline gap'],'confidence':.7,'notes':' Checked the sleeve edge. '})
        self.assertEqual(v['notes'],'Checked the sleeve edge.')
        self.assertNotIn('notes',assets.verdict({'pass':True,'defects':[],'confidence':.9}))


class StepTimeoutTests(ChainTests):
    def test_per_command_timeout(self):
        seen=[]
        def fake_check(folder,root,files,spec,remaining,cancel=None,live=False,keep_failed=False,step=None,progress=None):
            seen.append((spec['checks'][0][1],spec['command_timeout'],remaining()))
            return [dict(command=spec['checks'][0],exit=0,output='ok',images=[])]
        with patch.dict(lai.CFG['projects']['demo'],script_timeout=3600,script_timeouts={'render':14400}):
            uid=lai.run_script('demo','render',then=['gate'])
            task=lai.read(lai.folder(uid)/'task.json')
            task.update(status='running',start=time.time())
            with patch.object(script_job,'check',fake_check),patch.object(runner.assets,'publish'):
                runner.run(task)
        self.assertEqual(seen,[('render.py',14400,14400),('gate.py',3600,3600)])


class LateFailureTests(ChainTests):
    def test_refused_export_keeps_earlier_images(self):
        uid=lai.run_script('demo','render',then=['gate'])
        task=lai.read(lai.folder(uid)/'task.json')
        def fake_check(folder,root,files,spec,remaining,cancel=None,live=False,keep_failed=False,step=None,progress=None):
            if spec['checks'][0][1]=='render.py':
                out=folder/'render-a'
                out.mkdir()
                (out/'a.png').write_bytes(b'png')
                return [dict(command=spec['checks'][0],exit=0,output='ok',images=['render-a/a.png'])]
            raise ValueError('Export refused: sheet.png is 6000x9000 (54 megapixels); the limit is 32 megapixels per image.')
        task.update(status='running',start=time.time())
        with patch.object(script_job,'check',fake_check),patch.object(runner.assets,'publish') as publish:
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'escalated')
        self.assertIn('54 megapixels',task['issues'][0])
        self.assertEqual(task['image_names'],{'output-0.png':'a.png'})
        publish.assert_called_once()


class LargeResultTests(ChainTests):
    def test_large_result_is_a_file_and_failed_step_keeps_it(self):
        import tarfile
        import assets
        big=json.dumps({'rows':['x'*100]*2000}).encode()
        blob=io.BytesIO()
        with tarfile.open(fileobj=blob,mode='w:') as tar:
            info=tarfile.TarInfo('./result.json')
            info.size=len(big)
            tar.addfile(info,io.BytesIO(big))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(assets.unpack_images(blob.getvalue(),Path(tmp),{}),[])  # over 64 KiB is accepted now
        uid=lai.run_script('demo','render')
        task=lai.read(lai.folder(uid)/'task.json')
        def fake_check(folder,root,files,spec,remaining,cancel=None,live=False,keep_failed=False,step=None,progress=None):
            self.assertTrue(keep_failed)
            out=folder/'render-r'
            out.mkdir()
            (out/'result.json').write_bytes(big)
            return [dict(command=spec['checks'][0],exit=1,output='4178 missing',images=[],result='render-r/result.json')]
        task.update(status='running',start=time.time())
        with patch.object(script_job,'check',fake_check),patch.object(runner.assets,'publish'):
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'escalated')
        self.assertEqual(task['script_result']['bytes'],len(big))
        self.assertTrue(Path(task['script_result']['file']).is_file())


class ProgressTests(ChainTests):
    def test_progress_lines_become_chain_percent(self):
        import sandbox
        m=sandbox.PROGRESS.search(b'noise LAI_PROGRESS 12/68 route jas14')
        self.assertEqual((m[1],m[2],m[3].strip()),(b'12',b'68',b'route jas14'))
        task={'id':'x'*32}
        with patch.object(script_job.store,'save'):
            script_job.reporter(task,1,3,'gate')(5,10,'half')
        self.assertEqual((task['progress']['percent'],task['progress']['step'],task['progress']['detail']),(50.0,'gate','half'))

    def test_sandbox_reports_progress_while_running(self):
        import sandbox
        seen=[]
        class Proc:
            def __init__(self,*a,**k):
                self.stdout=io.BytesIO(b'start\nLAI_PROGRESS 1/4 a\nLAI_PROGRESS 4/4 done\nend\n')
                self.stderr=io.BytesIO(b'')
            def __enter__(self):
                return self
            def __exit__(self,*a):
                pass
            def wait(self,timeout=None):
                return 0
        with tempfile.TemporaryDirectory() as tmp, patch.object(sandbox.sp,'Popen',Proc):
            folder=Path(tmp)/'job'
            folder.mkdir()
            out=sandbox.check(folder,Path(tmp),[],{'checks':[['python','x.py']],'image':'img'},lambda:60,
                              progress=lambda d,t,msg:seen.append((d,t,msg)))
        self.assertEqual(seen,[(1,4,'a'),(4,4,'done')])
        self.assertTrue(out[0]['output'].endswith('end'))


class FailedOutputTests(TestCase):
    def test_a_failed_command_keeps_the_end_of_its_output_and_names_the_signal(self):
        import sandbox
        class Proc:
            def __init__(self,*a,**k):
                self.stdout=io.BytesIO(b''.join(b'saved frame_%04d.png\n'%i for i in range(400))+b'Traceback: boom\n')
                self.stderr=io.BytesIO(b'')
            def __enter__(self):
                return self
            def __exit__(self,*a):
                pass
            def wait(self,timeout=None):
                return 137
        with tempfile.TemporaryDirectory() as tmp, patch.object(sandbox.sp,'Popen',Proc):
            folder=Path(tmp)/'job'
            folder.mkdir()
            out=sandbox.check(folder,Path(tmp),[],{'checks':[['python','x.py']],'image':'img'},lambda:60)
        self.assertIn('Traceback: boom',out[0]['output'])
        self.assertIn('signal 9',out[0]['output'])
        self.assertIn('out of memory',out[0]['output'])


class SkippedExportTests(TestCase):
    def test_stray_files_are_left_out_not_fatal(self):
        import tarfile
        from PIL import Image
        import assets
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder=Path(tmp.name)
        blob=io.BytesIO()
        png=io.BytesIO()
        Image.new('RGB',(4,4)).save(png,'PNG')
        with tarfile.open(fileobj=blob,mode='w') as archive:
            for name,data in (('a.png',png.getvalue()),('prompts_r12.json',b'{}'),('sub/b.png',png.getvalue()),
                              ('sub__b.png',png.getvalue()),('a/b/c/d/e.png',png.getvalue()),('sub/bad name.png',png.getvalue())):
                info=tarfile.TarInfo(name)
                info.size=len(data)
                archive.addfile(info,io.BytesIO(data))
        skipped=[]
        out=assets.unpack_images(blob.getvalue(),folder,{'limits':{'outputs':10}},skipped)
        self.assertEqual([p.name for p in out],['a.png','sub__b.png'])
        self.assertEqual(skipped,['prompts_r12.json','sub__b.png (same exported name as another PNG)','a/b/c/d/e.png',
                                  'sub/bad name.png'])
        with self.assertRaisesRegex(ValueError,'not a .png name'):
            assets.unpack_images(blob.getvalue(),Path(tempfile.mkdtemp(dir=folder)),{})  # strict when no list is given


class WithdrawTests(TestCase):
    def test_only_own_pending_prompts_are_deleted(self):
        class R:
            def __init__(self,data=None):
                self.data=data
            def raise_for_status(self):
                return self
            def json(self):
                return self.data
        queue={'queue_running':[[1,'mine-running']],'queue_pending':[[2,'mine-1'],[3,'theirs'],[4,'mine-2']]}
        posted=[]
        with patch.object(script_job.HTTP,'get',return_value=R(queue)), \
                patch.object(script_job.HTTP,'post',side_effect=lambda url,json,timeout: posted.append(json) or R()):
            out=script_job.withdraw([('mine-running',1.0),('mine-1',1.0),('mine-2',1.0),('mine-done',1.0)])
        self.assertEqual(out,['mine-1','mine-2'])
        self.assertEqual(posted,[{'delete':['mine-1','mine-2']}])
        with patch.object(script_job.HTTP,'get',return_value=R({'queue_pending':[[3,'theirs']]})), \
                patch.object(script_job.HTTP,'post') as post:
            self.assertEqual(script_job.withdraw([('mine-1',1.0)]),[])
            post.assert_not_called()


class ScriptSlotTests(TestCase):
    def test_script_slots_come_from_config(self):
        import scheduler
        for value,expected in ((None,2),(4,4),(0,2),(9,2),('4',2)):
            with patch.dict(lai.CFG,{'script_slots':value} if value is not None else {}):
                if value is None:
                    lai.CFG.pop('script_slots',None)
                self.assertEqual(scheduler.script_slots(),expected)


class TrainingRaceTests(TestCase):
    def test_a_released_comfy_job_waits_again_for_a_new_training(self):
        busy=iter([True,True,False])
        saved=[]
        with patch.object(script_job,'training_busy',lambda:next(busy)),patch.object(script_job.time,'sleep'):
            script_job.wait_for_training({},saved.append,lambda:1)
        self.assertEqual(len(saved),1)
        self.assertIn('Waiting for GPU training',saved[0]['progress']['detail'])

    def test_a_cancel_ends_the_wait(self):
        def remaining():
            raise InterruptedError()
        with patch.object(script_job,'training_busy',return_value=True),patch.object(script_job.time,'sleep'):
            with self.assertRaises(InterruptedError):
                script_job.wait_for_training({},lambda t:None,remaining)
