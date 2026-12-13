import json
import os
from pathlib import Path
import subprocess as sp
import time
import secrets
import logging

import httpx
import psutil

ROOT = Path(__file__).resolve().parent
S = ROOT / 'state'
S.mkdir(exist_ok=True)
CFG = json.loads((ROOT/'config.json').read_text(encoding='utf-8-sig'))
if (ROOT/'local.json').exists():
    CFG.update(json.loads((ROOT/'local.json').read_text(encoding='utf-8-sig')))

TUNING = ('slots','context','context_pool','max_context','queue_limit','default_model')


def tuning():
    return {key:CFG[key] for key in TUNING}


def validate_tuning(values):
    if set(values)!=set(TUNING) or values['default_model'] not in CFG['models']:
        raise ValueError('Unknown settings or model')
    for key,low,high in [('slots',1,8),('queue_limit',1,128),('context',1024,131072),
                         ('context_pool',1024,131072),('max_context',1024,131072)]:
        if type(values[key]) is not int or not low<=values[key]<=high:
            raise ValueError(f'{key} must be between {low} and {high}')
    if max([values['context'],*CFG.get('role_context',{}).values()])>values['max_context'] or values['max_context']>values['context_pool']:
        raise ValueError('Role and default contexts must fit the maximum, and the maximum must fit the pool.')
    if values['queue_limit']<values['slots']:
        raise ValueError('Queue limit must cover every slot.')
    return values


def project_root(project):
    return (ROOT / Path(os.path.expandvars(project['path'])).expanduser()).resolve()


def context_for(role, requested=None):
    value = CFG.get('role_context',{}).get(role,CFG['context']) if requested is None else requested
    maximum = min(CFG.get('context_pool',CFG['context']*CFG['slots']),CFG.get('max_context',CFG['context']))
    if type(value) is not int or not 1024 <= value <= maximum:
        raise ValueError(f'Context must be between 1024 and {maximum}')
    return value


API = f"http://127.0.0.1:{CFG['port']}"
HTTP = httpx.Client(trust_env=False, timeout=5)
logging.getLogger('httpx').setLevel(logging.WARNING)
KEY = secrets.token_urlsafe(32)


def hardware():
    mem = psutil.virtual_memory()
    data = dict(cpu=psutil.cpu_percent(), ram_used_mb=mem.used >> 20,
                ram_free_mb=mem.available >> 20, gpu_free_mb=0)
    try:
        values = sp.check_output(['nvidia-smi', '--query-gpu=memory.free,memory.used,utilization.gpu',
                                  '--format=csv,noheader,nounits'], timeout=5, text=True)
        data.update(zip(['gpu_free_mb','gpu_used_mb','gpu_percent'], map(int, values.splitlines()[0].split(','))))
    except (OSError, ValueError, sp.SubprocessError):
        pass
    return data


def comfy():
    try:
        return HTTP.get('http://127.0.0.1:8188/prompt', timeout=1).json()['exec_info']['queue_remaining']
    except Exception:
        return None


def allocation(name, profile, current=None):
    if profile == 'creative' or (profile == 'auto' and comfy() is not None):
        return 'cpu'
    if profile == 'mixed' and comfy():
        return 'cpu'
    required = CFG['models'][name]['gpu_mb'] + CFG['reserve_mb']
    if current == (name,'gpu'):
        required = CFG['reserve_mb']
    if hardware()['gpu_free_mb'] >= required:
        return 'gpu'
    if profile == 'development':
        raise RuntimeError('Insufficient free VRAM for development')
    return 'cpu'


class Engine:
    proc = None
    key = None

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        self.key = None

    def load(self, name, mode):
        if self.key == (name,mode) and self.proc.poll() is None:
            return
        self.stop()
        spec = CFG['models'][name]
        model = ROOT / 'models' / spec['file']
        if not model.is_file():
            raise RuntimeError('Model missing: '+model.name)
        size = sum(p.stat().st_size for p in model.parent.glob(model.name.split('-00001-of')[0]+'*'))
        if hardware()['ram_free_mb'] < (size >> 20) + 6144:
            raise RuntimeError('Free more RAM before loading model')
        exe = next((ROOT/'runtime/bin').rglob('llama-server.exe')).resolve()
        pool = CFG.get('context_pool',CFG['slots']*CFG['context'])
        args = [exe, '-m', model, '--host','127.0.0.1','--port',CFG['port'],
                '-t',CFG['threads'],'-np',CFG['slots'],'-c',pool,
                '--kv-unified','--kv-unified-per-slot',min(pool,CFG.get('max_context',CFG['context'])),
                '--no-context-shift','--fit-target',CFG['reserve_mb'],
                '-ngl', spec.get('layers',99) if mode=='gpu' else 0,
                '-ctk',CFG['kv'],'-ctv',CFG['kv'],'-fa','on','--jinja','--metrics',
                '--offline','--no-webui']
        if mode=='cpu':
            args += ['--device','none','--no-kv-offload']
        elif spec.get('moe'):
            args += ['--cpu-moe'] if 'cpu_layers' not in spec else ['--n-cpu-moe',spec['cpu_layers']]
        import socket
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',CFG['port']))
        env = {k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','TEMP','TMP','PATH','WINDIR','USERPROFILE')}
        env['LLAMA_API_KEY'] = KEY
        with (S/'server.log').open('wb') as log:
            self.proc = sp.Popen(list(map(str,args)),cwd=ROOT,stdout=log,stderr=log,stdin=sp.DEVNULL,env=env)
        for _ in range(600):
            if self.proc.poll() is not None:
                break
            try:
                if HTTP.get(API+'/health',timeout=1).is_success:
                    self.key = (name,mode)
                    return
            except httpx.HTTPError:
                pass
            time.sleep(.5)
        self.stop()
        raise RuntimeError('Server startup failed. Inspect state/server.log locally')


def infer(messages, limit, timeout):
    response = HTTP.post(API+'/v1/chat/completions',json=dict(
        messages=messages, temperature=0, seed=42, max_tokens=limit, cache_prompt=True,
        chat_template_kwargs={'enable_thinking':False}, response_format={'type':'json_object'}),
        headers={'Authorization':'Bearer '+KEY},timeout=timeout)
    response.raise_for_status()
    data = response.json()
    return data['choices'][0]['message']['content'],data['usage'],data.get('timings',{})
