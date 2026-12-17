from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image

import assets
import creative
import dashboard
import engine
import lai
import store
import register


class ArtTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.project={'mounts':{'art':{'path':tmp.name,'files':['*.png','*.md']}}}
        Image.new('RGBA',(120,80),(50,20,20,123)).save(self.root/'sample.png')

    def test_merge_and_lock(self):
        cfg={'projects':{'demo':{'files':['a'],'path':'test'}}}
        merged=engine.merge(cfg,{'projects':{'demo':{'files':['b']},'other':{}}})
        self.assertEqual(merged['projects']['demo'],dict(files=['b'],path='test'))
        self.assertEqual(cfg['projects']['demo']['files'],['a'])
        with patch.dict(engine.CFG,gpu_locks=[str(self.root)]):
            self.assertEqual(engine.device_choice('small','mixed'),('cpu','GPU training lock'))

    def test_comfy_busy(self):
        with patch.dict(engine.CFG,gpu_locks=[]),patch.object(engine,'comfy',return_value=0), \
                patch.object(engine,'hardware',return_value={'gpu_free_mb':30000}),patch.object(engine,'HTTP') as http:
            http.get.return_value.raise_for_status.return_value.json.side_effect=[
                {'queue_running':[],'queue_pending':[1]}, {'devices':[{'vram_free':2**34}]}]
            self.assertEqual(engine.device_choice('small','mixed')[0],'cpu')

    def test_vram_tolerance(self):
        need=engine.CFG['models']['small']['gpu_mb']+engine.CFG['reserve_mb']
        slack=engine.CFG['reserve_mb']//2
        for free,device in ((need-39,'gpu'),(need-slack,'gpu'),(need-slack-1,'cpu')):
            with patch.dict(engine.CFG,gpu_locks=[]),patch.object(engine,'comfy',return_value=None), \
                    patch.object(engine,'hardware',return_value={'gpu_free_mb':free}):
                self.assertEqual(engine.device_choice('small','mixed')[0],device,free)

    def test_mount_and_crop(self):
        (self.root/'bad.md').write_text('password=unsafe')
        for bad in ['@art/bad.md','@art/../sample.png','@art/.hidden.png','@art/C:/sample.png',
                    '@art/sample.png:stream','@art/sub\\sample.png','@unknown/sample.png']:
            with self.assertRaises(ValueError):
                assets.mounted(self.project,bad)
        path=assets.attach(self.project,self.root,'@art/sample.png')
        with Image.open(BytesIO(assets.image_bytes(path,[0,0,20,20],4))) as im:
            self.assertEqual(im.size,(80,80))
        with self.assertRaises(ValueError):
            assets.view(path,[0,0,500,500])
        self.assertTrue(dashboard.thumbnail(path).startswith(b'\x89PNG'))

    def test_graph(self):
        project=engine.CFG['projects']['demo']
        for values in [{'color':True},{'color':-1},{'color':2**24},{'width':1},[]]:
            with self.assertRaises(ValueError):
                creative.graph(project,'diagnostic',values)
        original=creative.graph(project,'diagnostic',None)
        graph=creative.graph(project,'diagnostic',{'color':7})
        self.assertEqual(graph['1']['inputs']['color'],7)
        self.assertEqual(creative.graph(project,'diagnostic',{}),original)

    def test_image_slot(self):
        self.project['workflows']={'test':dict(graph={'1':dict(inputs={'image':'sample.png'})},
            parameters={'source':dict(type='image',node='1',input='image',required=True)})}
        with patch.object(creative,'HTTP') as http,patch.object(creative.uuid,'uuid4') as uid:
            uid.return_value.hex='fixture'
            http.post.return_value.raise_for_status.return_value.json.return_value=dict(
                name='lai-fixture.png',subfolder='',type='input')
            graph=creative.graph(self.project,'test',{'source':'@art/sample.png'},upload=True)
            self.assertEqual(graph['1']['inputs']['image'],'lai-fixture.png')
            with Image.open(BytesIO(http.post.call_args.kwargs['files']['image'][1])) as im:
                self.assertEqual(im.getpixel((0,0))[-1],123)

    def test_verdict_and_export(self):
        with self.assertRaises(ValueError):
            assets.verdict({'pass':'true','defects':[],'confidence':1})
        self.assertFalse(assets.verdict({'pass':False,'defects':['blur'],'confidence':.8})['pass'])
        task=dict(artifacts=[str(self.root/'sample.png')])
        assets.publish(task,self.root,dict(output_dir=str(self.root/'out')))
        info=task['artifact_info'][0]
        self.assertEqual(len(info['sha256']),64)
        self.assertEqual(Path(info['export']).stat().st_size,info['bytes'])

    def test_parallel(self):
        with patch.object(store,'S',self.root),patch.dict(engine.CFG['projects'],fixture=self.project):
            uid,=lai.parallel([dict(project='fixture',goal='review')],shared='one brief',inputs=['@art/sample.png'])
            self.assertEqual(lai.tasks()[0]['shared'],'one brief')
            self.assertNotIn('shared',lai.result(uid))

    def test_registration(self):
        with patch('sys.argv',['register.py','claude']),patch.object(register.shutil,'which',return_value='claude.cmd'), \
                patch.object(register.subprocess,'run') as run:
            run.return_value.returncode=0
            run.return_value.stdout=' '.join(list(register.commands('claude',register.ROOT))[0][-2:])
            register.main()
            run.assert_called_once()
