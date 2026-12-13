"""Run operator-approved API-format graphs. No model-supplied nodes or paths."""
import re
import json
from pathlib import Path
import time
import uuid
import zlib
from copy import deepcopy
import math
import assets
from agent import SECRET
from engine import training_busy

from engine import CFG, HTTP

URL = 'http://127.0.0.1:8188'


def png_size(blob):
    if not blob.startswith(b'\x89PNG\r\n\x1a\n'):
        raise RuntimeError('Expected PNG')
    offset = 8
    size = None
    data = False
    while offset+12 <= len(blob):
        length = int.from_bytes(blob[offset:offset+4],'big')
        end = offset+8+length
        kind = blob[offset+4:offset+8]
        if end+4>len(blob) or zlib.crc32(blob[offset+4:end])!=int.from_bytes(blob[end:end+4],'big'):
            break
        if kind==b'IHDR' and length==13 and offset==8:
            size = [int.from_bytes(blob[16:20],'big'),int.from_bytes(blob[20:24],'big')]
        if kind==b'IDAT' and length:
            data = True
        if kind==b'IEND' and data and size and min(size)>0 and length==0 and end+4==len(blob):
            return size
        offset=end+4
    raise RuntimeError('Invalid PNG structure')


def passes(project,workflow,values,sources=None):
    if workflow not in project.get('workflows',{}):
        raise ValueError('Workflow is not registered')
    if not isinstance(values,list):
        values=[{} if values is None else values]
    if not 1<=len(values)<=128:
        raise ValueError('Expected 1 to 128 workflow passes')
    steps=[]
    for item in values:
        name=workflow
        if isinstance(item,dict) and set(item)=={'workflow','parameters'}:
            name,item=item['workflow'],item['parameters']
        if not isinstance(name,str) or name not in project['workflows'] or not isinstance(item,dict):
            raise ValueError('Invalid workflow pass')
        graph(project,name,item,previous=[] if steps else None,sources=sources)
        steps.append((name,item))
    return steps


def lint_command(project,spec,payload):
    config=spec.get('lint')
    if not config:
        return
    args=[]
    for key in config['fields']:
        slot=spec['parameters'][key]
        value=payload[str(slot['node'])]['inputs'][slot['input']]
        if slot['type'] not in ('str','enum') or not isinstance(value,str) or SECRET.search(value):
            raise ValueError('Invalid lint input')
        args.append(value)
    command=project['commands'][config['command']]
    if not isinstance(command,list) or not command:
        raise ValueError('Missing lint command')
    return [*command,json.dumps(args)]


def graph(project,workflow,values,upload=False,previous=None,sources=None):
    spec=project['workflows'][workflow]
    slots=spec.get('parameters',{})
    result=deepcopy(spec['graph'])
    if values is None:
        values={}
    if not isinstance(values,dict) or values.keys()-slots.keys():
        raise ValueError('Unknown workflow parameters')
    images=[]
    for key,slot in slots.items():
        if key not in values:
            if slot.get('required'):
                raise ValueError('Missing parameter '+key)
            continue
        value=values[key]
        kind=slot['type']
        node=result[str(slot['node'])]['inputs']
        field=slot['input']
        if isinstance(node[field],(list,dict)):
            raise ValueError('Cannot change graph connections')
        if kind in ('image','mask','init'):
            if not isinstance(value,str):
                raise ValueError('Image path required')
            if re.fullmatch(r'\$previous(:\d{1,4})?',value):
                index=int(value.partition(':')[2] or 0)
                if previous is None or index>=assets.limits(project)['outputs']:
                    raise ValueError('Invalid previous output')
                if not upload:
                    continue
                if index>=len(previous):
                    raise ValueError('Previous output is missing')
                path=Path(previous[index])
            elif value.startswith('$plan:'):
                name=value[6:]
                if not sources or name not in sources:
                    raise ValueError('Unknown render plan image')
                path=sources[name]
            else:
                path=assets.mounted(project,value)
            if path.suffix.lower() not in assets.IMAGE:
                raise ValueError('Expected an image')
            images.append((node,field,path))
            continue
        if kind in ('int','float'):
            valid=(type(value) in ((int,) if kind=='int' else (int,float))
                   and slot['min']<=value<=slot['max'] and math.isfinite(value))
        elif kind in ('str','enum'):
            valid=(isinstance(value,str) and not SECRET.search(value)
                   and len(value)<=slot.get('max_length',2000)
                   and (kind!='enum' or value in slot['choices']))
        else:
            valid=False
        if not valid:
            raise ValueError('Invalid parameter '+key)
        node[field]=value
    if upload:
        for node,field,path in images:
            name='lai-'+uuid.uuid4().hex+'.png'
            blob=assets.image_bytes(path,alpha=True)
            reply=HTTP.post(URL+'/upload/image',files={'image':(name,blob,'image/png')},
                            data={'type':'input','overwrite':'false'}).raise_for_status().json()
            if reply.get('name')!=name or reply.get('subfolder') or reply.get('type')!='input':
                raise RuntimeError('Unexpected ComfyUI upload destination')
            node[field]=name
    return result


