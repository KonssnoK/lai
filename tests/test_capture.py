import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import creative
import workflow_capture

GRAPH={
    '1':{'class_type':'CheckpointLoaderSimple','inputs':{'ckpt_name':'sdxl.safetensors'}},
    '2':{'class_type':'LoraLoader','inputs':{'model':['1',0],'clip':['1',1],'lora_name':'eyes v2.safetensors',
                                             'strength_model':0.8,'strength_clip':0.6}},
    '3':{'class_type':'CLIPTextEncode','inputs':{'clip':['2',1],'text':'violet iris'}},
    '4':{'class_type':'CLIPTextEncode','inputs':{'clip':['2',1],'text':'blurry'}},
    '5':{'class_type':'LoadImage','inputs':{'image':'face.png'},'_meta':{'title':'Init face'}},
    '6':{'class_type':'LoadImageMask','inputs':{'image':'mask.png','channel':'alpha'}},
    '7':{'class_type':'ConditioningCombine','inputs':{'conditioning_1':['3',0],'conditioning_2':['3',0]}},
    '8':{'class_type':'KSampler','inputs':{'model':['2',0],'positive':['7',0],'negative':['4',0],'latent_image':['9',0],
                                          'seed':42,'steps':30,'cfg':6.5,'sampler_name':'euler','scheduler':'normal',
                                          'denoise':0.45}},
}


class CaptureTests(TestCase):
    def test_proposal(self):
        spec=workflow_capture.propose(json.loads(json.dumps(GRAPH)))
        p=spec['parameters']
        self.assertEqual(set(p),{'init','mask','prompt','negative','seed','steps','cfg','denoise',
                                 'lora_eyes_v2_model','lora_eyes_v2_clip'})
        self.assertEqual((p['prompt']['node'],p['negative']['node']),('3','4'))
        self.assertEqual(p['denoise'],dict(node='8',input='denoise',type='float',min=0.0,max=1.0))
        self.assertTrue(p['init']['required'])
        # The proposal is accepted by the workflow validator with model-supplied values.
        project=dict(workflows={'c5':dict(spec,parameters={k:v for k,v in p.items() if v['type'] not in ('init','mask','image')})})
        built=creative.graph(project,'c5',{'seed':7,'denoise':0.3,'prompt':'tongue out'})
        self.assertEqual((built['8']['inputs']['seed'],built['3']['inputs']['text']),(7,'tongue out'))
        self.assertEqual(built['8']['inputs']['cfg'],6.5)
        with self.assertRaises(ValueError):
            workflow_capture.propose({'1':{'class_type':'X','inputs':{'text':'api_key=abc'}}})

    def test_history_and_register(self):
        with patch.object(workflow_capture.httpx,'Client') as client:
            client.return_value.get.return_value.raise_for_status.return_value.json.return_value={
                'old':{'prompt':[1,'old',{'1':{'class_type':'A','inputs':{}}}]},'new':{'prompt':[2,'new',GRAPH]}}
            self.assertEqual(workflow_capture.from_history(),GRAPH)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'local.json').write_text(json.dumps({'projects':{'game':{'path':'x'}}}),encoding='utf8')
            spec=workflow_capture.propose(GRAPH)
            workflow_capture.register('game','c5',spec,root)
            saved=json.loads((root/'local.json').read_text('utf8'))
            self.assertEqual(saved['projects']['game']['path'],'x')
            self.assertIn('c5',saved['projects']['game']['workflows'])
            self.assertEqual(len(list(root.glob('local.json.bak-*'))),1)
            with self.assertRaises(ValueError):
                workflow_capture.register('game','c5',spec,root)
