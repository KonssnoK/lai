from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx

import dashboard
import lai
from engine import CFG, tuning


class DashboardTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state=Path(tmp.name)
        for override in (patch.object(lai,'S',self.state),patch.object(dashboard,'S',self.state),patch.dict(CFG)):
            override.start()
            self.addCleanup(override.stop)
        self.server=dashboard.Console(0)
        threading.Thread(target=self.server.serve_forever,args=(.02,),daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.client=httpx.Client(base_url='http://127.0.0.1:'+str(self.server.server_port),
                                 trust_env=False,headers={'X-LAI':self.server.token})
        self.addCleanup(self.client.close)

    def call(self,op,**params):
        return self.client.post('/api/'+op,json=params).raise_for_status().json()['result']

    def test_browser_boundaries(self):
        page=self.client.get('/')
        self.assertIn(self.server.token,page.text)
        self.assertIn("frame-ancestors 'none'",page.headers['Content-Security-Policy'])
        for headers in [{'Origin':'https://example.com'},{'X-LAI':'no'},{'Sec-Fetch-Site':'cross-site'}]:
            self.assertEqual(self.client.post('/api/profile',json={'mode':'mixed'},headers=headers).status_code,403)
        self.assertEqual(self.client.get('/',headers={'Host':'elsewhere.test'}).status_code,403)
        self.assertEqual(self.client.get('/config.json').status_code,404)
        self.assertFalse((self.state/'profile.json').exists())
        self.assertEqual(self.call('profile',mode='mixed'),'mixed')

    def test_queue_and_settings(self):
        limits=dict(tuning(),slots=3)
        self.assertEqual(self.call('settings',**limits),limits)
        self.assertEqual(self.client.post('/api/settings',json=dict(limits,slots=500)).status_code,400)
        uid=self.call('submit',project='demo',goal='Test fixture',role='debugger')
        self.assertEqual(self.call('task',task_id=uid)['status'],'queued')
        self.assertEqual(self.client.post('/api/settings',json=limits).status_code,400)
        self.assertEqual(self.call('cancel',task_id=uid),'requested')
        task=lai.read(lai.folder(uid)/'task.json')
        task['status']='cancelled'
        lai.save(task)
        retry=self.call('retry',task_id=uid,model='small')
        self.assertEqual(self.call('task',task_id=retry)['model'],'small')

    def test_artifacts(self):
        uid=self.call('submit',project='demo',goal='test')
        path=lai.folder(uid)/'change.patch'
        path.write_bytes(b'patch')
        task=lai.read(lai.folder(uid)/'task.json')
        task['artifacts']=[str(path),str(Path.cwd()/'config.json')]
        lai.save(task)
        self.assertEqual(self.call('detail',task_id=uid,kind='patch'),'patch')
        self.assertEqual(self.client.get(f'/artifact/{uid}/0').content,b'patch')
        self.assertEqual(self.client.get(f'/artifact/{uid}/1').status_code,404)
        self.assertEqual(self.client.post('/api/detail',json={'task_id':'../','kind':'log'}).status_code,400)

    def test_stop(self):
        self.assertEqual(self.call('stop'),'stopping')

    def test_preview(self):
        from PIL import Image
        from io import BytesIO
        uid=self.call('submit',project='demo',goal='preview')
        path=lai.folder(uid)/'output-0.png'
        Image.new('RGB',(480,480)).save(path)
        task=lai.read(lai.folder(uid)/'task.json')
        task['artifacts']=[str(path),str(Path.cwd()/'config.json')]
        lai.save(task)
        response=self.client.get(f'/preview/{uid}/0').raise_for_status()
        self.assertEqual(response.headers['Content-Type'],'image/png')
        with Image.open(BytesIO(response.content)) as preview:
            self.assertEqual(preview.size,(140,140))
        self.assertEqual(self.client.get(f'/preview/{uid}/1').status_code,404)