def plan_sources(task,folder):
    from delivery import png
    return {entry['name']:png(task,folder,i)[0] for i,entry in enumerate(task.get('artifact_info',[]))
            if entry['name'].endswith('.png')}


def execute(task, folder, save):
    project=CFG['projects'][task['project']]
    caps=assets.limits(project)
    deadline = time.monotonic()+CFG['timeout']

    def guard():
        if (folder/'cancel').exists():
            raise InterruptedError()
        if time.monotonic()>=deadline:
            raise TimeoutError()
        return deadline-time.monotonic()

    guard()
    from permissions import review
    from agent import check
    sources={}
    if task.get('plan_source'):
        source=folder.parent/task['plan_source']
        sources=plan_sources(json.loads((source/'task.json').read_text('utf8')),source)
    steps=passes(project,task['workflow'],task.get('parameters'),sources)
    if task.get('plan_source'):
        review(task,folder,save,guard,'render_plan',dict(source=task['plan_source'],passes=steps))
    commands=[]
    for index,(name,values) in enumerate(steps):
        guard()
        payload=graph(project,name,values,previous=[] if index else None,sources=sources)
        command=lint_command(project,project['workflows'][name],payload)
        if command and command not in commands:
            commands.append(command)
    if commands:
        review(task,folder,save,guard,'docker',dict(image=project['image'],commands=commands,
               network=False,code_mounts=project.get('code_mounts',{})),project.get('permissions',{}).get('docker','ask'))
        runner=dict(project,checks=commands,export_png=False)
        results=check(folder,folder,[],runner,guard)
        if results[-1]['exit']:
            raise RuntimeError('Prompt lint failed: '+results[-1]['output'][:350])
    budget=caps['output_mib']<<20
    previous=None
    for index,(name,values) in enumerate(steps):
        guard()
        first=len(task['artifacts'])
        task.update(pass_number=index+1,pass_count=len(steps))
        payload=graph(project,name,values,upload=True,previous=previous,sources=sources)
        budget=render(task,folder,save,guard,project['workflows'][name],payload,budget,caps)
        previous=task['artifacts'][first:]
    task.update(status='passed',confidence='Graph and PNG integrity verified',
                summary=f"ComfyUI returned {len(task['artifacts'])} checked PNG files in {len(steps)} passes.")


def render(task,folder,save,guard,spec,payload,budget,caps):
    guard()
    if training_busy():
        raise RuntimeError('GPU training lock')
    response=HTTP.post(URL+'/prompt',json={'prompt':payload,'client_id':uuid.uuid4().hex})
    response.raise_for_status()
    pid=str(uuid.UUID(response.json()['prompt_id']))
    task['prompt_id']=pid
    task.setdefault('prompt_ids',[]).append(pid)
    save(task)
    while True:
        guard()
        entry=HTTP.get(URL+'/history/'+pid).raise_for_status().json().get(pid)
        if entry:
            if entry['status']['status_str']!='success' or not entry['status']['completed']:
                raise RuntimeError('ComfyUI execution failed')
            break
        time.sleep(1)
    images=entry['outputs'][str(spec['output'])]['images']
    if not images or len(task['artifacts'])+len(images)>caps['outputs']:
        raise RuntimeError('Workflow output count outside project limits')
    for i,image in enumerate(images,start=len(task['artifacts'])):
        guard()
        params={k:image[k] for k in ('filename','type','subfolder')}
        if (params['type'] not in ('output','temp') or
            not re.fullmatch(r'[\w .-]+\.png',params['filename'],re.I) or
            any(not re.fullmatch(r'[\w -]+',p) for p in params['subfolder'].split('/') if params['subfolder'])):
            raise RuntimeError('Unexpected ComfyUI image reference')
        blob=bytearray()
        with HTTP.stream('GET',URL+'/view',params=params) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes(65536):
                guard()
                budget-=len(chunk)
                if budget<0 or len(blob)+len(chunk)>assets.LIMIT:
                    raise RuntimeError('Output exceeds project or individual file limit')
                blob.extend(chunk)
        size=png_size(blob)
        if size!=spec.get('size',size):
            raise RuntimeError('Wrong image dimensions')
        dest=folder/f'output-{i}.png'
        dest.write_bytes(blob)
        task['artifacts'].append(str(dest))
        task['validation'].append({'png':dest.name,'size':size,'crc':'passed'})
    guard()
    return budget
