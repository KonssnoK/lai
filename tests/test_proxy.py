"""The ComfyUI proxy against a stub upstream. No real ComfyUI is contacted."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit
import urllib.request

import comfy_proxy
import sandbox


class Stub(BaseHTTPRequestHandler):
    seen=[]

    def log_message(self,*a):
        pass

    def reply(self):
        size=int(self.headers.get('Content-Length') or 0)
        body=self.rfile.read(size) if size else b''
        Stub.seen.append((self.command,self.path,body))
        data=json.dumps({'ok':self.path}).encode()
        self.send_response(200)
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET=do_POST=do_DELETE=reply


def serve(handler):
    server=ThreadingHTTPServer(('127.0.0.1',0),handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    return server


class ProxyTests(TestCase):
    def setUp(self):
        Stub.seen=[]
        upstream=serve(Stub)
        self.addCleanup(upstream.server_close)
        self.addCleanup(upstream.shutdown)
        self.enterContext(patch.object(comfy_proxy,'UPSTREAM',urlsplit(f'http://127.0.0.1:{upstream.server_port}')))
        proxy=serve(comfy_proxy.Handler)
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        self.base=f'http://127.0.0.1:{proxy.server_port}'

    def call(self,method,path,body=None,headers=None):
        req=urllib.request.Request(self.base+path,data=body,method=method,headers=headers or {})
        try:
            with urllib.request.urlopen(req,timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_allowlist(self):
        for method,path in [('GET','/queue'),('GET','/history/abc'),('GET','/api/history'),('GET','/view?filename=a.png'),
                            ('GET','/object_info/KSampler'),('GET','/models/loras'),('POST','/upload/image')]:
            self.assertEqual(self.call(method,path,b'x' if method=='POST' else None),200,(method,path))
        for method,path in [('POST','/interrupt'),('POST','/api/interrupt'),('POST','/queue'),('POST','/free'),
                            ('POST','/history'),('DELETE','/queue'),('GET','/internal/logs'),('GET','/../free'),
                            ('PUT','/prompt')]:
            self.assertEqual(self.call(method,path,b'{}' if method!='GET' else None),403,(method,path))
        self.assertEqual(self.call('GET','/ws',headers={'Upgrade':'websocket','Connection':'Upgrade'}),403)
        self.assertNotIn('/interrupt',[p for _,p,_ in Stub.seen])
        self.assertFalse(any(m=='DELETE' for m,_,_ in Stub.seen))

    def test_prompt_cannot_jump_the_queue(self):
        body=json.dumps({'prompt':{'1':{}},'front':True,'number':-1,'client_id':'x'}).encode()
        self.assertEqual(self.call('POST','/prompt',body,{'Content-Type':'application/json'}),200)
        sent=json.loads(Stub.seen[-1][2])
        self.assertEqual(sent,{'prompt':{'1':{}},'client_id':'x'})
        self.assertEqual(self.call('POST','/prompt',b'[]'),400)


class NetworkModeTests(TestCase):
    def test_mode_validation(self):
        self.assertIsNone(sandbox.network_mode({}))
        self.assertEqual(sandbox.network_mode({'network':{'comfyui':True}}),'comfyui')
        for bad in ({'allow':['0.0.0.0/0']},{'comfyui':True,'internet':True},True):
            with self.assertRaises(RuntimeError):
                sandbox.network_mode({'network':bad})

    def test_training_lock_blocks_network(self):
        with patch.object(sandbox,'training_busy',return_value=True),patch.object(sandbox,'docker') as docker:
            with self.assertRaisesRegex(RuntimeError,'training lock'):
                with sandbox.comfy_network('lai-x'):
                    pass
            docker.assert_not_called()

    def test_teardown_on_failure(self):
        calls=[]
        def docker(*args):
            calls.append(args[:2])
            return type('R',(),{'returncode':1 if args[0]=='run' else 0})()
        with patch.object(sandbox,'training_busy',return_value=False),patch.object(sandbox,'docker',docker):
            with self.assertRaisesRegex(RuntimeError,'proxy'):
                with sandbox.comfy_network('lai-x'):
                    pass
        self.assertIn(('rm','-f'),calls)
        self.assertIn(('network','rm'),calls)
