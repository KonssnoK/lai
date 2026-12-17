import json
import os
from pathlib import Path
import subprocess as sp
import time
import secrets
import logging
import socket

import httpx
import psutil

ROOT = Path(__file__).resolve().parent
S = ROOT / 'state'
S.mkdir(exist_ok=True)
def merge(base, overrides):
    result=base.copy()
    for key,value in overrides.items():
        if isinstance(value,dict) and isinstance(result.get(key),dict):
            value=merge(result[key],value)
        result[key]=value
    return result


def load_config():
    base=json.loads((ROOT/'config.json').read_text(encoding='utf-8-sig'))
    path=ROOT/'local.json'
    if path.exists():
        local=json.loads(path.read_text(encoding='utf-8-sig'))
        base=merge(base,local)
    return base


def revision():
    return tuple(p.stat().st_mtime_ns if p.exists() else None
                 for p in (ROOT/'config.json',ROOT/'local.json'))


_revision=revision()
CFG=load_config()


# Keys a running worker or MCP server picks up from config.json and local.json without a restart.
RELOADED = dict(projects={},models={},roles={},role_aliases={},writers=[],role_steps={},role_context={},gpu_locks=[],
                max_steps=12,max_tokens=65536,timeout=480,threads=12,kv='q8_0',reserve_mb=2048,
                interactive_hold_seconds=15,tools={},memory_days=30)


def refresh_catalog():
    global _revision
    current=revision()
    if current==_revision:
        return False
    try:
        cfg=load_config()
        if not all(isinstance(cfg.get(k),dict) for k in ('models','projects','roles')):
            return False
        if any(not isinstance(p,dict) or 'path' not in p for p in cfg['projects'].values()):
            return False
        if any(not isinstance(m,dict) or 'file' not in m for m in cfg['models'].values()):
            return False
        if not all(valid_role(v) for v in cfg['roles'].values()) or not isinstance(cfg.get('writers',[]),list):
            return False
        aliases=cfg.get('role_aliases',{})
        if not isinstance(aliases,dict) or any(v not in cfg['roles'] for v in aliases.values()):
            return False
        contexts=[*cfg.get('role_context',{}).values(),*(v.get('context') for v in cfg['roles'].values() if isinstance(v,dict))]
        if any(v is not None and (type(v) is not int or v>CFG['max_context']) for v in contexts):
            return False
    except (OSError,ValueError,TypeError,AttributeError):
        return False
    # Server-wide tuning (slots, context sizes, ports) changes only through dashboard settings or a restart.
    for key,default in RELOADED.items():
        CFG[key]=cfg.get(key,default)
    _revision=current
    return True

TUNING = ('slots','context','context_pool','max_context','queue_limit','default_model')


def valid_role(spec):
    """A role is a prompt string (older configs) or {prompt, edits, context, steps, workflows}."""
    if isinstance(spec,str):
        return True
    return (isinstance(spec,dict) and isinstance(spec.get('prompt'),str) and not set(spec)-{'prompt','edits','context','steps','workflows'}
            and all(type(spec.get(k,False)) is bool for k in ('edits','workflows')))


def role_spec(name, project=None):
    """Resolve a role or one of its aliases. Older writers, role_context and role_steps keys still apply.
    A project's role_context and role_steps may use either the alias or the role name."""
    canonical = CFG.get('role_aliases',{}).get(name,name)
    if not isinstance(name,str) or canonical not in CFG['roles']:
        raise ValueError('Unknown role. Choose one of: '+', '.join([*CFG['roles'],*CFG.get('role_aliases',{})]))
    spec = CFG['roles'][canonical]
    spec = dict(prompt=spec) if isinstance(spec,str) else dict(spec)
    spec.setdefault('edits', canonical in (CFG.get('writers') or ['developer']))
    spec.setdefault('workflows', canonical=='creative')
    project = project or {}
    # Precedence: the project's setting, then the role table, then older global keys.
    for key,legacy in (('context','role_context'),('steps','role_steps')):
        scoped = project.get(legacy,{})
        override = next((scoped[n] for n in (name,canonical) if n in scoped),None)
        if override is not None:
            spec[key] = override
        elif key not in spec:
            spec[key] = CFG.get(legacy,{}).get(name, CFG.get(legacy,{}).get(canonical))
    spec.setdefault('steps', None)
    # 0 means no step cap: the time and token budgets and loop detection end the job instead.
    spec['steps'] = 0 if spec['steps']==0 else spec['steps'] or CFG['max_steps']
    return dict(spec, name=canonical)


def role_contexts():
    """Default context per role, for limits and the dashboard."""
    return {name:role_spec(name).get('context') or CFG['context'] for name in CFG['roles']}


