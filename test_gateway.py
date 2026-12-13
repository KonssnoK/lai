import json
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


class GatewayTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(lai,'S',self.state))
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
            return httpx.Response(200,text=''.join('data: '+json.dumps(p)+'\n\n' for p in (frame,dict(usage=usage)))+'data: [DONE]\n\n')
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
                    self.assertIn('[DONE]',response.text)
                else:
                    self.assertEqual(response.json()['choices'][0]['message']['content'],'blue')
                t=lai.tasks()[-1]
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
        token=(self.state/'state/provider.key').read_text()
        self.assertNotIn(token,first)
        kilo.configure(folder,self.state,engine.CFG)
        self.assertEqual(path.read_text(),first)
        self.assertEqual((self.state/'state/provider.key').read_text(),token)
        self.assertEqual(len(list(folder.glob('*.bak'))),1)
