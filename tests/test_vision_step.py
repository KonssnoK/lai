"""The vision chain step: yes/no questions per exported image, answered through internal compare jobs."""
import json
import tempfile
import threading
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

import lai
import runner
import script_job
import store


class VisionStepTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        self.art=self.d/'art'
        self.art.mkdir()
        Image.new('RGB',(32,32),'red').save(self.art/'ref.png')
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),image='img',permissions=dict(docker='allow'),
                             commands={'render':['python','r.py'],'sheet':['python','s.py']},
                             live_mounts={'art':{'path':str(self.art)}})):
            p.start()
            self.addCleanup(p.stop)
        self.vision_model=next(k for k,m in lai.CFG['models'].items() if m.get('mmproj'))
        self.spec={'questions':[{'q':'Is the arm raised?','pass_if':'yes','check':'raised_arm'},{'q':'Any extra object?','pass_if':'no'}],
                   'reference':'/live/art/ref.png','model':self.vision_model}
        lai.demo()

    def test_validation(self):
        for bad in ({'questions':[]},{'questions':[{'q':'x','pass_if':'maybe'}]},
                    dict(self.spec,reference='/live/art/../secret.png'),dict(self.spec,reference='/etc/passwd'),
                    dict(self.spec,model='small')):
            with self.assertRaises(ValueError,msg=str(bad)[:60]):
                lai.run_script('demo','render',then=['vision'],vision=bad)
        with self.assertRaises(ValueError):
            lai.run_script('demo','vision')  # not a first step
        with self.assertRaises(ValueError):
            store.enqueue('demo','x','reviewer',self.vision_model,4096,'off',compare=[{'file':str(self.art/'ref.png')}])  # fine to queue...
            runner.compare(dict(lai.read(lai.folder(lai.tasks()[-1]['id'])/'task.json'),questions=None))  # ...but not to run as a client view

    def test_questions_mode_answers_each_question(self):
        uid=store.enqueue('demo','q','reviewer',self.vision_model,4096,'off',compare=[{'file':str(self.art/'ref.png'),'label':'candidate'}],
                          questions=self.spec['questions'],internal=True,mode='read_only')
        task=lai.read(lai.folder(uid)/'task.json')
        reply={'answers':[{'answer':'yes','confidence':.9,'notes':'arm up'},{'answer':'yes','confidence':.8,'notes':'a bag'}]}
        with patch.object(runner,'infer',return_value=(json.dumps(reply),{'total_tokens':5},{})):
            runner.compare(task)
        self.assertEqual(task['status'],'rejected')
        self.assertEqual([a['ok'] for a in task['answers']],[True,False])
        self.assertEqual(task['answers'][0]['trust'],'unverified')
        self.assertIn('Any extra object? -> yes',task['summary'])

    def test_chain_render_vision_sheet(self):
        uid=lai.run_script('demo','render',then=['vision','sheet'],vision=self.spec)
        task=lai.read(lai.folder(uid)/'task.json')
        calls=[]
        def fake_check(folder,root,files,spec,remaining,cancel=None,live=False,keep_failed=False,step=None,progress=None):
            n=len(calls)
            calls.append(spec['checks'][0][1])
            if n==0:
                out=folder/'render-0'
                out.mkdir()
                for name in ('a.png','b.png','a_mask.png'):
                    Image.new('RGB',(16,16),'blue').save(out/name)
                return [dict(command=spec['checks'][0],exit=0,output='ok',images=[f'render-0/{x}' for x in ('a.png','b.png','a_mask.png')])]
            shelf=folder/'inputs'/'steps'/'1'/'result.json'
            calls.append(json.loads(shelf.read_text()))
            return [dict(command=spec['checks'][0],exit=0,output='sheet',images=[])]
        def answer_jobs():
            for _ in range(200):
                kids=[t for t in lai.tasks() if t.get('parent_task')==uid]
                if kids:
                    break
                time.sleep(.05)
            job=kids[0]
            self.assertEqual((len(kids),job['priority'],job['internal']),(1,-5,True))  # one low-priority job for all images
            self.assertEqual([i['name'] for i in job['vision_items']],['a.png','b.png'])
            job.update(status='passed',images=[{'file':'a.png','pass':True,'answers':[]},{'file':'b.png','pass':False,'answers':[]}])
            lai.save(job)
        threading.Thread(target=answer_jobs).start()
        task.update(status='running',start=time.time())
        with patch.object(script_job,'check',fake_check),patch.object(script_job,'VISION_POLL',.05),patch.object(runner.assets,'publish'):
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'passed',task.get('escalation'))
        self.assertEqual(calls[0],'r.py')
        report={e['file']:e['pass'] for e in task['script_result']['vision']['images']}
        self.assertEqual(report,{'a.png':True,'b.png':False})  # the mask was skipped
        self.assertEqual({e['file'] for e in calls[2]['images']},{'a.png','b.png'})  # sheet saw the vision result
        self.assertEqual(calls[2]['finalists'],['a.png'])  # passed vision (no gate in this chain)
        job=lai.read(lai.folder(task['vision_task'])/'task.json')
        self.assertEqual(job['vision_items'][0]['views'][0]['label'],'reference /live/art/ref.png')