def tuning():
    return {key:CFG[key] for key in TUNING}


def validate_tuning(values):
    if set(values)!=set(TUNING) or values['default_model'] not in CFG['models']:
        raise ValueError('Unknown settings or model')
    for key,low,high in [('slots',1,8),('queue_limit',1,128),('context',1024,131072),
                         ('context_pool',1024,131072),('max_context',1024,131072)]:
        if type(values[key]) is not int or not low<=values[key]<=high:
            raise ValueError(f'{key} must be between {low} and {high}')
    if max([values['context'],*(c for c in role_contexts().values() if c)])>values['max_context'] or values['max_context']>values['context_pool']:
        raise ValueError('Role and default contexts must fit the maximum, and the maximum must fit the pool.')
    if values['queue_limit']<values['slots']:
        raise ValueError('Queue limit must cover every slot.')
    return values


def project_root(project):
    return (ROOT / Path(os.path.expandvars(project['path'])).expanduser()).resolve()


# Each retained image view costs up to 2048 model tokens plus its caption. Agents keep at most six frames.
VIEW_TOKENS = 2600


def vision_context(role, images, requested=None, project=None):
    """Default context for a vision job: room for two views per image input, capped at six frames."""
    if requested is not None or not images:
        return context_for(role, requested, project)
    needed = 6144 + VIEW_TOKENS*min(6, 2*images)
    base = default_context(role, project)
    cap = min(CFG.get('context_pool',CFG['context']*CFG['slots']),CFG.get('max_context',CFG['context']))
    return context_for(role, min(cap, max(base, -(-needed//4096)*4096)), project)


def default_context(role, project=None):
    """Internal task kinds (prompt, ide) are not roles and use the global default."""
    try:
        return role_spec(role, project).get('context') or CFG['context']
    except ValueError:
        return CFG.get('role_context',{}).get(role,CFG['context'])


def context_for(role, requested=None, project=None):
    value = default_context(role, project) if requested is None else requested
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
        data.update(zip(['gpu_free_mb','gpu_used_mb','gpu_percent'], map(int, values.splitlines()[0].split(',')), strict=True))
    except (OSError, ValueError, sp.SubprocessError):
        pass
    return data


def comfy():
    try:
        return HTTP.get('http://127.0.0.1:8188/prompt', timeout=1).json()['exec_info']['queue_remaining']
    except Exception:
        return None


def training_busy():
    return any(project_root({'path':path}).exists() for path in CFG.get('gpu_locks',[]))


def free_gpu():
    """Ask an idle ComfyUI to unload its models so its VRAM is free for LAI. Refuses while ComfyUI has queued or
    running prompts or a training run holds the GPU lock; it never stops ComfyUI or touches its queue."""
    before=hardware().get('gpu_free_mb',0)
    if training_busy():
        return dict(freed=False,reason='A training run holds the GPU lock',gpu_free_mb=before)
    try:
        jobs=HTTP.get('http://127.0.0.1:8188/queue',timeout=2).raise_for_status().json()
    except (httpx.HTTPError,ValueError):
        return dict(freed=False,reason='ComfyUI is not reachable',gpu_free_mb=before)
    if jobs.get('queue_running') or jobs.get('queue_pending'):
        return dict(freed=False,reason='ComfyUI is busy: its models stay loaded',gpu_free_mb=before)
    try:
        HTTP.post('http://127.0.0.1:8188/free',json=dict(unload_models=True,free_memory=True),timeout=10).raise_for_status()
    except httpx.HTTPError as error:
        return dict(freed=False,reason='ComfyUI refused: '+type(error).__name__,gpu_free_mb=before)
    after=before
    for _ in range(20):  # ComfyUI unloads after it answers
        time.sleep(.5)
        after=hardware().get('gpu_free_mb',0)
        if after>before+512:
            break
    return dict(freed=True,gpu_free_mb_before=before,gpu_free_mb=after)


def device_choice(name, profile, current=None):
    if profile=='creative':
        return 'cpu','Creative profile'
    if training_busy():
        return 'cpu','GPU training lock'
    queue=comfy()
    if queue:
        return 'cpu','ComfyUI busy'
    if profile=='auto' and queue is not None:
        return 'cpu','Auto reserves GPU for ComfyUI'
    free=hardware()['gpu_free_mb']
    if queue is not None:
        try:
            jobs=HTTP.get('http://127.0.0.1:8188/queue',timeout=2).raise_for_status().json()
            stats=HTTP.get('http://127.0.0.1:8188/system_stats',timeout=2).raise_for_status().json()
            if jobs['queue_running'] or jobs['queue_pending']:
                return 'cpu','ComfyUI queued or running'
            device=stats['devices'][0]
            free=min(free,int(device['vram_free'])>>20)
        except (httpx.HTTPError,ValueError,KeyError,TypeError,IndexError):
            return 'cpu','ComfyUI telemetry unavailable'
    required = CFG['models'][name]['gpu_mb'] + CFG['reserve_mb']
    if current == (name,'gpu'):
        required = CFG['reserve_mb']
    if free>=required:
        return 'gpu',f'{free} MiB VRAM free'
    # llama-server runs with --fit-target reserve_mb and keeps fewer layers on the GPU when the card is tighter, so a
    # shortfall within half the reserve still loads on the GPU, far faster than the CPU.
    slack=CFG['reserve_mb']//2
    if current!=(name,'gpu') and free>=required-slack:
        return 'gpu',f'{free} MiB VRAM free, {required-free} MiB short of {required}: within the {slack} MiB tolerance'
    return 'cpu',f'{free} MiB VRAM free, need {required}'


def allocation(name, profile, current=None):
    device,reason=device_choice(name,profile,current)
    if profile=='development' and device!='gpu':
        raise RuntimeError('GPU unavailable: '+reason)
    return device


class Shortage(RuntimeError):
    """Not enough free memory to load a model right now: the task waits and tries again, it does not fail."""


MEMORY_WAIT=7200  # seconds a task waits for memory at load before LAI escalates it


class Engine:
    proc = None
    key = None
    suspended = False

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        self.key = None
        self.suspended = False

    def hold(self, paused):
        """Suspend llama-server while the owner pauses LAI (no CPU at all), resume it afterwards."""
        if paused==self.suspended or not self.proc or self.proc.poll() is not None:
            return
        process=psutil.Process(self.proc.pid)
        process.suspend() if paused else process.resume()
        self.suspended=paused

    def load(self, name, mode):
        if self.key == (name,mode) and self.proc.poll() is None:
            return
        self.stop()
        spec = CFG['models'][name]
        model = ROOT / 'models' / spec['file']
        if not model.is_file():
            raise RuntimeError('Model missing: '+model.name)
        projector=ROOT/'models'/spec['mmproj'] if spec.get('mmproj') else None
        if projector and not projector.is_file():
            raise RuntimeError('Vision projector missing')
        size = sum(p.stat().st_size for p in model.parent.glob(model.name.split('-00001-of')[0]+'*'))
        if projector:
            size+=projector.stat().st_size
        adapter=ROOT/'models'/spec['lora'] if spec.get('lora') else None
        if adapter:
            if not adapter.is_file():
                raise RuntimeError('LoRA adapter missing')
            size+=adapter.stat().st_size
        need=(size >> 20) + 6144
        free=hardware()['ram_free_mb']
        if free < need:
            raise Shortage(f'Free more RAM before loading model: {free} MiB RAM free, need {need}')
        exe = next((ROOT/'runtime/bin').rglob('llama-server.exe'),None)
        if exe is None:
            raise RuntimeError('llama-server.exe missing. Run install.py engine first')
        exe = exe.resolve()
        pool = CFG.get('context_pool',CFG['slots']*CFG['context'])
        args = [exe, '-m', model, '--host','127.0.0.1','--port',CFG['port'],
                '-t',CFG['threads'],'-np',CFG['slots'],'-c',pool,
                '--kv-unified','--kv-unified-per-slot',min(pool,CFG.get('max_context',CFG['context'])),
                '--no-context-shift','--fit-target',CFG['reserve_mb'],
                '-ngl', spec.get('layers',99) if mode=='gpu' else 0,
                '-ctk',CFG['kv'],'-ctv',CFG['kv'],'-fa','on','--jinja','--metrics',
                '--offline','--no-webui']
        if adapter:
            args+=['--lora',adapter]
        if projector:
            args+=['--mmproj',projector,'--image-max-tokens',2048]
            if mode=='cpu':
                args+=['--no-mmproj-offload']
        if mode=='cpu':
            args += ['--device','none','--no-kv-offload']
        elif spec.get('moe'):
            args += ['--cpu-moe'] if 'cpu_layers' not in spec else ['--n-cpu-moe',spec['cpu_layers']]
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',CFG['port']))
        env = {k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','TEMP','TMP','PATH','WINDIR','USERPROFILE')}
        env['LLAMA_API_KEY'] = KEY
        with (S/'server.log').open('wb') as log:
            self.proc = sp.Popen(list(map(str,args)),cwd=ROOT,stdout=log,stderr=log,stdin=sp.DEVNULL,env=env)
        deadline=time.monotonic()+300
        while time.monotonic()<deadline:
            if self.proc.poll() is not None:
                break
            try:
                if HTTP.get(API+'/health',timeout=.25).is_success:
                    self.key = (name,mode)
                    return
            except httpx.HTTPError:
                pass
            time.sleep(.1)
        self.stop()
        raise RuntimeError('Server startup failed. Inspect state/server.log locally')


def efforts(model):
    filename=CFG['models'][model]['file']
    if filename.startswith('Qwen4-35B-A3B-'):
        return ['off','low','high','xhigh']
    if filename.startswith('Qwen3.8-27B-'):
        return ['off','low','medium','xhigh']
    if filename.startswith('Qwen3.5-4B-'):
        return ['off','on']
    return ['off']


def prompt_timing(progress):
    """Convert llama.cpp prefill counters to the same units as decode timings."""
    cache=progress.get('cache',0)
    processed=max(0,progress['processed']-cache)
    elapsed=progress.get('time_ms',0)
    timing=dict(prompt_n=processed,cache_n=cache,predicted_n=0,prompt_total=progress['total'])
    if elapsed>0 and processed:
        timing['prompt_per_second']=1000*processed/elapsed
    return timing


def stream_reply(request,timeout,progress,preview=None):
    deadline=time.monotonic()+timeout
    content=[]
    usage=None
    finish=None
    timing={}
    next_update=0
    with HTTP.stream('POST',API+'/v1/chat/completions',
                     json=dict(request,stream=True,return_progress=True,timings_per_token=True,stream_options={'include_usage':True}),
                     headers={'Authorization':'Bearer '+KEY},timeout=timeout) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            now=time.monotonic()
            if now>=deadline:
                raise TimeoutError()
            if not line.startswith('data:'):
                continue
            payload=line[5:].strip()
            if payload=='[DONE]':
                break
            part=json.loads(payload)
            if 'error' in part:
                raise RuntimeError('Model generation failed')
            if part.get('prompt_progress'):
                progress(prompt_timing(part['prompt_progress']))
                continue
            if part.get('choices'):
                choice=part['choices'][0]
                content.append(choice.get('delta',{}).get('content') or '')
                finish=choice.get('finish_reason') or finish
            usage=part.get('usage') or usage
            timing=part.get('timings') or timing
            if now>=next_update and 'predicted_n' in timing:
                progress(timing)
                if preview:
                    preview(''.join(content))
                next_update=now+1
    if not usage or not finish:
        raise RuntimeError('Incomplete model response')
    return dict(choices=[dict(message=dict(content=''.join(content)),finish_reason=finish)],
                usage=usage,timings=timing)


SLEEP_GRACE=300  # seconds a timeout may fire late before LAI assumes the computer slept


def infer(messages, limit, timeout, reasoning_effort='off', progress=None, *, plain=False,preview=None):
    """Ask the loaded model. While the owner pauses LAI this waits; a request the pause interrupted is sent again."""
    import pause
    pause.hold()
    before=pause.total()
    started=time.time()
    try:
        return request_model(messages,limit,timeout,reasoning_effort,progress,plain=plain,preview=preview)
    except (httpx.HTTPError,TimeoutError):
        # A timeout that fires far past its limit means the clock jumped: the computer slept. Like a pause, that is
        # no fault of the request, so it is sent again once instead of failing the task.
        slept=time.time()-started>timeout+SLEEP_GRACE
        if pause.total()==before and not pause.paused() and not slept:
            raise
    pause.hold()
    return request_model(messages,limit,timeout,reasoning_effort,progress,plain=plain,preview=preview)


def request_model(messages, limit, timeout, reasoning_effort='off', progress=None, *, plain=False,preview=None):
    template={'enable_thinking':reasoning_effort!='off'}
    if reasoning_effort not in ('off','on'):
        template['reasoning_effort']=reasoning_effort
    request=dict(
        messages=messages, temperature=0, seed=42, max_tokens=limit, cache_prompt=True,
        chat_template_kwargs=template,
        **({} if plain else {'response_format':{'type':'json_object'}}))
    if progress:
        data=stream_reply(request,timeout,progress,preview)
    else:
        response=HTTP.post(API+'/v1/chat/completions',json=request,
                           headers={'Authorization':'Bearer '+KEY},timeout=timeout)
        data=response.raise_for_status().json()
    timing=data.get('timings',{})
    if plain:
        timing['finish_reason']=data['choices'][0].get('finish_reason')
    choice=data['choices'][0]
    content=choice['message'].get('content')
    if reasoning_effort!='off' and (not content or '<think>' in content or '</think>' in content):
        raise RuntimeError('No separate final answer. Reduce reasoning effort or increase context.')
    return content,data['usage'],timing
