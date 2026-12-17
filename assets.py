"""Read-only input snapshots, bounded vision requests and verified image deliverables."""
import base64
import fnmatch
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

from common import SECRET, BLOCK
from engine import project_root

IMAGE={'.png','.jpg','.jpeg','.webp'}
TEXT={'.py','.txt','.md','.json','.csv','.tsv','.rpy'}
LIMIT=64*1024**2


def limits(project):
    defaults=dict(inputs=32,outputs=8,views=6,input_mib=64,output_mib=64)
    values={**defaults,**project.get('limits',{})}
    if values.keys()!=defaults.keys() or any(type(n)!=int or not 1<=n<=1024 for n in values.values()):
        raise ValueError('Project limits must be known integer fields from 1 to 1024')
    return values


def relative(name):
    if (not isinstance(name,str) or not re.fullmatch(r'[\w ./+-]{1,240}',name)
            or any(not part or part.startswith('.') or part.endswith((' ','.')) or
                   Path(part).is_reserved() for part in name.split('/'))):
        raise ValueError('Unsafe input path')
    return name


def mounted(project,name):
    prefix,sep,rel=name.partition('/')
    spec=project.get('mounts',{}).get(prefix[1:])
    if not spec or not sep or not re.fullmatch(r'@[\w-]+',prefix):
        raise ValueError('Unknown mount')
    relative(rel)
    root=project_root(spec)
    p=root/rel
    if BLOCK.search(rel) or not any(fnmatch.fnmatchcase(rel,g) for g in spec['files']):
        raise ValueError('File is outside the input allowlist')
    if not p.resolve().is_relative_to(root) or p.resolve()!=p or not p.is_file():
        raise ValueError('Unavailable input')
    suffix=p.suffix.lower()
    if suffix not in IMAGE|TEXT or p.stat().st_size>(32*1024**2 if suffix in IMAGE else 512000):
        raise ValueError('Unsupported input format or size')
    if suffix in TEXT and SECRET.search(p.read_text('utf8')):
        raise ValueError('Sensitive input')
    return p


def attach(project,folder,name):
    p=mounted(project,name)
    target=folder/'inputs'/name
    if not target.is_file():
        used=sum(f.stat().st_size for f in (folder/'inputs').rglob('*') if f.is_file())
        caps=limits(project)
        if sum(1 for f in (folder/'inputs').rglob('*') if f.is_file())>=caps['inputs'] or used+p.stat().st_size>caps['input_mib']<<20:
            raise ValueError('Input budget exhausted')
        target.parent.mkdir(parents=True,exist_ok=True)
        with target.open('xb') as f:
            f.write(p.read_bytes())
    return target


def image_bytes(path,box=None,scale=1,alpha=False):
    if type(scale) is not int or not 1<=scale<=4:
        raise ValueError('Scale must be 1 to 4')
    with Image.open(path,formats=['PNG','JPEG','WEBP']) as source:
        if source.width*source.height>32000000:
            raise ValueError('Source exceeds 32 megapixels')
        if box is None:
            box=[0,0,source.width,source.height]
        if (not isinstance(box,list) or len(box)!=4 or any(type(i) is not int for i in box)
                or not 0<=box[0]<box[2]<=source.width or not 0<=box[1]<box[3]<=source.height):
            raise ValueError('Invalid crop coordinates')
        w,h=(box[2]-box[0])*scale,(box[3]-box[1])*scale
        if w*h>8000000 or max(w,h)>8192:
            raise ValueError('Use a smaller crop')
        frame=source.crop(box).convert('RGBA' if alpha else 'RGB')
        if scale!=1:
            frame=frame.resize((w,h),Image.Resampling.NEAREST)
        frame.info.clear()
        buf=io.BytesIO()
        frame.save(buf,'PNG')
        return buf.getvalue()


def view(path,box=None,scale=1):
    data=base64.b64encode(image_bytes(path,box,scale)).decode('ascii')
    return {'type':'image_url','image_url':{'url':'data:image/png;base64,'+data}}


def outline(image,threshold=32):
    """Binary edge map: shape and line positions without shading or colour."""
    edges=image.convert('L').filter(ImageFilter.FIND_EDGES).point(lambda v:255 if v>threshold else 0)
    # The filter marks the image border as an edge. Blank it so outline boxes reflect content.
    ImageDraw.Draw(edges).rectangle((0,0,edges.width-1,edges.height-1),outline=0)
    return edges


