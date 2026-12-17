"""Host LoRA training: config checks, GPU wait and lock, and the result a job returns."""
import json
import sys
import tempfile
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import host_train
import lai
import runner
import store


class HostTrainTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for name in ('ckpt','loras'):
            (self.d/name).mkdir()
        (self.d/'ckpt'/'base.safetensors').write_bytes(b'x')
        # A stand-in trainer: writes the LoRA files sd-scripts would, from its own command line.
        trainer=self.d/'train.py'
        trainer.write_text('import sys,pathlib\na=sys.argv\nout=pathlib.Path(a[a.index("--output_dir")+1])\n'
                           'name=a[a.index("--output_name")+1]\n(out/(name+"-000002.safetensors")).write_bytes(b"e")\n'
                           '(out/(name+".safetensors")).write_bytes(b"f")\nprint("steps: 100% done \u2713\u2588", " ".join(a[1:]))\n',encoding='utf8')
        self.lock=self.d/'gpu.lock'
        self.spec={'kind':'sdxl_lora','python':sys.executable,'script':str(trainer),'data_root':'data',
                   'checkpoints':str(self.d/'ckpt'),'output_dir':str(self.d/'loras'),'gpu_lock':str(self.lock),'timeout':60,'launch':False}
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),image='img',permissions=dict(docker='allow'),
                             commands={},host_commands={'train_lora':self.spec})):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()
        (self.d/'demo'/'data'/'hero'/'train').mkdir(parents=True)
        self.config={'output_name':'hero_v1','train_data_dir':'data/hero/train','pretrained_model':'base.safetensors',
                     'args':{'network_dim':16,'cache_latents':True,'learning_rate':'0.0001'}}

    def test_config_is_checked(self):
        project=lai.CFG['projects']['demo']
        for bad,why in ((dict(self.config,output_name='../x'),'output_name'),
                        (dict(self.config,train_data_dir='../../etc'),'relative path'),
                        (dict(self.config,train_data_dir='calc.py'),'existing folder'),
                        (dict(self.config,pretrained_model='C:/x.safetensors'),'pretrained_model'),
                        (dict(self.config,args={'output_dir':'C:/'}),'not allowed'),
                        (dict(self.config,args={'network_dim':'16; rm'}),'invalid value'),
                        (dict(self.config,extra=1),'must be')):
            with self.assertRaisesRegex(ValueError,why,msg=why):
                host_train.build(project,self.spec,bad)
        (self.d/'loras'/'hero_v1.safetensors').write_bytes(b'old')
        with self.assertRaisesRegex(ValueError,'already exists'):
            host_train.build(project,self.spec,self.config)

    def test_job_waits_for_the_gpu_trains_and_releases_the_lock(self):
        uid=lai.run_script('demo','train_lora',args=['jobs/hero.json'],files={'jobs/hero.json':json.dumps(self.config)})
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='running',start=time.time())
        busy=iter([3,0])
        seen=[]
        def comfy():
            seen.append(self.lock.exists())
            return next(busy,0)
        with patch.object(host_train,'comfy',comfy),patch.object(host_train,'POLL',.05),patch.object(runner.assets,'publish'):
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'passed',task.get('escalation'))
        self.assertEqual(seen,[False,False])  # waited while ComfyUI had work, lock not yet taken
        self.assertFalse(self.lock.exists())
        result=task['script_result']
        self.assertEqual(result['saved'],['hero_v1-000002.safetensors','hero_v1.safetensors'])
        self.assertIn('--network_dim 16 --cache_latents --learning_rate 0.0001',(lai.folder(uid)/'train.log').read_text())

    def test_progress_comes_from_the_trainer_log(self):
        log=self.d/'train.log'
        log.write_text('loading\r'+''.join(f'steps:  {n*100//1525}%|\u2588\u2588    | {n}/1525 [15:{n%60:02d}<09:53,  1.01it/s, '
                                            f'avr_loss=0.05{n%10}]\r' for n in range(900,928)),encoding='utf8')
        self.assertEqual(host_train.steps_from(log),(927,1525,'step 927/1525, 15:27 elapsed, 09:53 left, loss 0.057'))
        log.write_text('caching latents\n',encoding='utf8')
        self.assertIsNone(host_train.steps_from(log))
        self.assertIsNone(host_train.steps_from(self.d/'missing.log'))

    def test_a_held_lock_is_never_taken_over(self):
        self.lock.write_text('{"owner": "rules"}')
        self.assertFalse(host_train.gpu_free(self.spec))
        uid=lai.run_script('demo','train_lora',args=['jobs/hero.json'],files={'jobs/hero.json':json.dumps(self.config)})
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='running',start=time.time())
        import threading
        threading.Timer(.3,lambda: (lai.folder(uid)/'cancel').write_text('{}')).start()
        with patch.object(host_train,'comfy',return_value=0),patch.object(host_train,'POLL',.05),patch.object(runner.assets,'publish'):
            runner.run(task)
        self.assertEqual(self.lock.read_text(),'{"owner": "rules"}')
        self.assertEqual(lai.read(lai.folder(uid)/'task.json')['status'],'cancelled')
