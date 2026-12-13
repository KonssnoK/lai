"""Run operator-approved API-format graphs. No model-supplied nodes or paths."""
import re
import time
import uuid
import zlib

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


def execute(task, folder, save):
    spec = CFG['projects'][task['project']]['workflows'][task['workflow']]
    deadline = time.monotonic()+CFG['timeout']

    def guard():
        if (folder/'cancel').exists():
            raise InterruptedError()
        if time.monotonic()>=deadline:
            raise TimeoutError()

    guard()
    response=HTTP.post(URL+'/prompt',json={'prompt':spec['graph'],'client_id':uuid.uuid4().hex})
    response.raise_for_status()
    pid=str(uuid.UUID(response.json()['prompt_id']))
    task['prompt_id']=pid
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
    if not 1<=len(images)<=8:
        raise RuntimeError('Expected 1 to 8 images')
    budget=64*1024**2
    for i, image in enumerate(images):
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
                if budget<0:
                    raise RuntimeError('Output exceeds 64 MiB')
                blob.extend(chunk)
        size=png_size(blob)
        if size!=spec.get('size',size):
            raise RuntimeError('Wrong image dimensions')
        dest=folder/f'output-{i}.png'
        dest.write_bytes(blob)
        task['artifacts'].append(str(dest))
        task['validation'].append({'png':dest.name,'size':size,'crc':'passed'})
    guard()
    task.update(status='passed',confidence='Graph and PNG integrity verified',
                summary=f'ComfyUI returned {len(images)} checked PNG files.')
