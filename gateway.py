"""Loopback Chat Completions adapter owned by the active LAI worker."""
from contextlib import contextmanager
import base64
import io
import hashlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
import queue
import secrets
import select
import threading
import time

from PIL import Image
import engine
import memory
import pause
import store
from common import account
from engine import CFG,ROOT


# Only the worker handling the HTTP connection owns the request and its response.
pending={}
hold_until=0.0


def notify(task,kind,value):
    exchange=pending.get(task['id'])
    if exchange:
        try:
            exchange.send(kind,value)
        except InterruptedError:
            pass


def port():
    return CFG.get('provider_port',18742)


def interactive_hold():
    return CFG['slots']>1 and not pending and time.monotonic()<hold_until


def models():
    return [name for name,spec in CFG['models'].items()
            if all((ROOT/'models'/spec[k]).is_file() for k in ('file','lora','mmproj') if k in spec)]


def vision_model(name):
    base=CFG['models'][name]
    return next((n for n in models() if CFG['models'][n].get('mmproj') and
                 all(CFG['models'][n].get(k)==base.get(k) for k in ('file','lora'))),None)


def check_image(part):
    image=part.get('image_url')
    if not isinstance(image,dict) or not isinstance(image.get('url'),str):
        raise ValueError('Expected inline image')
    prefix,_,payload=image['url'].partition(',')
    fmt={'data:image/png;base64':'PNG','data:image/jpeg;base64':'JPEG','data:image/webp;base64':'WEBP'}.get(prefix)
    if not fmt:
        raise ValueError('Only inline PNG, JPEG or WebP images are supported')
    try:
        raw=base64.b64decode(payload,validate=True)
        with Image.open(io.BytesIO(raw),formats=[fmt]) as im:
            if im.width*im.height>8000000 or max(im.size)>8192 or getattr(im,'is_animated',False):
                raise ValueError('Use a smaller static image')
            im.verify()
    except (OSError,Image.DecompressionBombError,SyntaxError) as exc:
        raise ValueError('Invalid image') from exc


def image_count(body):
    return sum(s['type']=='image_url' for m in body['messages'] if isinstance(m.get('content'),list)
               for s in m['content'])


def validate(data):
    if not isinstance(data,dict):
        raise ValueError('Expected JSON object')
    name=data.get('model',CFG['default_model'])
    if name not in models():
        raise ValueError('Unknown or unavailable model')
    if type(data.get('stream',False)) is not bool or data.get('n',1)!=1:
        raise ValueError('Use one completion and a boolean stream flag')
    messages=data.get('messages')
    if not isinstance(messages,list) or not messages:
        raise ValueError('Messages required')
    for msg in messages:
        if not isinstance(msg,dict) or msg.get('role') not in ('user','assistant','system','developer','tool'):
            raise ValueError('Invalid message')
        content=msg.get('content')
        if isinstance(content,list):
            parts=[]
            for part in content:
                if not isinstance(part,dict):
                    raise ValueError('Invalid content')
                if part.get('type')=='text' and isinstance(part.get('text'),str):
                    parts.append(dict(type='text',text=part['text']))
                elif part.get('type')=='image_url' and msg['role']=='user':
                    check_image(part)
                    parts.append(dict(type='image_url',image_url=dict(url=part['image_url']['url'])))
                else:
                    raise ValueError('Unsupported content')
            msg['content']=parts if any(p['type']=='image_url' for p in parts) else '\n'.join(p['text'] for p in parts)
        elif not isinstance(content,str) and not (content is None and msg.get('tool_calls')):
            raise ValueError('Missing text or tool calls')
        if msg['role']=='developer':
            msg['role']='system'
    tools=data.get('tools',[])
    if not isinstance(tools,list) or not all(isinstance(t,dict) and t.get('type')=='function' and
            isinstance(t.get('function'),dict) and isinstance(t['function'].get('name'),str) for t in tools):
        raise ValueError('Expected function tools')
    images=image_count(data)
    if images and (images>6 or not vision_model(name)):
        raise ValueError('Use an installed vision profile and up to six images')
    effort=data.get('reasoning_effort') or data.get('reasoningEffort') or 'off'
    if effort=='none':
        effort='off'
    if effort not in engine.efforts(name):
        raise ValueError('Unsupported reasoning effort')
    limit=data.get('max_completion_tokens',data.get('max_tokens',4096))
    if type(limit)!=int or not 1<=limit<=CFG['max_context']:
        raise ValueError('Invalid output token limit')
    template=dict(enable_thinking=effort!='off')
    if effort not in ('off','on'):
        template['reasoning_effort']=effort
    allowed=('messages','tools','tool_choice','parallel_tool_calls','stream','temperature','top_p',
             'seed','stop','response_format','frequency_penalty','presence_penalty')
    body={k:data[k] for k in allowed if k in data and data[k] is not None}
    body.update(model=name,max_tokens=limit,chat_template_kwargs=template,cache_prompt=True)
    if body.get('stream'):
        body.update(stream_options=dict(include_usage=True),timings_per_token=True,return_progress=True)
    return body,effort


