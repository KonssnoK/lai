"""Allowlisting HTTP proxy to a shared ComfyUI, run inside a sidecar container by sandbox.py.

A networked job container sits on an internal Docker network whose only other member is this proxy. The proxy
forwards the calls a pipeline needs to queue renders, wait and fetch outputs. It refuses anything that would
disturb other users of the shared ComfyUI: interrupts, queue or history deletion, memory release, and jumping
the queue. Standard library only, so it runs on the stock Python image.
"""
import difflib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import sys
import time
from urllib.parse import urlsplit

UPSTREAM = urlsplit(os.environ.get('LAI_UPSTREAM', 'http://host.docker.internal:8188'))
PREFIX = r'^/(?:api/)?'
READ = re.compile(PREFIX+r'(?:history(?:/[\w-]{1,64})?|view|queue|prompt|object_info(?:/[\w.-]{1,128})?|'
                  r'models(?:/[\w.-]{1,128})?|system_stats|embeddings|extensions)$')
WRITE = re.compile(PREFIX+r'(?:prompt|upload/image|upload/mask)$')
LIMIT = 64*1024**2
# GPU training locks, mounted read-only from the host. While one exists, no new prompt is queued.
LOCKS = [p for p in os.environ.get('LAI_LOCKS','').split(os.pathsep) if p]


def training():
    return any(os.path.exists(p) for p in LOCKS)


def options_for(entry,node,nodes,extra):
    config=extra.get('input_config')
    options=config[0] if isinstance(config,list) and config and isinstance(config[0],list) else None
    if options is None:
        options=valid_options(entry.get('class_type') or nodes.get(node,{}).get('class_type'),extra.get('input_name'))
    return options


def fix_separators(reply,request):
    """A prompt ComfyUI refused only for path separators (studio/x.safetensors where it lists studio\\x.safetensors):
    the same prompt with ComfyUI's own spelling of those names, or None. Every process of a job goes through this
    proxy, so a tool's subprocess needs no patch of its own."""
    try:
        data=json.loads(reply)
        body=json.loads(request)
        nodes=body['prompt']
    except (ValueError,KeyError,TypeError):
        return None
    fixed=0
    for node,entry in (data.get('node_errors') or {}).items():
        for error in entry.get('errors',[]) if isinstance(entry,dict) else []:
            extra=error.get('extra_info') or {}
            value,name=extra.get('received_value'),extra.get('input_name')
            if error.get('type')!='value_not_in_list' or not isinstance(value,str) or not isinstance(name,str):
                continue
            inputs=(nodes.get(node) or {}).get('inputs') or {}
            if inputs.get(name)!=value:
                continue
            options=options_for(entry,node,nodes,extra) or []
            same=[o for o in options if isinstance(o,str) and o!=value and o.replace('\\','/')==value.replace('\\','/')]
            if len(same)!=1:
                return None  # some other error, or an ambiguous name: let ComfyUI's reply through
            inputs[name]=same[0]
            fixed+=1
    if not fixed:
        return None
    print(f'rewrote {fixed} path separators to ComfyUI\'s spelling',file=sys.stderr,flush=True)
    return json.dumps(body).encode()


def suggest(reply,request):
    """Add the closest valid names to ComfyUI's value_not_in_list errors, so a job does not guess."""
    try:
        data=json.loads(reply)
        nodes=json.loads(request).get('prompt',{})
    except ValueError:
        return reply
    changed=False
    for node,entry in (data.get('node_errors') or {}).items():
        for error in entry.get('errors',[]) if isinstance(entry,dict) else []:
            extra=error.get('extra_info') or {}
            if error.get('type')!='value_not_in_list' or not isinstance(extra.get('received_value'),str):
                continue
            options=options_for(entry,node,nodes,extra)
            if not options:
                continue
            key=lambda v:str(v).replace('/','\\').lower()
            by_key={key(o):o for o in options}
            close=difflib.get_close_matches(key(extra['received_value']),list(by_key),n=3,cutoff=.4)
            error['lai_suggestions']=[by_key[c] for c in close]
            changed=True
    return json.dumps(data).encode() if changed else reply


def valid_options(class_type,name):
    if not isinstance(class_type,str) or not isinstance(name,str) or not re.fullmatch(r'[\w.-]{1,128}',class_type):
        return None
    upstream=HTTPConnection(UPSTREAM.hostname,UPSTREAM.port or 80,timeout=30)
    try:
        upstream.request('GET','/object_info/'+class_type)
        info=json.loads(upstream.getresponse().read()).get(class_type,{}).get('input',{})
    except (OSError,ValueError):
        return None
    finally:
        upstream.close()
    for group in ('required','optional'):
        spec=info.get(group,{}).get(name)
        if isinstance(spec,list) and spec and isinstance(spec[0],list):
            return spec[0]
    return None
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

    def reply(self,status,payload):
        body=json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
        if self.command=='GET' and urlsplit(self.path).path=='/lai/training':
            return self.reply(200,{'busy':training()})
        if not allowed(self.command,self.path):
            return self.refuse(403,'Not allowed by LAI: '+self.command+' '+urlsplit(self.path).path)
        body=None
        if self.command=='POST':
            size=int(self.headers.get('Content-Length') or 0)
            if self.headers.get('Transfer-Encoding') or not 0<size<=LIMIT:
                return self.refuse(413,'Send a Content-Length body of up to 64 MiB')
            body=self.rfile.read(size)
            if re.match(PREFIX+'prompt$',urlsplit(self.path).path):
                if training():
                    return self.refuse(423,'GPU training lock present. Queue again when GET /lai/training reports busy false.')
                try:
                    body=clean_prompt(body)
                except ValueError as error:
                    return self.refuse(400,str(error))
        headers={k:v for k,v in self.headers.items() if k.lower() not in HOP|{'host','content-length'}}
        try:
            reply,data=self.send_upstream(body,headers)
            if reply.status==400 and body is not None and re.match(PREFIX+'prompt$',urlsplit(self.path).path):
                again=fix_separators(data,body)
                if again is not None:
                    body=again
                    reply,data=self.send_upstream(body,headers)
        except OSError as error:
            return self.refuse(502,'ComfyUI unreachable: '+type(error).__name__)
        if reply.status==400 and body is not None and re.match(PREFIX+'prompt$',urlsplit(self.path).path):
            data=suggest(data,body)
        if reply.status==200 and body is not None and re.match(PREFIX+'prompt$',urlsplit(self.path).path):
            try:
                # LAI reads these lines at teardown to report GPU and queue time per job.
                print(f"queued {json.loads(data)['prompt_id']} {time.time():.3f}",file=sys.stderr,flush=True)
            except (ValueError,KeyError,TypeError):
                pass
        self.send_response(reply.status)
        for key,value in reply.getheaders():
            if key.lower() not in HOP|{'content-length'}:
                self.send_header(key,value)
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_upstream(self,body,headers):
        if body is not None:
            headers=dict(headers,**{'Content-Length':str(len(body))})
        upstream=HTTPConnection(UPSTREAM.hostname,UPSTREAM.port or 80,timeout=600)
        try:
            upstream.request(self.command,self.path,body=body,headers=headers)
            reply=upstream.getresponse()
            return reply,reply.read()
        finally:
            upstream.close()

    do_GET=do_POST=forward

    def do_DELETE(self):
        self.refuse(403,'Not allowed by LAI')

    do_PUT=do_PATCH=do_DELETE


if __name__=='__main__':
    ThreadingHTTPServer(('0.0.0.0',8188),Handler).serve_forever()
