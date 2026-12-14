from io import BytesIO
from pathlib import Path
import sys
import tarfile
import tempfile
import threading
import time
from unittest import TestCase
from unittest.mock import patch,Mock

from PIL import Image
import assets
import creative
import dashboard
import lai
import scheduler
import store
from bench import vision_detail


class PipelineTests(TestCase):
    def setUp(self):
        self.base=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.base))
        self.repo=self.base/'game'
        self.repo.mkdir()
        self.spec=lai.CFG['projects']['demo']
        self.enterContext(patch.dict(self.spec,path=str(self.repo),limits={},install={'paths':{'sheet.png':'images/a.png'}}))
        self.uid=lai.submit('demo','sheet')
        self.folder=lai.folder(self.uid)
        self.image=self.folder/'output-0.png'
        Image.new('RGB',(16,16)).save(self.image)
        self.task=lai.read(self.folder/'task.json')
        self.task.update(status='passed',artifacts=[str(self.image)],image_names={self.image.name:'sheet.png'})
        assets.publish(self.task,self.folder,self.spec)
        lai.save(self.task)

    def test_batch(self):
        out=BytesIO()
        with tarfile.open(fileobj=out,mode='w:') as tar:
            for n in range(74):
                tar.add(self.image,arcname=f'image{n}.png')
        expanded=self.base/'large'
        expanded.mkdir()
        with self.assertRaises(ValueError):
            assets.unpack_images(out.getvalue(),self.folder)
        self.spec['limits']=dict(outputs=640,output_mib=1024,views=40,inputs=128)
        self.assertEqual(len(assets.unpack_images(out.getvalue(),expanded,self.spec)),74)
        dest=self.folder/'output-73.png'
        dest.write_bytes(self.image.read_bytes())
        self.task['artifacts']=[str(self.image)]*73+[str(dest)]
        lai.save(self.task)
        self.assertEqual(dashboard.artifact(self.uid,73),dest)
        with self.assertRaises(ValueError):
            assets.limits(dict(limits={'outputs':0}))

    def test_plan_and_chain(self):
        spec=dict(graph={'1':dict(inputs={'init':'','mask':''})},parameters={
            k:dict(type=k,node='1',input=k,required=True) for k in ('init','mask')})
        self.spec['workflows']={'paint':spec}
        self.task.update(render_plan=True)
        lai.save(self.task)
        values=[dict(init='$plan:sheet.png',mask='$plan:sheet.png'),dict(init='$previous',mask='$plan:sheet.png')]
        lai.write(self.folder/'render.json',values)
        job=lai.submit('demo','test',role='creative',workflow='paint',plan_source=self.uid)
        task=lai.read(lai.folder(job)/'task.json')
        def render(t,folder,save,guard,spec,payload,budget,caps):
            self.assertTrue(payload['1']['inputs']['init'].startswith('lai-'))
            t['artifacts'].append(str(self.image))
            return budget-1
        with patch.object(creative,'render',side_effect=render) as run,patch('permissions.review') as review,\
                patch.object(creative,'HTTP') as http:
            http.post.side_effect=lambda url,files,data:Mock(**{'raise_for_status.return_value.json.return_value':
                dict(name=files['image'][0],type='input',subfolder='')})
            creative.execute(task,lai.folder(job),lai.save)
            review.assert_called_once()
            self.assertEqual(run.call_count,2)
            self.assertEqual(task['pass_number'],2)
        with self.assertRaises(ValueError):
            creative.passes(self.spec,'paint',[dict(init='$previous',mask='$previous')])

    def test_lint_before_any_network(self):
        self.spec.update(commands={'lint':['python','lint.py']},permissions=dict(docker='allow'),
            workflows={'paint':dict(graph={'1':dict(inputs={'prompt':'blue'})},
              parameters={'prompt':dict(type='str',node='1',input='prompt')},
              lint=dict(command='lint',fields=['prompt']))})
        task=dict(project='demo',workflow='paint',parameters=[{},dict(prompt='bad')])
        with patch('sandbox.check',return_value=[dict(exit=1,output='contradiction')]) as run,\
                patch.object(creative,'HTTP') as http,self.assertRaisesRegex(RuntimeError,'contradiction'):
            creative.execute(task,self.folder,lai.save)
        self.assertEqual(run.call_args.args[3]['checks'][-1][-1],'["bad"]')
        http.post.assert_not_called()

    def request(self,kind):
        lai.request_delivery(self.uid,kind)
        item,=dashboard.action('pending',{})
        return dict(task_id=self.uid,request_id=item['id'],allow=True)

    def test_pick(self):
        params=self.request('pick')
        dashboard.action('review',dict(params,choice='B7'))
        self.assertEqual(lai.result(self.uid)['picks'][0]['choice'],'B7')
        self.assertFalse((self.repo/'APPROVED.md').exists())
        with self.assertRaises(ValueError):
            dashboard.action('review',dict(params,choice='again'))

    def test_install_denied_changed_and_allowed(self):
        dest=self.repo/'images/a.png'
        dashboard.action('review',dict(self.request('install'),allow=False))
        self.assertFalse(dest.exists())
        params=self.request('install')
        dest.parent.mkdir()
        dest.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            dashboard.action('review',params)
        self.assertEqual(dest.read_bytes(),b'changed')
        with patch('delivery.subprocess.run',return_value=Mock(returncode=0)) as run:
            self.spec['install']['post_commands']=[[sys.executable,'-I','lint.py']]
            dashboard.action('review',self.request('install'))
            run.assert_called_once()
        self.assertEqual(dest.read_bytes(),self.image.read_bytes())
        self.spec['install']['paths']['sheet.png']='../escape.png'
        with self.assertRaises(ValueError):
            self.request('install')

    def test_concurrent_lanes(self):
        render=lai.submit('demo','paint',role='creative',workflow='diagnostic',priority=5)
        text=lai.submit('demo','inspect',priority=1)
        self.assertEqual(lai.order(lai.tasks())[0]['id'],render)
        ready=threading.Barrier(2,timeout=4)
        def run(task):
            try:
                ready.wait()
                task['status']='passed'
            except threading.BrokenBarrierError:
                task['status']='escalated'
            lai.save(task)
        def load(engine,t,key,reason):
            engine.key=key
            t.update(status='running',start=time.time(),device=key[1])
            lai.save(t)
        with patch.object(scheduler,'run',run),\
                patch.object(scheduler,'training_busy',return_value=False),patch.object(scheduler,'comfy',return_value=0),\
                patch.object(scheduler,'load_for_task',load):
            lai.worker(exit_when_idle=True)
        self.assertEqual(lai.result(text)['device'],'cpu')
        self.assertEqual(lai.result(render)['status'],'passed')
        rows=[dict(status='passed',seconds=42,workflow='paint'),dict(status='queued',workflow='paint')]
        self.assertEqual(lai.lane_estimates(rows,time.time())['render']['eta_seconds'],42)

    def test_calibration(self):
        self.assertEqual(len(list(vision_detail.cases(self.base))),8)
        row=dict(case='fleck',correct=True,confidence=.99)
        self.assertTrue(vision_detail.calibration([row])['fleck']['high']['manual_review'])
        self.assertFalse(vision_detail.calibration([row]*100)['fleck']['high']['manual_review'])

    def test_install_patterns_and_expiry(self):
        self.spec['install']={'patterns':{'sheet*.png':'images/characters/','*.png':'images/other/'},'approval_minutes':60}
        self.request('install')
        task=lai.read(self.folder/'task.json')
        self.assertEqual([f['path'] for f in task['approval']['details']['files']],['images/characters/sheet.png'])
        self.assertGreater(task['approval']['expires']-time.time(),3500)
        task.pop('approval')
        lai.save(task)
        self.spec['install']={'paths':{'sheet.png':'images/exact.png'},'patterns':{'*.png':'images/other/'}}
        self.request('install')
        task=lai.read(self.folder/'task.json')
        self.assertEqual(task['approval']['details']['files'][0]['path'],'images/exact.png')
        task.pop('approval')
        lai.save(task)
        for bad in ({'patterns':{'*.png':'images/no-slash'}},{'patterns':{'*.png':'../up/'}},
                    {'paths':{'sheet.png':'a.png'},'approval_minutes':0}):
            self.spec['install']=bad
            with self.assertRaises(ValueError):
                self.request('install')