class VisionBatchTests(VisionStepTests):
    def test_batch_checks_every_image_and_skips_queue_limit(self):
        items=[dict(name=n,views=[dict(file=str(self.art/'ref.png'),label='candidate '+n)],questions=self.spec['questions']) for n in ('a.png','b.png')]
        with patch.dict(lai.CFG,queue_limit=1):
            lai.submit('demo','fill the queue')
            with self.assertRaises(ValueError):
                lai.submit('demo','client job over the limit')
            uid=store.enqueue('demo','v','reviewer',self.vision_model,4096,'off',vision_items=items,internal=True,mode='read_only')
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter([{'answers':[{'answer':'yes','confidence':.9},{'answer':'no','confidence':.9}]},
                      {'answers':[{'answer':'no','confidence':.6},{'answer':'no','confidence':.9}]}])
        with patch.object(runner,'infer',side_effect=lambda *a,**k:(json.dumps(next(replies)),{'total_tokens':5},{})):
            runner.vision_batch(task)
        self.assertEqual([(e['file'],e['pass']) for e in task['images']],[('a.png',True),('b.png',False)])
        self.assertEqual(task['summary'],'1 of 2 images passed every question')

    def test_failing_vision_step_keeps_renders(self):
        uid=lai.run_script('demo','render',then=['vision'],vision=self.spec)
        task=lai.read(lai.folder(uid)/'task.json')
        def fake_check(folder,root,files,spec,remaining,cancel=None,live=False,keep_failed=False,step=None,progress=None):
            out=folder/'render-0'
            out.mkdir()
            Image.new('RGB',(16,16),'blue').save(out/'a.png')
            return [dict(command=spec['checks'][0],exit=0,output='ok',images=['render-0/a.png'])]
        task.update(status='running',start=time.time())
        with patch.object(script_job,'check',fake_check),patch.object(store,'enqueue',side_effect=ValueError('Queue full')), \
                patch.object(runner.assets,'publish') as publish:
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'escalated')
        self.assertIn('Queue full',task['issues'][0])
        self.assertEqual(task['image_names'],{'output-0.png':'a.png'})
        publish.assert_called_once()


class ReviewLoopTests(VisionStepTests):
    def test_region_questions_are_asked_on_their_crop(self):
        qs=[{'q':'Whole figure ok?','pass_if':'yes'},{'q':'Fingers normal?','pass_if':'yes','check':'hands','box':[0,0,16,16],'scale':2}]
        uid=store.enqueue('demo','v','reviewer',self.vision_model,4096,'off',internal=True,mode='read_only',
                          vision_items=[dict(name='a.png',views=[dict(file=str(self.art/'ref.png'),label='candidate a.png')],questions=qs)])
        task=lai.read(lai.folder(uid)/'task.json')
        prompts=[]
        def infer(messages,*a,**k):
            prompts.append(messages[1]['content'])
            return json.dumps({'answers':[{'answer':'yes','confidence':.9}]}),{'total_tokens':1},{}
        with patch.object(runner,'infer',infer):
            runner.vision_batch(task)
        self.assertEqual(len(prompts),2)  # one prompt for the whole image, one for the crop
        self.assertIn('crop [0, 0, 16, 16] x2',json.dumps(prompts[1]))
        self.assertEqual([a['box'] for a in task['images'][0]['answers']],[None,[0,0,16,16]])
        self.assertEqual(task['images'][0]['answers'][1]['check'],'hands')

    def test_labels_become_calibration_samples(self):
        uid=store.enqueue('demo','v','reviewer',self.vision_model,4096,'off',internal=True,mode='read_only',vision_items=[])
        t=lai.read(lai.folder(uid)/'task.json')
        t.update(status='passed',images=[{'file':f'{n}.png','pass':True,'answers':[{'q':'Nude below the waist?','check':'nude_lower',
                 'answer':'yes','self_reported_confidence':.95}]} for n in 'abc'])
        lai.save(t)
        out=lai.label_vision('demo',[{'task':uid,'image':f'{n}.png','check':'nude_lower','correct_answer':'no' if n!='c' else 'yes'}
                                     for n in 'abc'])
        high=out['checks'][self.vision_model]['nude_lower']['high']
        self.assertEqual((out['recorded'],high['count'],round(high['accuracy'],2),high['manual_review']),(3,3,.33,True))
        lai.label_vision('demo',[{'task':uid,'image':'a.png','check':'nude_lower','correct_answer':'yes'}])  # corrected verdict replaces
        self.assertEqual(len(__import__('calibration').labels(store.S,'demo')),3)
        with self.assertRaisesRegex(ValueError,'Label 1'):
            lai.label_vision('demo',[{'task':uid,'image':'zzz.png','check':'nude_lower','correct_answer':'no'}])