class Exchange:
    def __init__(self,body,kilo=False,handoff=None):
        self.body=body
        self.kilo=kilo
        self.handoff=handoff
        self.events=queue.Queue(256)
        self.closed=threading.Event()
        self.reserved=None

    def send(self,kind,value):
        while not self.closed.is_set():
            try:
                self.events.put((kind,value),timeout=.5)
                return
            except queue.Full:
                continue
        raise InterruptedError()


def headers():
    return {'Authorization':'Bearer '+engine.KEY}


def context_usage(body,total):
    """Apportion the measured text total by UTF-8 size. Never store payloads."""
    messages=body['messages']
    latest=max((i for i,m in enumerate(messages) if m['role']=='user'),default=-1)
    def size(value):
        return len(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode())
    weights={'tools':size(body['tools']) if body.get('tools') else 0,
             'instructions':0,'history':0,'latest_user':0,'tool_results':0}
    for i,m in enumerate(messages):
        key={'system':'instructions','developer':'instructions','tool':'tool_results'}.get(
            m['role'],'latest_user' if i==latest else 'history')
        weights[key]+=size(m)
    parts={k:round(total*v/sum(weights.values())) for k,v in weights.items()}
    parts[max(weights,key=weights.get)]+=total-sum(parts.values())
    return dict(text_tokens=total,estimated=parts,image_reserve=image_count(body)*2048,
                output_reserve=body['max_tokens'],margin=128,window=min(CFG['max_context'],CFG['context_pool']))


def measure(body):
    images=image_count(body)
    template=body
    if images:
        # Never tokenize base64. Reserve the projector's maximum per image.
        messages=[dict(m,content='\n'.join(p.get('text','[image]') for p in m['content']))
                  if isinstance(m.get('content'),list) else m for m in body['messages']]
        template=dict(body,messages=messages)
    formatted=engine.HTTP.post(engine.API+'/apply-template',json=template,headers=headers(),timeout=30)
    if formatted.status_code==400:
        raise ValueError('Model rejected the chat template or tools')
    prompt=formatted.raise_for_status().json()['prompt']
    tokens=engine.HTTP.post(engine.API+'/tokenize',headers=headers(),timeout=30,
                            json=dict(content=prompt,add_special=True,parse_special=True)).raise_for_status().json()['tokens']
    usage=context_usage(template,len(tokens))
    usage['image_reserve']=images*2048
    return len(tokens)+body['max_tokens']+128+images*2048,usage


