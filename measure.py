"""Built-in `measure` step of a script job: colour statistics of each render, computed on the host.

For each PNG and each named patch (a [left,top,right,bottom] box in render pixels) it reports the median CIE Lab
colour, and the CIE76 colour difference (dE) to the same patch of each reference image. A reference of another size
gets the box scaled to its size. With max_de, a render passes when every dE is at most max_de; the vision step
then counts that verdict when it picks finalists.
"""
import json

import numpy as np
from PIL import Image

from access import live_path
from common import matches

MEASURE='measure'
MAX_PATCHES=4
MAX_REFERENCES=8
MAX_IMAGES=64
KEYS={'patches','references','max_de','skip','max_images'}


def box_ok(box):
    return (isinstance(box,list) and len(box)==4 and all(type(n) is int and n>=0 for n in box)
            and box[0]<box[2] and box[1]<box[3])


def validate(project,spec):
    if not isinstance(spec,dict) or set(spec)-KEYS:
        raise ValueError('measure must be {"patches": {"cheek": [left,top,right,bottom]}, "references": ["/live/..."], '
                         '"max_de": number}')
    patches=spec.get('patches')
    if (not isinstance(patches,dict) or not 1<=len(patches)<=MAX_PATCHES or
            not all(isinstance(k,str) and 0<len(k)<=40 and box_ok(v) for k,v in patches.items())):
        raise ValueError(f'measure.patches must name 1 to {MAX_PATCHES} boxes [left,top,right,bottom] in render pixels')
    references=spec.get('references',[])
    if not isinstance(references,list) or len(references)>MAX_REFERENCES or not all(isinstance(r,str) for r in references):
        raise ValueError(f'measure.references must be up to {MAX_REFERENCES} /live/... image paths')
    for r in references:
        live_path(project,r)
    if spec.get('max_de') is not None and (isinstance(spec['max_de'],bool) or not isinstance(spec['max_de'],(int,float))
                                          or spec['max_de']<=0):
        raise ValueError('measure.max_de must be a positive number')
    return spec


def to_lab(rgb):
    """sRGB 0-255 (n,3) to CIE Lab, D65."""
    c=rgb/255.0
    c=np.where(c>0.04045,((c+0.055)/1.055)**2.4,c/12.92)
    xyz=c@np.array([[0.4124564,0.3575761,0.1804375],[0.2126729,0.7151522,0.0721750],[0.0193339,0.1191920,0.9503041]]).T
    xyz/=np.array([0.95047,1.0,1.08883])
    f=np.where(xyz>(6/29)**3,np.cbrt(xyz),xyz/(3*(6/29)**2)+4/29)
    return np.stack([116*f[:,1]-16,500*(f[:,0]-f[:,1]),200*(f[:,1]-f[:,2])],axis=1)


def scaled(box,source,target):
    if source==target:
        return list(box)
    sx,sy=target[0]/source[0],target[1]/source[1]
    left,top=int(box[0]*sx),int(box[1]*sy)
    return [min(left,target[0]-1),min(top,target[1]-1),max(left+1,min(target[0],round(box[2]*sx))),
            max(top+1,min(target[1],round(box[3]*sy)))]


def patch_lab(image,box):
    w,h=image.size
    box=[min(box[0],w-1),min(box[1],h-1),min(max(box[2],box[0]+1),w),min(max(box[3],box[1]+1),h)]
    pixels=np.asarray(image.crop(box),dtype=np.float64).reshape(-1,3)
    return np.median(to_lab(pixels),axis=0)


def open_rgb(path):
    with Image.open(path) as image:
        return image.convert('RGB')


def run(task,folder,project,images,index,skip):
    """Measure every render. Returns the step's output dict, like the vision step."""
    spec=validate(project,task.get('measure'))
    picked=[p for p in images if p.suffix.lower()=='.png' and not matches(p.name,spec.get('skip',skip))]
    picked=picked[:int(spec.get('max_images',MAX_IMAGES))]
    refs={}
    for name in spec.get('references',[]):
        refs[name]=open_rgb(live_path(project,name))
    report=[]
    for p in picked:
        image=open_rgb(p)
        entry=dict(file=p.name,size=list(image.size),lab={},de={})
        for patch,box in spec['patches'].items():
            lab=patch_lab(image,box)
            entry['lab'][patch]=[round(float(v),1) for v in lab]
            for ref,ref_image in refs.items():
                other=patch_lab(ref_image,scaled(box,image.size,ref_image.size))
                entry['de'].setdefault(ref,{})[patch]=round(float(np.linalg.norm(lab-other)),2)
        values=[v for per in entry['de'].values() for v in per.values()]
        if spec.get('max_de') is not None and values:
            entry['max_de']=max(values)
            entry['pass']=entry['max_de']<=spec['max_de']
        report.append(entry)
    shelf=folder/f'measure-{index}'
    shelf.mkdir(exist_ok=True)
    (shelf/'result.json').write_text(json.dumps(dict(images=report,max_de=spec.get('max_de')),indent=1),encoding='utf8')
    judged=[e for e in report if 'pass' in e]
    summary=(f'Measure: {sum(e["pass"] for e in judged)} of {len(judged)} renders within dE {spec["max_de"]}'
             if judged else f'Measure: {len(report)} renders measured')
    return dict(exit=0 if report else 1,output=summary if report else 'Measure: no PNG to measure',images=[],
                result=(shelf/'result.json').relative_to(folder).as_posix())