class UnnamedQuestionLabelTests(VisionStepTests):
    def test_label_by_question_text_without_check_name(self):
        q='Does it look like ancient Greece, with no baroque furniture?'
        uid=store.enqueue('demo','v','reviewer',self.vision_model,4096,'off',internal=True,mode='read_only',vision_items=[])
        t=lai.read(lai.folder(uid)/'task.json')
        t.update(status='passed',images=[{'file':'tavern.png','pass':True,'answers':[{'q':q,'answer':'yes','self_reported_confidence':.9}]}])
        lai.save(t)
        out=lai.label_vision('demo',[{'task':uid,'image':'tavern.png','check':q,'correct_answer':'no'}])
        key=__import__('calibration').check_name(q)
        self.assertEqual(out['checks'][self.vision_model][key]['high']['count'],1)
        self.assertEqual(key,'does_it_look_like_ancient_greece_with_no_baroque_furniture')


class ReplayTests(VisionStepTests):
    def test_replay_scores_another_model_against_labels(self):
        img=self.art/'ref.png'
        items=[{'name':'ref.png','views':[{'file':str(img),'label':'candidate ref.png'}],
                'questions':[{'q':'Empty of people?','check':'scene_empty'},{'q':'Any writing?','pass_if':'no'}]}]
        uid=store.enqueue('demo','v','reviewer',self.vision_model,4096,'off',internal=True,mode='read_only',vision_items=items)
        t=lai.read(lai.folder(uid)/'task.json')
        t.update(status='passed',images=[{'file':'ref.png','pass':False,'answers':[
            {'q':'Empty of people?','check':'scene_empty','answer':'yes','self_reported_confidence':.9},
            {'q':'Any writing?','answer':'yes','self_reported_confidence':.9}]}])
        lai.save(t)
        lai.label_vision('demo',[{'task':uid,'image':'ref.png','check':'scene_empty','correct_answer':'yes'},
                                 {'task':uid,'image':'ref.png','question':'Any writing?','correct_answer':'no'}])
        with self.assertRaisesRegex(ValueError,'vision models'):
            lai.replay_vision('demo',['small'])
        with patch.object(lai.Path,'is_file',return_value=True):
            out=lai.replay_vision('demo',[self.vision_model])
        self.assertEqual((out['images'],out['questions']),(1,2))
        self.assertEqual(out['baseline'][self.vision_model],{'scene_empty':{'count':1,'correct':1},'any_writing':{'count':1,'correct':0}})
        job=lai.read(lai.folder(out['jobs'][self.vision_model])/'task.json')
        self.assertEqual(job['vision_items'][0]['expected'],['yes','no'])
        reply={'answers':[{'answer':'no','confidence':.8,'notes':'a man'},{'answer':'no','confidence':.9,'notes':'blank'}]}
        with patch.object(runner,'infer',return_value=(json.dumps(reply),{'total_tokens':5},{})):
            runner.vision_batch(job)
        replay=job['replay']
        self.assertEqual((replay['accuracy'],replay['checks']['scene_empty']['accuracy'],replay['checks']['any_writing']['accuracy']),(.5,0,1))
        self.assertIsNotNone(replay['seconds_per_image'])


class ReferenceCropTests(VisionStepTests):
    def test_box_is_scaled_to_a_reference_of_another_size(self):
        self.assertEqual(runner.scaled_box([624,912,1248,1824],(1248,1824),(397,600)),[198,300,397,600])
        Image.new('RGB',(64,64),'blue').save(self.d/'cand.png')
        views=[{'file':str(self.art/'ref.png'),'label':'reference'},{'file':str(self.d/'cand.png'),'label':'candidate'}]
        items=[{'name':'cand.png','views':views,'questions':[{'q':'Teeth?','box':[32,32,64,64],'scale':2},
                                                            {'q':'Iris?','box':[0,0,32,32],'reference_box':[0,0,8,8]}]}]
        uid=store.enqueue('demo','v','reviewer',self.vision_model,4096,'off',internal=True,mode='read_only',vision_items=items)
        task=lai.read(lai.folder(uid)/'task.json')
        crops=[]
        real=runner.assets.view
        def view(path,box=None,scale=1):
            crops.append((Path(path).name,box))
            return real(path,box,scale)
        reply={'answers':[{'answer':'yes','confidence':.9,'notes':'x'}]}
        with patch.object(runner.assets,'view',view),patch.object(runner,'infer',return_value=(json.dumps(reply),{'total_tokens':5},{})):
            runner.vision_batch(task)
        self.assertEqual(crops,[('ref.png',[16,16,32,32]),('cand.png',[32,32,64,64]),('ref.png',[0,0,8,8]),('cand.png',[0,0,32,32])])
        self.assertTrue(task['images'][0]['pass'])
        with self.assertRaises(ValueError):
            script_job.validate_vision(lai.CFG['projects']['demo'],{'questions':[{'q':'x','reference_box':[0,0,4,4]}]},True)