def fit_kilo(body,required,usage):
    """Retry oversized Kilo prompts with clearly marked tool excerpts only."""
    original=required
    for cap in (8192,1024):
        messages=[]
        count=0
        for m in body['messages']:
            text=m.get('content')
            if m['role']=='tool' and isinstance(text,str) and len(text)>cap:
                marker=f'\n[LAI omitted {len(text)-cap} characters. Read a smaller range to verify.]\n'
                m=dict(m,content=text[:cap*3//4]+marker+text[-cap//4:])
                count+=1
            messages.append(m)
        if not count:
            continue
        candidate=dict(body,messages=messages)
        required,usage=measure(candidate)
        usage.update(original_reserve=original,tool_excerpts=count)
        if required<=usage['window']:
            return candidate,required,usage
    return body,required,usage


def reserve(task):
    """Count the loaded model's formatted prompt, including tool definitions."""
    exchange=pending.get(task['id'])
    if not exchange:
        raise InterruptedError()
    if exchange.reserved is None:
        required,exchange.usage=measure(exchange.body)
        if exchange.kilo and required>exchange.usage['window']:
            exchange.body,required,exchange.usage=fit_kilo(exchange.body,required,exchange.usage)
        if required>min(CFG['max_context'],CFG['context_pool']):
            raise ValueError('Context full. Compact history or reduce output tokens.')
        exchange.reserved=max(1024,required)
    task['context']=exchange.reserved
    task['context_usage']=exchange.usage


def handoff_project(digest):
    if not digest:
        return None
    matches=[]
    for name,spec in CFG['projects'].items():
        try:
            root=engine.project_root(spec)
            path=root.as_posix().lower() if os.name=='nt' else root.as_posix()
            if hashlib.sha256(path.encode()).hexdigest()==digest and (root/'.git').exists():
                matches.append(name)
        except (OSError,ValueError,RuntimeError,KeyError):
            continue
    if len(matches)==1 and CFG['projects'][matches[0]].get('kilo_checkpoints',True):
        return matches[0]


def run(task,folder,save):
    global hold_until
    exchange=pending.get(task['id'])
    if not exchange:
        raise InterruptedError()
    body=exchange.body
    streamed=body.get('stream',False)
    finished=False
    handoff=''
    project=handoff_project(exchange.handoff)
    last=0
    deadline=time.monotonic()+CFG['timeout']
    with engine.HTTP.stream('POST',engine.API+'/v1/chat/completions',json=body,
                            headers=headers(),timeout=CFG['timeout']) as response:
        if response.status_code!=200:
            if response.status_code==400:
                raise ValueError('Inference server rejected the request')
            raise RuntimeError('Inference failed')
        for line in response.iter_lines() if streamed else [response.read()]:
            if exchange.closed.is_set() or (folder/'cancel').exists():
                raise InterruptedError()
            if time.monotonic()>deadline:
                raise TimeoutError()
            if streamed:
                if not line.startswith('data:'):
                    continue
                line=line[5:].strip()
                if line=='[DONE]':
                    break
            part=json.loads(line)
            if 'error' in part:
                raise RuntimeError('Generation failed')
            part['model']=body['model']
            if part.get('prompt_progress'):
                timing=engine.prompt_timing(part['prompt_progress'])
                save(dict(task,tokens=timing['cache_n']+timing['prompt_n'],live=dict(timing,at=time.time())))
                exchange.send('heartbeat',None)
                continue
            usage=part.get('usage') or {}
            timing=part.pop('timings',{}) or {}
            if timing:
                task['timings']=timing
            if usage:
                # One request per task, so the final usage replaces the live estimate.
                for key in ('tokens','generated_tokens','cached_tokens','new_tokens'):
                    task.pop(key,None)
                account(task,usage,task.get('timings'))
            elif 'predicted_n' in timing:
                task.update(tokens=sum(timing.get(k,0) for k in ('cache_n','prompt_n','predicted_n')),
                            generated_tokens=timing['predicted_n'],cached_tokens=timing.get('cache_n',0),
                            new_tokens=timing.get('prompt_n',0)+timing['predicted_n'])
            if timing and time.monotonic()-last>1:
                save(dict(task,live=dict(timing,at=time.time())))
                last=time.monotonic()
            for choice in part.get('choices',[]):
                if project:
                    fragment=(choice.get('delta') or choice.get('message') or {}).get('content')
                    if isinstance(fragment,str):
                        handoff=(handoff+fragment)[:1601]
                if choice.get('finish_reason'):
                    finished=True
                    task['finish_reason']=choice['finish_reason']
            exchange.send('chunk',part)
    if not finished:
        raise RuntimeError('Incomplete model response')
    if project and task['finish_reason']=='stop' and not exchange.closed.is_set():
        memory.save_handoff(folder.parent,task,project,handoff)
    # Keep one slot briefly for a follow-up. Delegate calls release it immediately.
    hold_until=0 if task['finish_reason']=='tool_calls' else time.monotonic()+CFG.get('interactive_hold_seconds',15)
    task.update(status='passed',summary='IDE · '+task['finish_reason'])


class Server(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=False

    def __init__(self,number,key):
        self.key=key
        super().__init__(('127.0.0.1',number),Handler)

    def handle_error(self,request,client_address):
        # Never log client payloads, headers or URLs.
        pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def reply(self,status,data):
        body=json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def error(self,status,message):
        self.reply(status,{'error':dict(message=message,type='invalid_request_error' if status<500 else 'server_error',code=status)})

    def authorized(self):
        if self.headers.get('Origin') or self.headers.get('Host') not in (
                f'localhost:{self.server.server_port}',f'127.0.0.1:{self.server.server_port}'):
            self.error(403,'Local clients only')
            return False
        if not secrets.compare_digest(self.headers.get('Authorization','').encode(),b'Bearer '+self.server.key.encode()):
            self.error(401,'Invalid bearer token')
            return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        if self.path!='/v1/models':
            return self.error(404,'Unknown route')
        self.reply(200,dict(object='list',data=[dict(id=n,object='model',created=0,owned_by='lai') for n in models()]))

    def do_POST(self):
        if not self.authorized():
            return
        if self.path!='/v1/chat/completions':
            return self.error(404,'Unknown route')
        if pause.paused():
            return self.error(503,'LAI is paused by its owner; resume with lai.cmd resume')
        self.connection.settimeout(30)
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=8*1024**2 or self.headers.get('Transfer-Encoding'):
                return self.error(413,'Expected JSON with Content-Length up to 8 MiB')
            data=json.loads(self.rfile.read(size))
            body,effort=validate(data)
        except (ValueError,TypeError,RecursionError):
            return self.error(400,'Invalid model, messages, tools, reasoning effort or token limit')
        kilo=self.headers.get('X-LAI-Kilo')=='1'
        exchange=Exchange(body,kilo,self.headers.get('X-LAI-Handoff') if kilo else None)
        tag=self.headers.get('X-Session-Id') or self.headers.get('X-Kilo-Session-Id') or data.get('user')
        if not isinstance(tag,str) or not tag:
            tag=json.dumps(next((m for m in body['messages'] if m['role']=='user'),body['messages'][0]),sort_keys=True)
        session=hashlib.blake2s(tag.encode(),key=self.server.key.encode()[:32],digest_size=6).hexdigest()
        try:
            model=vision_model(body['model']) if image_count(body) else body['model']
            uid=store.enqueue('IDE '+session,'OpenAI-compatible chat completion','ide',model,1024,
                            exchange=exchange,pending=pending,provider=True,session=session,priority=11,workflow=None,
                            reasoning_effort=effort)
        except ValueError:
            return self.error(429,'LAI queue full')
        started=False
        complete=False
        deadline=time.monotonic()+CFG['timeout']+300
        try:
            while True:
                try:
                    kind,value=exchange.events.get(timeout=.25)
                except queue.Empty:
                    if select.select([self.connection],[],[],0)[0]:
                        return
                    if time.monotonic()>deadline:
                        kind,value='error',(504,'IDE request timed out')
                    else:
                        continue
                if kind=='error':
                    code,reason=value
                    if not started:
                        return self.error(code,reason)
                    self.wfile.write(b'data: '+json.dumps({'error':{'message':reason}}).encode()+b'\n\n')
                    return
                if kind=='done':
                    complete=True
                    if started:
                        self.wfile.write(b'data: [DONE]\n\n')
                    return
                if not body.get('stream'):
                    self.reply(200,value)
                    complete=True
                    return
                if not started:
                    self.send_response(200)
                    self.send_header('Content-Type','text/event-stream')
                    self.send_header('Cache-Control','no-store')
                    self.end_headers()
                    started=True
                if kind=='heartbeat':
                    self.wfile.write(b': processing prompt\n\n')
                else:
                    self.wfile.write(b'data: '+json.dumps(value).encode()+b'\n\n')
        finally:
            exchange.closed.set()
            pending.pop(uid,None)
            if not complete and store.folder(uid).exists():
                (store.folder(uid)/'cancel').touch(exist_ok=True)


@contextmanager
def serve(state):
    keyfile=state/'provider.key'
    if state!=ROOT/'state' or not keyfile.exists() or not port():
        yield None
        return
    key=keyfile.read_text('ascii').strip()
    if len(key)<32:
        raise ValueError('Invalid provider key')
    try:
        server=Server(port(),key)
    except OSError:
        # Keep the MCP queue usable even when another service occupies the port.
        yield None
        return
    with server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
