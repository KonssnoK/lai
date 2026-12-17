"""Host-side LoRA training for a script job step (an owner-approved exception to the Docker sandbox).

A project lists it in local.json under host_commands, with machine paths that stay out of the repository:

    "host_commands": {"train_lora": {"kind": "sdxl_lora", "python": ".../.venv/python.exe",
        "script": ".../sd-scripts/sdxl_train_network.py", "data_root": "training/lora/characters",
        "checkpoints": "D:/.../models/checkpoints", "output_dir": "D:/.../models/loras/characters",
        "gpu_lock": "D:/.../.gpu_train.lock", "timeout": 21600}}

The job's first argument names a JSON config among the job's files:
    {"output_name": "hero_face_v1", "train_data_dir": "training/lora/characters/hero_face_v1/lora_v1/train",
     "pretrained_model": "waiIllustriousSDXL_v170.safetensors", "args": {"network_dim": 16, "cache_latents": true, ...}}

Only allowlisted sd-scripts flags with plain values are passed; every path is fixed here or checked against the
configured roots. Training waits until ComfyUI's queue is empty and no other training holds the GPU lock, then
holds the lock until it ends. An existing LoRA of the same name is never overwritten.
"""
import json
import os
from pathlib import Path
import re
import subprocess as sp
import time

from engine import comfy, project_root

FLAGS={  # sd-scripts options a config may set, by value kind
    'network_dim':'int','network_alpha':'num','network_dropout':'num','network_train_unet_only':'bool',
    'resolution':'reso','enable_bucket':'bool','min_bucket_reso':'int','max_bucket_reso':'int','bucket_no_upscale':'bool',
    'train_batch_size':'int','max_train_epochs':'int','max_train_steps':'int','save_every_n_epochs':'int',
    'save_every_n_steps':'int','gradient_accumulation_steps':'int','learning_rate':'num','unet_lr':'num',
    'text_encoder_lr':'num','lr_scheduler':'word','lr_scheduler_num_cycles':'int','lr_warmup_steps':'int',
    'optimizer_type':'word','mixed_precision':'word','save_precision':'word','caption_extension':'ext',
    'shuffle_caption':'bool','keep_tokens':'int','cache_latents':'bool','cache_latents_to_disk':'bool',
    'gradient_checkpointing':'bool','sdpa':'bool','xformers':'bool','noise_offset':'num','min_snr_gamma':'num',
    'seed':'int','max_data_loader_n_workers':'int','persistent_data_loader_workers':'bool','flip_aug':'bool',
    'color_aug':'bool','random_crop':'bool','clip_skip':'int','max_token_length':'int',
}
VALUE={'int':r'\d{1,7}','num':r'\d{1,6}(\.\d{1,8})?(e-?\d{1,2})?','word':r'[A-Za-z0-9_]{1,40}','ext':r'\.[a-z]{1,8}',
       'reso':r'\d{3,4}(,\d{3,4})?'}
NAME=re.compile(r'[A-Za-z0-9_-]{1,64}')
POLL=5.0
# sd-scripts' tqdm bar: "steps:  61%|██████    | 927/1525 [15:19<09:53,  1.01it/s, avr_loss=0.0571]"
STEPS=re.compile(r'steps:\s*\d+%\|[^|]*\|\s*(\d+)/(\d+)\s*\[([^<\]]*)<([^,\]]*)(?:,[^\]]*?avr_loss=([\d.]+))?')


def spec_of(project,command):
    spec=(project.get('host_commands') or {}).get(command)
    if not isinstance(spec,dict) or spec.get('kind')!='sdxl_lora':
        raise ValueError(f'{command} is not a host training command of this project')
    for key in ('python','script','data_root','checkpoints','output_dir','gpu_lock'):
        if not isinstance(spec.get(key),str) or not spec[key]:
            raise ValueError(f'host_commands.{command}.{key} is missing in local.json')
    return spec


def inside(path,root):
    path,root=Path(path).resolve(),Path(root).resolve()
    return path==root or root in path.parents