def difference(path_a,path_b,box=None,scale=1,gain=4,threshold=16,mode='pixels'):
    """Render |a-b| amplified, plus measurements, so a reviewer inspects the change rather than two similar images.
    mode 'edges' compares outlines only: red marks edges only in a, green edges only in b, so shading changes drop
    out and the outline boxes show which way a shape moved."""
    if type(gain) is not int or not 1<=gain<=16:
        raise ValueError('Gain must be 1 to 16')
    if mode not in ('pixels','edges'):
        raise ValueError('Diff mode must be pixels or edges')
    frames=[]
    for path in (path_a,path_b):
        with Image.open(io.BytesIO(image_bytes(path,box,1))) as im:
            frames.append(im.convert('RGB'))
    a,b=frames
    if a.size!=b.size:
        raise ValueError(f'Images differ in size: {a.size} and {b.size}. Crop both to the same box.')
    if mode=='edges':
        return edge_difference(a,b,box,scale)
    delta=ImageChops.difference(a,b)
    peak=delta.convert('L').point(lambda v:255 if v>threshold else 0)
    histogram=peak.histogram()
    changed=histogram[255]/(a.width*a.height)
    bbox=peak.getbbox()
    stats=dict(mode='pixels',size=list(a.size),mean_abs_difference=round(sum(ImageStat.Stat(delta).mean)/3,3),
               changed_fraction=round(changed,5),changed_box=list(bbox) if bbox else None,threshold=threshold,gain=gain)
    if box:
        stats['offset']=box[:2]
    return frame_for(delta.point(lambda v:min(255,v*gain)),scale),stats


