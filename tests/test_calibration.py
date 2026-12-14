import json
import time
import tempfile
from pathlib import Path
from unittest import TestCase
from PIL import Image
from unittest.mock import patch

import agent
import assets
import calibration
import lai
import runner
import store
from bench import vision_detail


def report(state,run,model,rows,project=None):
    folder=state/'vision-bench'/run/model
    folder.mkdir(parents=True)
    data=dict(model=model,calibration=vision_detail.calibration(rows))
    if project:
        data['project']=project
    (folder/'result.json').write_text(json.dumps(data),encoding='utf8')


class CalibrationTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))

    def test_self_rating_is_labelled(self):
        v=assets.verdict({'pass':True,'defects':[],'confidence':.95})
        self.assertEqual(v,{'pass':True,'defects':[],'self_reported_confidence':.95})

    def test_trust_needs_measured_accuracy(self):
        model='qwen4-lora-vision'
        self.assertEqual(calibration.trust(self.state,model,'demo',None,.95)['trust'],'unverified')
        self.assertEqual(calibration.trust(self.state,model,'demo','nose',.95)['trust'],'unverified')
        good=[dict(case='nose',correct=True,confidence=.97)]*120
        weak=[dict(case='nose',correct=True,confidence=.97)]*5
        report(self.state,'a'*32,model,weak,'demo')
        self.assertEqual(calibration.trust(self.state,model,'demo','nose',.95)['trust'],'unverified')
        report(self.state,'b'*32,model,good,'other')
        self.assertEqual(calibration.trust(self.state,model,'demo','nose',.95)['trust'],'unverified')
        report(self.state,'c'*32,model,good)
        # Project reports take precedence over untagged ones, and the demo report is weak.
        self.assertEqual(calibration.trust(self.state,model,'demo','nose',.95)['trust'],'unverified')
        result=calibration.trust(self.state,model,'other','nose',.95)
        self.assertEqual((result['trust'],result['basis']['count']),('calibrated',120))
        self.assertIn('low-confidence',calibration.trust(self.state,model,'other','nose',.3)['reason'])
        summary=lai.options()['vision_calibration'][model]
        self.assertEqual(set(summary),{'demo','other','*'})
        self.assertFalse(summary['other']['checks']['nose']['high']['manual_review'])

    def test_submit_validates_check_name(self):
        with self.assertRaises(ValueError):
            lai.submit('demo','review',vision_check='../x')
        uid=lai.submit('demo','review',vision_check='nose_length')
        self.assertEqual(lai.read(lai.folder(uid)/'task.json')['vision_check'],'nose_length')

    def test_vision_task_reports_trust(self):
        art=self.state/'art'
        art.mkdir()
        Image.new('RGB',(32,32),(200,0,0)).save(art/'face.png')
        report(self.state,'d'*32,'qwen4-vision',[dict(case='nose',correct=True,confidence=.97)]*120,'demo')
        with patch.dict(lai.CFG['projects']['demo'],path=str(self.state/'demo'),mounts={'art':{'path':str(art),'files':['*.png']}},
                        permissions=dict(edit='allow',docker='allow')):
            lai.demo()
            uid=lai.submit('demo','Is the nose unchanged?',role='reviewer',model='qwen4-vision',inputs=['@art/face.png'],
                           vision_check='nose')
            task=lai.read(lai.folder(uid)/'task.json')
            task.update(status='running',start=time.time())
            replies=iter([dict(action='view',path='@art/face.png'),
                          dict(action='finish',summary='same',verdict={'pass':True,'defects':[],'confidence':.96})])
            with patch.object(agent,'infer',side_effect=lambda *a:(json.dumps(next(replies)),dict(total_tokens=5),{})), \
                    patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
                agent.execute(task,lai.folder(uid),lai.save)
        self.assertEqual(task['status'],'passed')
        self.assertEqual(task['verdict']['trust'],'calibrated')
        self.assertEqual(task['verdict']['self_reported_confidence'],.96)


class VisionBudgetTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))
        self.art=self.state/'art'
        self.art.mkdir()
        for name in ('a.png','b.png'):
            Image.new('RGB',(64,64),(200,0,0)).save(self.art/name)
        self.enterContext(patch.dict(lai.CFG['projects']['demo'],path=str(self.state/'demo'),
                                     mounts={'art':{'path':str(self.art),'files':['*.png']}},
                                     permissions=dict(edit='allow',docker='allow')))
        self.enterContext(patch.dict(lai.CFG,max_context=65536,context_pool=65536))
        lai.demo()

    def test_compare_single_shot(self):
        views=[dict(path='@art/a.png',box=[0,0,32,32],scale=2),dict(path='@art/b.png')]
        with self.assertRaises(ValueError):
            lai.compare('demo','Same?',[dict(path='@art/a.png',scale=9)],model='qwen4-vision')
        with self.assertRaises(ValueError):
            lai.compare('demo','Same?',views,model='small')
        uid=lai.compare('demo','Is the nose the same length?',views,model='qwen4-vision',vision_check='nose')
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='running',start=time.time())
        seen=[]
        def infer(messages,*args):
            seen.append(messages)
            return json.dumps({'pass':False,'defects':['nose longer'],'confidence':.8}),dict(total_tokens=9,completion_tokens=3),{}
        with patch.object(runner,'infer',infer):
            lai.run(task)
        result=lai.result(uid)
        self.assertEqual(len(seen),1)
        self.assertEqual(sum(p['type']=='image_url' for p in seen[0][1]['content']),2)
        self.assertEqual(result['status'],'rejected')
        self.assertEqual(result['issues'],['nose longer'])
        self.assertEqual(result['verdict']['defects'],['nose longer'])
        self.assertEqual(result['verdict']['trust'],'unverified')
        self.assertEqual(lai.result(lai.retry(uid))['compare'],task['compare'])

    def test_vision_context_and_compaction(self):
        uid=lai.submit('demo','Compare',role='reviewer',model='qwen4-vision',inputs=['@art/a.png','@art/b.png'])
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertGreaterEqual(task['context'],6144+2600*4)
        task.update(status='running',start=time.time(),context=16384)
        pad='x'*3000
        replies=iter([dict(action='view',path='@art/a.png'),dict(action='view',path='@art/b.png')]+
                     [dict(action='read',path='calc.py',note=pad)]*5+
                     [dict(action='finish',summary='same',verdict={'pass':True,'defects':[],'confidence':.9})])
        with patch.object(agent,'infer',side_effect=lambda *a:(json.dumps(next(replies)),dict(total_tokens=5),{})), \
                patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertEqual(task['status'],'passed')
        self.assertTrue(task['compacted'])

    def test_difference_view(self):
        Image.new('RGB',(64,64),(200,0,0)).save(self.art/'b.png')
        im=Image.new('RGB',(64,64),(200,0,0))
        im.paste((0,0,0),(40,10,44,30))
        im.save(self.art/'c.png')
        same,stats=assets.difference(self.art/'a.png',self.art/'b.png')
        self.assertEqual((stats['changed_fraction'],stats['changed_box']),(0,None))
        _,stats=assets.difference(self.art/'a.png',self.art/'c.png',[32,0,64,64],2,8)
        self.assertEqual(stats['changed_box'],[8,10,12,30])
        self.assertAlmostEqual(stats['changed_fraction'],80/(32*64),5)
        Image.new('RGB',(32,32)).save(self.art/'small.png')
        with self.assertRaisesRegex(ValueError,'differ in size'):
            assets.difference(self.art/'a.png',self.art/'small.png')
        uid=lai.compare('demo','Same?',[dict(diff=['@art/a.png','@art/c.png'],gain=8),dict(path='@art/a.png')],model='qwen4-vision')
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='running',start=time.time())
        seen=[]
        def infer(messages,*args):
            seen.append(messages)
            return json.dumps({'pass':False,'defects':['dark bar'],'confidence':.7}),dict(total_tokens=9,completion_tokens=3),{}
        with patch.object(runner,'infer',infer):
            lai.run(task)
        self.assertIn('changed_box',seen[0][1]['content'][1]['text'])
        measured,=lai.result(uid)['measurements']
        self.assertEqual((measured['view'],measured['changed_box']),(1,[40,10,44,30]))
        self.assertEqual(lai.result(uid)['status'],'rejected')
        with self.assertRaises(ValueError):
            lai.compare('demo','Same?',[dict(diff=['@art/a.png'])],model='qwen4-vision')

    def test_agent_diff_action(self):
        uid=lai.submit('demo','Compare',role='reviewer',model='qwen4-vision',inputs=['@art/a.png','@art/b.png'])
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='running',start=time.time())
        replies=iter([dict(action='diff',a='@art/a.png',b='@art/b.png',scale=2),
                      dict(action='finish',summary='same',verdict={'pass':True,'defects':[],'confidence':.9})])
        seen=[]
        def infer(messages,*a):
            seen.append(list(messages))
            return json.dumps(next(replies)),dict(total_tokens=5),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertEqual(task['status'],'passed')
        self.assertIn('Difference',seen[-1][-1]['content'][0]['text'])
        self.assertEqual(task['measurements'][0]['changed_fraction'],0)

    def test_agent_failing_verdict_is_rejected(self):
        uid=lai.submit('demo','Compare',role='reviewer',model='qwen4-vision',inputs=['@art/a.png'])
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='running',start=time.time())
        replies=iter([dict(action='view',path='@art/a.png'),
                      dict(action='finish',summary='nose longer',verdict={'pass':False,'defects':['nose longer'],'confidence':.8})])
        with patch.object(agent,'infer',side_effect=lambda *a:(json.dumps(next(replies)),dict(total_tokens=5),{})), \
                patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            lai.run(task)
        result=lai.result(uid)
        self.assertEqual((result['status'],result['issues'],result['escalation']),('rejected',['nose longer'],None))
        self.assertEqual(lai.result(lai.retry(uid))['status'],'queued')

    def test_edge_mode_ignores_shading_and_shows_direction(self):
        from PIL import ImageDraw
        def nose(path,length,shade):
            im=Image.new('RGB',(64,64),(200,160,140))
            draw=ImageDraw.Draw(im)
            draw.rectangle((0,0,63,63),fill=(200-shade,160-shade,140-shade))
            draw.line((32,10,32,10+length),fill=(40,20,20),width=2)
            im.save(self.art/path)
        nose('ref.png',20,0)
        nose('shaded.png',20,30)
        nose('longer.png',30,0)
        _,shading=assets.difference(self.art/'ref.png',self.art/'shaded.png')
        self.assertGreater(shading['changed_fraction'],.9)
        _,edges=assets.difference(self.art/'ref.png',self.art/'shaded.png',mode='edges')
        self.assertEqual((edges['only_a_fraction'],edges['only_b_fraction']),(0,0))
        _,edges=assets.difference(self.art/'ref.png',self.art/'longer.png',mode='edges')
        a,b=edges['a_outline_box'],edges['b_outline_box']
        self.assertGreater(b[3]-b[1],a[3]-a[1])
        self.assertGreater(edges['only_b_fraction'],0)
        with self.assertRaises(ValueError):
            assets.difference(self.art/'ref.png',self.art/'longer.png',mode='canny')
        uid=lai.compare('demo','Is the nose longer?',[dict(diff=['@art/ref.png','@art/longer.png'],mode='edges')],model='qwen4-vision')
        self.assertEqual(lai.read(lai.folder(uid)/'task.json')['compare'][0]['mode'],'edges')