def build(project,spec,config):
    """The full command line for a config, or ValueError saying what is not allowed."""
    if not isinstance(config,dict) or set(config)-{'output_name','train_data_dir','pretrained_model','args'}:
        raise ValueError('The config must be {"output_name", "train_data_dir", "pretrained_model", "args": {...}}')
    name=config.get('output_name')
    if not isinstance(name,str) or not NAME.fullmatch(name):
        raise ValueError('output_name must be 1 to 64 letters, digits, _ or -')
    out=Path(spec['output_dir'])
    if any(out.glob(name+'.safetensors')) or any(out.glob(name+'-*.safetensors')):
        raise ValueError(f'{name} already exists in {out.name}: choose a new output_name (nothing is overwritten)')
    repo=project_root(project)
    data=config.get('train_data_dir')
    if not isinstance(data,str) or data.startswith(('/','\\')) or ':' in data or '..' in data.replace('\\','/').split('/'):
        raise ValueError('train_data_dir must be a relative path in the repository')
    data_path=(repo/data).resolve()
    if not inside(data_path,repo/spec['data_root']) or not data_path.is_dir():
        raise ValueError(f'train_data_dir must be an existing folder under {spec["data_root"]}')
    model=config.get('pretrained_model')
    if not isinstance(model,str) or not re.fullmatch(r'[\w.-]{1,120}\.safetensors',model) or not (Path(spec['checkpoints'])/model).is_file():
        raise ValueError(f'pretrained_model must be a .safetensors file name in {Path(spec["checkpoints"]).name}')
    args=config.get('args') or {}
    if not isinstance(args,dict):
        raise ValueError('args must be an object mapping sd-scripts flags (without --) to values, e.g. {"network_dim": 16}')
    line=[]
    for flag,value in args.items():
        kind=FLAGS.get(flag)
        if not kind:
            hint=' (LAI adds --network_module networks.lora itself)' if flag=='network_module' else ''
            raise ValueError(f'--{flag} is not allowed{hint}. Allowed: '+', '.join(sorted(FLAGS)))
        if kind=='bool':
            if value is not True and value is not False:
                raise ValueError(f'--{flag} takes true or false')
            if value:
                line.append('--'+flag)
            continue
        text=str(value)
        if isinstance(value,bool) or not re.fullmatch(VALUE[kind],text):
            raise ValueError(f'--{flag} has an invalid value: {text[:40]}')
        line+=['--'+flag,text]
    precision=str(args.get('mixed_precision','bf16'))
    launch=(['-m','accelerate.commands.launch','--num_cpu_threads_per_process','4','--mixed_precision',precision]
            if spec.get('launch',True) else [])
    return [spec['python'],*launch,spec['script'],'--pretrained_model_name_or_path',str(Path(spec['checkpoints'])/model),
            '--train_data_dir',str(data_path),'--output_dir',str(out),'--output_name',name,
            '--network_module','networks.lora',*line]


def gpu_free(spec):
    """True when ComfyUI's queue is empty (or ComfyUI is down) and no training holds the GPU lock."""
    return not Path(spec['gpu_lock']).exists() and not comfy()


def steps_from(log_path):
    """The training's last reported step from the end of its log: (done, total, detail) or None."""
    try:
        with log_path.open('rb') as f:
            f.seek(max(0,f.seek(0,2)-4096))
            tail=f.read().decode('utf8',errors='replace')
    except OSError:
        return None
    found=STEPS.findall(tail)
    if not found:
        return None
    done,total,elapsed,left,loss=found[-1]
    if not 0<int(total):
        return None
    detail=f'step {done}/{total}, {elapsed.strip()} elapsed, {left.strip()} left'+(f', loss {loss}' if loss else '')
    return min(int(done),int(total)),int(total),detail


def run(task,folder,project,command,root,cancel,progress=None):
    """Train. root is the job's worktree, holding the config. Returns the step's output dict."""
    spec=spec_of(project,command)
    args=task.get('args') or []
    if not args or not isinstance(args[0],str):
        raise ValueError(f'{command} needs the config path as its first argument')
    config_path=(root/args[0]).resolve()
    if not inside(config_path,root) or not config_path.is_file():
        raise ValueError(f'Config {args[0]} not found among the job\'s files')
    line=build(project,spec,json.loads(config_path.read_text('utf8')))
    limit=float(spec.get('timeout',21600))
    started=time.time()
    while not gpu_free(spec):
        cancel()
        if time.time()-started>limit:
            raise TimeoutError('ComfyUI or another training kept the GPU busy')
        if progress:
            progress(0,1,'waiting for ComfyUI to go idle and the GPU lock to be free')
        time.sleep(POLL)
    lock=Path(spec['gpu_lock'])
    try:
        with lock.open('x',encoding='utf8') as f:
            json.dump(dict(owner='LAI',task=task['id'],started=time.time()),f)
    except FileExistsError:
        raise RuntimeError('Another training took the GPU lock first; queue the job again') from None
    log_path=folder/'train.log'
    begun=time.time()
    try:
        with log_path.open('wb') as log:
            env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','TEMP','TMP','PATH','WINDIR','USERPROFILE',
                                                                     'LOCALAPPDATA','APPDATA','HOMEDRIVE','HOMEPATH')}
            env.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8')  # sd-scripts prints non-ASCII; a cp1252 log pipe crashes it
            proc=sp.Popen(line,cwd=Path(spec['script']).parent,stdout=log,stderr=sp.STDOUT,stdin=sp.DEVNULL,env=env)
            try:
                if progress:
                    progress(0,1,'training started')
                while (code:=proc.poll()) is None:
                    cancel()
                    if progress and (step:=steps_from(log_path)):
                        progress(*step)
                    if time.time()-begun>limit:
                        raise TimeoutError(f'Training ran over {limit:.0f} s')
                    time.sleep(POLL)
            except BaseException:
                proc.kill()
                proc.wait()
                raise
    finally:
        try:
            if json.loads(lock.read_text('utf8')).get('task')==task['id']:
                lock.unlink()
        except (OSError,ValueError):
            pass
    tail=log_path.read_text('utf8',errors='replace')[-2000:]
    name=line[line.index('--output_name')+1]
    saved=sorted(p.name for p in Path(spec['output_dir']).glob(name+'*.safetensors') if p.stat().st_mtime>=begun-1)
    result=folder/f'train-{command}'
    result.mkdir(exist_ok=True)
    (result/'result.json').write_text(json.dumps(dict(exit=code,saved=saved,output_dir=spec['output_dir'],
                                                      seconds=round(time.time()-begun),log=str(log_path)),indent=1),encoding='utf8')
    return dict(exit=code,output=f'Training exited {code}; saved: {", ".join(saved) or "nothing"}\n'+tail,images=[],
                result=(result/'result.json').relative_to(folder).as_posix())