def edge_difference(a,b,box,scale):
    ea,eb=outline(a),outline(b)
    only_a=ImageChops.subtract(ea,eb)
    only_b=ImageChops.subtract(eb,ea)
    area=a.width*a.height
    def bbox(image):
        found=image.getbbox()
        return list(found) if found else None
    stats=dict(mode='edges',size=list(a.size),only_a_fraction=round(only_a.histogram()[255]/area,5),
               only_b_fraction=round(only_b.histogram()[255]/area,5),a_outline_box=bbox(ea),b_outline_box=bbox(eb),
               changed_box=bbox(ImageChops.lighter(only_a,only_b)))
    if box:
        stats['offset']=box[:2]
    shared=ImageChops.multiply(ea,eb).point(lambda v:v//3)
    image=Image.merge('RGB',(ImageChops.lighter(only_a,shared),ImageChops.lighter(only_b,shared),shared))
    return frame_for(image,scale),stats


def frame_for(image,scale):
    w,h=image.width*scale,image.height*scale
    if w*h>8000000 or max(w,h)>8192:
        raise ValueError('Use a smaller crop')
    if scale!=1:
        image=image.resize((w,h),Image.Resampling.NEAREST)
    buf=io.BytesIO()
    image.save(buf,'PNG')
    return {'type':'image_url','image_url':{'url':'data:image/png;base64,'+base64.b64encode(buf.getvalue()).decode('ascii')}}


def verdict(obj):
    if (not isinstance(obj,dict) or type(obj.get('pass')) is not bool
            or not isinstance(obj.get('defects'),list) or len(obj['defects'])>20
            or any(not isinstance(s,str) or len(s)>250 for s in obj['defects'])
            or type(obj.get('confidence')) not in (int,float) or not 0<=obj['confidence']<=1):
        raise ValueError('Expected pass boolean, defects array and confidence in [0,1]')
    # The model rates itself. Label it so, and let calibration decide whether the pass is trusted.
    result=dict(**{k:obj[k] for k in ('pass','defects')},self_reported_confidence=obj['confidence'])
    if isinstance(obj.get('notes'),str) and obj['notes'].strip():
        # Optional reasoning in a sentence or two, so a client can judge the verdict, not only read it.
        result['notes']=obj['notes'].strip()[:600]
    return result


RESULT_MAX=16<<20     # largest result.json a job may export
NESTED_DEPTH=4        # /output/a/b/c/x.png at most; deeper PNGs are left out
RESULT_INLINE=65536   # largest result returned inline by result(); larger ones are referenced by path


def png_name(name):
    """The exported file name of a PNG in /output: as it is when flat, and with subfolders joined by __ when nested
    (c08/meg_s11.png becomes c08__meg_s11.png). None for anything else. Archive paths are never extracted."""
    parts=name.split('/')
    if (len(parts)>NESTED_DEPTH or not re.fullmatch(r'[\w-]{1,100}\.png',parts[-1])
            or not all(re.fullmatch(r'[\w-]{1,100}',p) for p in parts[:-1])):
        return None
    flat='__'.join(parts)
    return flat if len(flat)<=200 else None


def unpack_images(blob,folder,project=None,skipped=None):
    """Read only PNG files from the sandbox, flat or in subfolders (exported flat, see png_name). Other entries (a JSON
    log, a link) are left out and named in skipped, so one stray file does not discard the job's renders."""
    outputs=[]
    caps=limits(project or {})
    budget=caps['output_mib']<<20
    stream=io.BytesIO(blob) if isinstance(blob,(bytes,bytearray)) else blob
    with tarfile.open(fileobj=stream,mode='r:') as archive:
        for entry in archive:
            if entry.isdir() and entry.name in ('.','./'):
                continue
            name=entry.name.removeprefix('./')
            if name=='render.json' and project and project.get('workflows'):
                if not entry.isfile() or entry.sparse or not 0<entry.size<=65536:
                    raise ValueError('Invalid render manifest')
                plan=json.loads(archive.extractfile(entry).read())
                if not isinstance(plan,list):
                    raise ValueError('Expected list of render passes')
                with (folder/name).open('x',encoding='utf8') as f:
                    json.dump(plan,f)
                continue
            if name=='result.json' and project is not None:
                # A job's own record of what it did, for example backlog items finished. Up to 16 MiB of JSON;
                # results over 64 KiB are kept as a file rather than returned inline.
                if not entry.isfile() or entry.sparse or not 0<entry.size<=RESULT_MAX:
                    raise ValueError(f'Export refused: result.json must be 1 byte to {RESULT_MAX>>20} MiB of JSON')
                data=json.loads(archive.extractfile(entry).read())
                with (folder/name).open('x',encoding='utf8') as f:
                    json.dump(data,f)
                continue
            if entry.isdir():
                continue
            flat=png_name(name)
            if not entry.isfile() or not flat or (folder/flat).exists():
                if skipped is not None and name:
                    skipped.append(name[:120]+(' (same exported name as another PNG)' if flat and (folder/flat).exists() else ''))
                    continue
            if (not entry.isfile() or not flat or (folder/flat).exists()
                    or len(outputs)>=caps['outputs'] or not 0<entry.size<=min(budget,LIMIT) or entry.sparse):
                why=(f'{name} is not a .png name (letters, digits, _ and -, in up to {NESTED_DEPTH-1} subfolders)' if not flat else
                     f'{name} has the same exported name as another PNG' if (folder/flat).exists() else
                     f'more than {caps["outputs"]} PNGs' if len(outputs)>=caps['outputs'] else
                     f'{name} is {entry.size>>20} MiB; the limit is {min(budget,LIMIT)>>20} MiB left of the output budget'
                     if entry.size>min(budget,LIMIT) else f'{name} is not a regular file')
                raise ValueError('Export refused: '+why)
            budget-=entry.size
            relative(flat)
            content=archive.extractfile(entry).read()
            with Image.open(io.BytesIO(content),formats=['PNG']) as im:
                if im.width*im.height>32000000:
                    raise ValueError(f'Export refused: {name} is {im.width}x{im.height} ({im.width*im.height/1e6:.0f} megapixels); '
                                     'the limit is 32 megapixels per image. Split it into pages.')
                im.verify()
            target=folder/flat
            with target.open('xb') as f:
                f.write(content)
            outputs.append(target)
    return outputs


def publish(task,folder,project):
    outputs=[Path(p) for p in task['artifacts']]
    target=None
    if project.get('output_dir') and any(p.suffix=='.png' for p in outputs):
        target=project_root({'path':project['output_dir']})/folder.name
        target.mkdir(parents=True,exist_ok=False)
    details=[]
    for p in outputs:
        name=task.get('image_names',{}).get(p.name,p.name)
        info=dict(name=name,bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest())
        if target and p.suffix=='.png':
            dest=target/relative(name)
            with dest.open('xb') as f:
                f.write(p.read_bytes())
            info['export']=str(dest)
        details.append(info)
    task['artifact_info']=details
