import json
import base64
import hashlib
import os
import io
from PIL import Image
from pathlib import Path
import tempfile
import threading
import time
from unittest import TestCase
from unittest.mock import patch

import httpx

import engine
import gateway
import kilo
import lai
import store


class GatewayTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))
        self.enterContext(patch.object(gateway,'models',return_value=['small']))
        self.enterContext(patch.object(gateway,'hold_until',0))
        self.enterContext(patch.dict(engine.CFG,default_model='small',max_context=16384,context_pool=16384))
        server=gateway.Server(0,'fixture')
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.shutdown)
        self.client=self.enterContext(httpx.Client(base_url='http://127.0.0.1:'+str(server.server_port),
                 trust_env=False,headers={'Authorization':'Bearer fixture'},timeout=4))
        self.body=dict(messages=[dict(role='user',content='private-fixture')],model='small',max_tokens=512)

    def test_auth_and_scope(self):
        self.assertEqual(self.client.get('/v1/models',headers={'Authorization':'Bearer no'}).status_code,401)
        self.assertEqual(self.client.get('/v1/models',headers={'Origin':'https://example.net'}).status_code,403)
        self.assertEqual(self.client.get('/v1/models').json()['data'][0]['id'],'small')
        for change in (dict(model='bad'),dict(messages=[]),dict(max_tokens=-1),dict(tools=[{}]),
                       dict(messages=[dict(role='user',content=[dict(type='image_url',image_url='file:///x')])])):
            self.assertEqual(self.client.post('/v1/chat/completions',json={**self.body,**change}).status_code,400)
        self.assertFalse(lai.tasks())

    def upstream(self,request):
        body=json.loads(request.content)
        if request.url.path=='/apply-template':
            return httpx.Response(200,json={'prompt':'hello'})
        if request.url.path=='/tokenize':
            return httpx.Response(200,json={'tokens':[1]*600})
        assert 'api_key' not in body and body['tools'][0]['function']['name']=='lookup'
        usage=dict(total_tokens=610,completion_tokens=10,prompt_tokens=600)
        if body.get('stream'):
            frame=dict(choices=[dict(delta=dict(tool_calls=[dict(index=0,function=dict(name='lookup'))]),finish_reason='tool_calls')])
            self.assertTrue(body['return_progress'])
            prefill=dict(prompt_progress=dict(total=600,cache=100,processed=350,time_ms=2000))
            final=dict(usage=usage,timings=dict(prompt_per_second=125,predicted_per_second=19))
            return httpx.Response(200,text=''.join('data: '+json.dumps(p)+'\n\n' for p in (prefill,frame,final))+'data: [DONE]\n\n')
        return httpx.Response(200,json=dict(choices=[dict(message=dict(content='blue'),finish_reason='stop')],usage=usage))

    def test_completion_and_native_stream(self):
        def process():
            deadline=time.monotonic()+4
            while time.monotonic()<deadline:
                for t in lai.tasks():
                    if t['status']=='queued':
                        gateway.reserve(t)
                        t.update(status='running',start=time.time())
                        lai.run(t)
                        return
                time.sleep(.02)
        with httpx.Client(transport=httpx.MockTransport(self.upstream)) as client,patch.object(engine,'HTTP',client):
            for streaming in (False,True):
                worker=threading.Thread(target=process)
                worker.start()
                payload=dict(self.body,stream=streaming,api_key='ignored',tools=[dict(type='function',function=dict(name='lookup'))])
                response=self.client.post('/v1/chat/completions',json=payload)
                worker.join()
                self.assertEqual(response.status_code,200)
                if streaming:
                    self.assertIn('tool_calls',response.text)
                    self.assertIn(': processing prompt',response.text)
                    self.assertNotIn('prompt_progress',response.text)
                    self.assertIn('[DONE]',response.text)
                else:
                    self.assertEqual(response.json()['choices'][0]['message']['content'],'blue')
                t=lai.tasks()[-1]
                if streaming:
                    self.assertEqual(t['timings']['predicted_per_second'],19)
                    self.assertNotIn('live',t)
                self.assertEqual((t['tokens'],t['context'],t['status']),(610,1240,'passed'))
                self.assertNotIn('private-fixture',json.dumps(t))
                self.assertFalse((lai.folder(t['id'])/'answer.json').exists())
                self.assertGreater(t['priority'],10)
        self.assertEqual(lai.tasks()[0]['session'],lai.tasks()[1]['session'])
        self.assertFalse(gateway.interactive_hold())

    def test_interactive_priority_and_cancellation(self):
        slow=lai.submit('demo','queued',priority=10)
        result=[]
        client=threading.Thread(target=lambda:result.append(self.client.post('/v1/chat/completions',json=self.body)))
        client.start()
        deadline=time.monotonic()+2
        while len(lai.tasks())<2 and time.monotonic()<deadline:
            time.sleep(.02)
        first,second=lai.order(lai.tasks())
        self.assertEqual(second['id'],slow)
        self.assertTrue(first['provider'])
        lai.fail(first,InterruptedError())
        lai.save(first)
        client.join(3)
        self.assertEqual(result[0].status_code,502)
        self.assertNotIn(first['id'],gateway.pending)
        with self.assertRaisesRegex(ValueError,'IDE'):
            lai.retry(first['id'])

    def test_over_budget_request(self):
        body,_=gateway.validate(dict(self.body,max_tokens=16000))
        with patch.dict(gateway.pending,trial=gateway.Exchange(body)),\
                httpx.Client(transport=httpx.MockTransport(self.upstream)) as client,\
                patch.object(engine,'HTTP',client),self.assertRaisesRegex(ValueError,'Context full'):
            gateway.reserve(dict(id='trial'))

    def test_kilo_recounts_tool_excerpts_only_on_overflow(self):
        body,_=gateway.validate(self.body)
        body['messages'].append(dict(role='tool',tool_call_id='call1',content='a'*20000+'END'))
        def measure(candidate):
            return 5000+len(candidate['messages'][-1]['content']),dict(window=16384)
        exchange=gateway.Exchange(body,kilo=True)
        task=dict(id='trial')
        with patch.dict(gateway.pending,trial=exchange),patch.object(gateway,'measure',side_effect=measure) as count:
            gateway.reserve(task)
            gateway.reserve(task)
            self.assertEqual(count.call_count,2)
        self.assertEqual(task['context_usage']['original_reserve'],25003)
        self.assertEqual(task['context_usage']['tool_excerpts'],1)
        self.assertEqual(len(body['messages'][-1]['content']),20003)
        self.assertEqual(exchange.body['messages'][0],body['messages'][0])
        tool=exchange.body['messages'][-1]
        self.assertEqual(tool['tool_call_id'],'call1')
        self.assertIn('LAI omitted',tool['content'])
        self.assertTrue(tool['content'].endswith('END'))
        self.assertLess(task['context'],16384)

    def test_kilo_handoff_routes_only_final_text(self):
        (self.state/'.git').mkdir()
        spec=dict(path=str(self.state))
        path=self.state.resolve().as_posix()
        digest=hashlib.sha256((path.lower() if os.name=='nt' else path).encode()).hexdigest()
        with patch.dict(engine.CFG,projects={'first':spec,'second':spec}):
            self.assertIsNone(gateway.handoff_project(digest))
        with patch.dict(engine.CFG,projects={'first':spec}):
            self.assertIsNone(gateway.handoff_project('missing'))
            spec['kilo_checkpoints']=False
            self.assertIsNone(gateway.handoff_project(digest))
            spec['kilo_checkpoints']=True
            frames=[dict(delta=dict(reasoning_content='private')),
                    dict(delta=dict(content='Check ')),dict(delta=dict(content='tests'),finish_reason='stop')]
            payload=''.join('data: '+json.dumps(dict(choices=[f]))+'\n\n' for f in frames)
            def upstream(request):
                return httpx.Response(200,text=payload+'data: [DONE]\n\n')
            uid='a'*32
            task=dict(id=uid)
            exchange=gateway.Exchange(dict(self.body,stream=True),kilo=True,handoff=digest)
            with patch.dict(gateway.pending,{uid:exchange}),httpx.Client(transport=httpx.MockTransport(upstream)) as client,patch.object(engine,'HTTP',client):
                gateway.run(task,self.state/uid,lai.save)
            self.assertEqual(task['checkpoint_project'],'first')
            self.assertNotIn('Check tests',json.dumps(task))
            self.assertEqual(lai.recall('first')['results'][0]['text'],'Check tests')
            for bad in ['password=hidden','', 'x'*1601]:
                lai.memory.save_handoff(self.state,task,'first',bad)
                self.assertTrue(task['checkpoint_skipped'])
            self.assertEqual(lai.recall('first')['results'][0]['text'],'Check tests')

    def test_vision_routing_and_reasoning(self):
        image=io.BytesIO()
        Image.new('RGB',(16,16),'blue').save(image,'PNG')
        url='data:image/png;base64,'+base64.b64encode(image.getvalue()).decode()
        content=[dict(type='image_url',image_url=dict(url=url)),dict(type='text',text='Color?')]
        request=dict(model='qwen4-lora',messages=[dict(role='user',content=content)],reasoning_effort='high')
        with patch.object(gateway,'models',return_value=['qwen4-lora','qwen4-lora-vision','coder']):
            profile=kilo.profile('qwen4-lora',65536)
            self.assertTrue(profile['reasoning'] and profile['attachment'])
            self.assertEqual(profile['variants']['low'],dict(reasoningEffort='low'))
            self.assertIn('image',profile['modalities']['input'])
            self.assertFalse(kilo.profile('coder',65536)['attachment'])
            self.assertEqual(gateway.vision_model('qwen4-lora'),'qwen4-lora-vision')
            body,effort=gateway.validate(request)
            self.assertEqual(body['chat_template_kwargs'],dict(enable_thinking=True,reasoning_effort='high'))
            self.assertEqual(gateway.image_count(body),1)
            with patch.dict(gateway.pending,trial=gateway.Exchange(body)),\
                    httpx.Client(transport=httpx.MockTransport(self.upstream)) as client,patch.object(engine,'HTTP',client):
                task=dict(id='trial')
                gateway.reserve(task)
                self.assertEqual(task['context'],600+4096+128+2048)
            for bad in ['https://example.org/a.png','file:///a.png','data:image/png;base64,abcd']:
                request['messages'][0]['content'][0]['image_url']['url']=bad
                with self.assertRaises(ValueError):
                    gateway.validate(request)

    def test_config_preserves_settings_and_key(self):
        folder=self.state/'config'
        folder.mkdir()
        (self.state/'state').mkdir()
        path=folder/'kilo.jsonc'
        path.write_text('{\n// test\n"other":"https://example.org/", "mcp":{"existing":{}},\n}')
        kilo.configure(folder,self.state,engine.CFG)
        first=path.read_text()
        data=json.loads(first)
        self.assertIn('existing',data['mcp'])
        self.assertEqual(data['model'],'lai/small')
        self.assertEqual(data['compaction']['threshold_percent'],70)
        self.assertEqual(data['plugin'],[(self.state/'kilo-compaction.mjs').as_uri()])
        token=(self.state/'state/provider.key').read_text()
        self.assertNotIn(token,first)
        kilo.configure(folder,self.state,engine.CFG)
        self.assertEqual(path.read_text(),first)
        self.assertEqual((self.state/'state/provider.key').read_text(),token)
        self.assertEqual(len(list(folder.glob('*.bak'))),1)
