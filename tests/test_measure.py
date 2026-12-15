"""The measure chain step: median Lab of named boxes and dE76 to reference images, computed on the host."""
import json
import tempfile
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from PIL import Image

import lai
import measure
import runner
import script_job
import store


class MeasureTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        self.art=self.d/'art'
        self.art.mkdir()
        # The reference is twice the size of the renders: the box is scaled onto it.
        ref=Image.new('RGB',(64,64),(200,150,130))
        ref.paste((0,0,255),(0,0,64,20))
        ref.save(self.art/'ref.png')
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),image='img',permissions=dict(docker='allow'),
                             commands={'render':['python','r.py'],'sheet':['python','s.py']},
                             live_mounts={'art':{'path':str(self.art)}})):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()
        self.spec={'patches':{'cheek':[8,16,24,28]},'references':['/live/art/ref.png'],'max_de':3}

    def test_lab_of_known_colours(self):
        lab=measure.to_lab(np.array([[255,255,255],[0,0,0],[255,0,0]],dtype=float))
        np.testing.assert_allclose(lab[0],[100,0,0],atol=.05)
        np.testing.assert_allclose(lab[1],[0,0,0],atol=.05)
        np.testing.assert_allclose(lab[2],[53.24,80.09,67.20],atol=.05)

    def test_validation(self):
        for bad in ({'patches':{}},{'patches':{'c':[5,5,1,1]}},{'patches':{'c':[0,0,4,4]},'references':['/etc/x.png']},
                    {'patches':{'c':[0,0,4,4]},'max_de':-1},{'patches':{'c':[0,0,4,4]},'other':1}):
            with self.assertRaises(ValueError,msg=str(bad)):
                lai.run_script('demo','render',then=['measure'],measure=bad)
        with self.assertRaises(ValueError):
            lai.run_script('demo','render',measure=self.spec)  # settings without the step
        with self.assertRaises(ValueError):
            lai.run_script('demo','render',then=['measure','measure'],measure=self.spec)

    def test_chain_render_measure_sheet(self):
        uid=lai.run_script('demo','render',then=['measure','sheet'],measure=self.spec)
        task=lai.read(lai.folder(uid)/'task.json')
        calls=[]
        def fake_check(folder,root,files,spec,remaining,cancel=None,live=False,keep_failed=False,step=None,progress=None):
            calls.append(step)
            out=folder/f'step-{len(calls)}'
            out.mkdir()
            if step=='render':
                Image.new('RGB',(32,32),(200,150,130)).save(out/'same.png')
                Image.new('RGB',(32,32),(120,150,130)).save(out/'off.png')
                return [dict(command=[],exit=0,output='ok',images=['step-1/same.png','step-1/off.png'])]
            shelf=folder/'inputs'/'steps'/'1'
            calls.append(json.loads((shelf/'result.json').read_text()))
            return [dict(command=[],exit=0,output='sheet',images=[])]
        task.update(status='running',start=time.time())
        with patch.object(script_job,'check',fake_check),patch.object(runner.assets,'publish'):
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'passed')
        report={e['file']:e for e in task['script_result']['measure']['images']}
        self.assertTrue(report['same.png']['pass'])
        self.assertLess(report['same.png']['de']['/live/art/ref.png']['cheek'],1)
        self.assertFalse(report['off.png']['pass'])
        self.assertGreater(report['off.png']['max_de'],3)
        self.assertEqual(calls[2]['images'][0]['file'],'same.png')  # the sheet step saw the measure result
