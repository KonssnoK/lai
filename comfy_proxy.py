"""Allowlisting HTTP proxy to a shared ComfyUI, run inside a sidecar container by sandbox.py.

A networked job container sits on an internal Docker network whose only other member is this proxy. The proxy
forwards the calls a pipeline needs to queue renders, wait and fetch outputs. It refuses anything that would
disturb other users of the shared ComfyUI: interrupts, queue or history deletion, memory release, and jumping
the queue. Standard library only, so it runs on the stock Python image.
"""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import sys
from urllib.parse import urlsplit

UPSTREAM = urlsplit(os.environ.get('LAI_UPSTREAM', 'http://host.docker.internal:8188'))
PREFIX = r'^/(?:api/)?'
READ = re.compile(PREFIX+r'(?:history(?:/[\w-]{1,64})?|view|queue|prompt|object_info(?:/[\w.-]{1,128})?|'
                  r'models(?:/[\w.-]{1,128})?|system_stats|embeddings|extensions)$')
WRITE = re.compile(PREFIX+r'(?:prompt|upload/image|upload/mask)$')
LIMIT = 64*1024**2
HOP = {'connection','keep-alive','proxy-authenticate','proxy-authorization','te','trailers','transfer-encoding','upgrade'}


def allowed(method,path):
    route=urlsplit(path).path
    if method=='GET':
        return bool(READ.match(route))
    if method=='POST':
        return bool(WRITE.match(route))
    return False


def clean_prompt(body):
    """Queue at the back like everyone else. ComfyUI's front flag and explicit numbers would jump the queue."""
    data=json.loads(body)
    if not isinstance(data,dict) or not isinstance(data.get('prompt'),dict):
        raise ValueError('Expected {"prompt": {...}}')
    data.pop('front',None)
    data.pop('number',None)
    return json.dumps(data).encode()


class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'

    def log_message(self,fmt,*args):
        pass

    def refuse(self,status,message):
        body=json.dumps({'error':message}).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        print(f'refused {self.command} {urlsplit(self.path).path}: {message}',file=sys.stderr,flush=True)

    def forward(self):
        if self.headers.get('Upgrade'):
            return self.refuse(403,'WebSockets are not available. Poll /history instead.')
        if not allowed(self.command,self.path):
            return self.refuse(403,'Not allowed by LAI: '+self.command+' '+urlsplit(self.path).path)
        body=None
        if self.command=='POST':
            size=int(self.headers.get('Content-Length') or 0)
            if self.headers.get('Transfer-Encoding') or not 0<size<=LIMIT:
                return self.refuse(413,'Send a Content-Length body of up to 64 MiB')
            body=self.rfile.read(size)
            if re.match(PREFIX+'prompt$',urlsplit(self.path).path):
                try:
                    body=clean_prompt(body)
                except ValueError as error:
                    return self.refuse(400,str(error))
        headers={k:v for k,v in self.headers.items() if k.lower() not in HOP|{'host','content-length'}}
        if body is not None:
            headers['Content-Length']=str(len(body))
        upstream=HTTPConnection(UPSTREAM.hostname,UPSTREAM.port or 80,timeout=600)
        try:
            upstream.request(self.command,self.path,body=body,headers=headers)
            reply=upstream.getresponse()
            data=reply.read()
        except OSError as error:
            return self.refuse(502,'ComfyUI unreachable: '+type(error).__name__)
        finally:
            upstream.close()
        self.send_response(reply.status)
        for key,value in reply.getheaders():
            if key.lower() not in HOP|{'content-length'}:
                self.send_header(key,value)
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET=do_POST=forward

    def do_DELETE(self):
        self.refuse(403,'Not allowed by LAI')

    do_PUT=do_PATCH=do_DELETE


if __name__=='__main__':
    ThreadingHTTPServer(('0.0.0.0',8188),Handler).serve_forever()
