"""Turn one real ComfyUI job into a registered LAI workflow with a proposed parameter map.

Run your own pipeline once against ComfyUI, then capture that job from ComfyUI's history (newest by default),
or from a saved /prompt request body. Review the proposal before registering it. Only the listed inputs
become model-settable. Every other node and value stays fixed.
"""
import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

import httpx

from common import SECRET
from engine import CFG, ROOT

URL='http://127.0.0.1:8188'
SAMPLERS=('KSampler','KSamplerAdvanced','SamplerCustom','SamplerCustomAdvanced')


def from_history(prompt_id=None,url=URL):
    client=httpx.Client(trust_env=False,timeout=10)
    path='/history/'+prompt_id if prompt_id else '/history?max_items=1'
    history=client.get(url+path).raise_for_status().json()
    if not history:
        raise ValueError('ComfyUI history is empty. Run the pipeline once first.')
    entry=history[prompt_id] if prompt_id else max(history.values(),key=lambda e:e['prompt'][0])
    return entry['prompt'][2]


def from_file(path):
    body=json.loads(Path(path).read_text('utf8'))
    return body.get('prompt',body) if isinstance(body,dict) else body


def slug(text):
    return re.sub(r'[^a-z0-9]+','_',str(text).lower()).strip('_')[:40] or 'node'


def link(value):
    return isinstance(value,list) and len(value)==2 and isinstance(value[0],str)


def prompt_roles(graph):
    """Which text-encode nodes feed a sampler's positive or negative input."""
    roles={}
    for node in graph.values():
        if node.get('class_type') in SAMPLERS:
            for role in ('positive','negative'):
                source=node['inputs'].get(role)
                seen=set()
                # Follow conditioning through combiners until a text encoder is reached.
                while link(source) and source[0] not in seen:
                    seen.add(source[0])
                    upstream=graph.get(source[0],{})
                    if 'text' in upstream.get('inputs',{}) and not link(upstream['inputs']['text']):
                        roles.setdefault(source[0],role)
                        break
                    source=next((v for v in upstream.get('inputs',{}).values() if link(v)),None)
    return roles


def propose(graph):
    """A parameter map for the common sampling inputs. Names are unique and stable for the same graph."""
    if not isinstance(graph,dict) or not all(isinstance(n,dict) and 'class_type' in n for n in graph.values()):
        raise ValueError('Expected an API-format ComfyUI graph')
    if SECRET.search(json.dumps(graph)):
        raise ValueError('The graph contains something that looks like a secret. Remove it first.')
    params={}
    roles=prompt_roles(graph)
    def add(name,slot):
        if slot is None:
            return
        base,n=name,2
        while name in params:
            name=f'{base}_{n}'
            n+=1
        params[name]=slot
    for node_id,node in sorted(graph.items(),key=lambda kv:(len(kv[0]),kv[0])):
        kind=node['class_type']
        inputs=node.get('inputs',{})
        title=slug(node.get('_meta',{}).get('title',kind))
        def slot(field,inputs=inputs,node_id=node_id,**spec):
            if field in inputs and not link(inputs[field]):
                return dict(node=node_id,input=field,**spec)
        if kind in ('LoadImage','LoadImageMask'):
            image=slot('image',required=True)
            if image:
                role='mask' if 'mask' in kind.lower() or 'mask' in title else 'init' if 'init' in title else 'image'
                add(role,dict(image,type=role))
        elif 'text' in inputs and node_id in roles:
            add('prompt' if roles[node_id]=='positive' else 'negative',
                slot('text',type='str',max_length=2000))
        elif kind in SAMPLERS:
            for field,name,spec in (('seed','seed',dict(type='int',min=0,max=2**53-1)),
                                    ('noise_seed','seed',dict(type='int',min=0,max=2**53-1)),
                                    ('denoise','denoise',dict(type='float',min=0.0,max=1.0)),
                                    ('steps','steps',dict(type='int',min=1,max=150)),
                                    ('cfg','cfg',dict(type='float',min=0.0,max=30.0))):
                found=slot(field,**spec)
                if found:
                    add(name,found)
        elif kind.startswith('LoraLoader'):
            lora=slug(Path(str(inputs.get('lora_name','lora'))).stem)
            for field in ('strength_model','strength_clip'):
                found=slot(field,type='float',min=-2.0,max=2.0)
                if found:
                    add(f'lora_{lora}_{field.split("_")[1]}',found)
    return dict(graph=graph,parameters=params)


def register(project,name,spec,root=ROOT):
    """Add the workflow to local.json after a timestamped backup. Refuse to overwrite an existing workflow."""
    path=root/'local.json'
    local=json.loads(path.read_text('utf-8-sig')) if path.exists() else {}
    workflows=local.setdefault('projects',{}).setdefault(project,{}).setdefault('workflows',{})
    if name in workflows:
        raise ValueError(f'Workflow {name} already exists in local.json for {project}')
    if path.exists():
        shutil.copyfile(path,path.with_name(f'local.json.bak-{time.strftime("%Y%m%d-%H%M%S")}'))
    workflows[name]=spec
    path.write_text(json.dumps(local,indent=2,ensure_ascii=False)+'\n',encoding='utf8')
    return path


def main(argv):
    parser=argparse.ArgumentParser(prog='lai.cmd capture-workflow',description=__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)
    source=parser.add_mutually_exclusive_group()
    source.add_argument('--prompt-id',help='ComfyUI history prompt ID. Default: the newest job.')
    source.add_argument('--file',help='Saved /prompt request body or API-format graph')
    parser.add_argument('--register',nargs=2,metavar=('PROJECT','NAME'),help='Add to local.json (backed up first)')
    args=parser.parse_args(argv)
    if args.register and args.register[0] not in CFG['projects']:
        parser.error(f'Register the project {args.register[0]} in local.json first')
    graph=from_file(args.file) if args.file else from_history(args.prompt_id)
    spec=propose(graph)
    print(json.dumps(spec['parameters'],indent=2))
    print(f"{len(spec['parameters'])} parameters over {len(graph)} nodes. Every other value stays fixed.",file=sys.stderr)
    if args.register:
        path=register(*args.register,spec)
        print(f'Registered {args.register[1]} for {args.register[0]} in {path}. Review it before use. '
              'LAI picks up local.json changes without a restart.',file=sys.stderr)
    return 0
