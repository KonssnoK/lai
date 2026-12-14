"""Paired, labelled visual checks. Optional local examples are never uploaded."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))  # Import LAI modules when run from bench/.

import json
from PIL import Image,ImageDraw,ImageCms
import assets


def cases(folder,manifest=None):
    to_rgb=ImageCms.buildTransformFromOpenProfiles(ImageCms.createProfile('LAB'),ImageCms.createProfile('sRGB'),'LAB','RGB')
    to_lab=ImageCms.buildTransformFromOpenProfiles(ImageCms.createProfile('sRGB'),ImageCms.createProfile('LAB'),'RGB','LAB')
    for kind,question in [
            ('fleck','Is there a new two-pixel wide black fleck on the right?'),
            ('lid','Does the second upper eyelid have an extra line?'),
            ('length','Is the second vertical line longer than the first?'),
            ('color','Does the color change exceed 3.5 CIE76 units?')]:
        for positive in (False,True):
            views=[]
            for n in (0,1):
                change=n and positive
                image=Image.new('RGB',(128,128),'#e9b291')
                pen=ImageDraw.Draw(image)
                if kind=='fleck':
                    pen.ellipse((25,45,65,85),fill='white',outline='black')
                    if change:
                        pen.rectangle((95,51,96,52),fill='black')
                elif kind=='lid':
                    pen.arc((15,35,110,95),180,360,fill='black',width=2)
                    if change:
                        pen.arc((15,32,110,92),180,360,fill='black',width=1)
                elif kind=='length':
                    pen.line((64,32,64,32+(63 if change else 60)),fill='black',width=2)
                else:
                    # Only the a* component varies. Check the RGB round trip.
                    lab=Image.new('LAB',(128,128),(180,144+(4 if change else 3*n),152))
                    image=ImageCms.applyTransform(lab,to_rgb)
                    measured=ImageCms.applyTransform(image,to_lab).getpixel((0,0))
                    if not n:
                        origin=measured
                    else:
                        delta=sum(((x-y)*(100/255 if i==0 else 1))**2 for i,(x,y) in enumerate(zip(origin,measured,strict=True)))**.5
                        if (delta>3.5)!=positive:
                            raise ValueError('Invalid color fixture')
                path=folder/f'{kind}-{positive}-{n}.png'
                image.save(path)
                views.append(assets.view(path,scale=4))
            yield kind,question,views,'yes' if positive else 'no'
    if manifest:
        root=Path(manifest).resolve().parent
        for line in Path(manifest).read_text('utf8').splitlines():
            item=json.loads(line)
            if not 1<=len(item['images'])<=2:
                raise ValueError('Expected one image or a pair')
            frames=[]
            for path in item['images']:
                src=(root/assets.relative(path)).resolve()
                if not src.is_relative_to(root):
                    raise ValueError('Image outside fixture folder')
                frames.append(assets.view(src,item.get('box'),item.get('scale',1)))
            yield item['check'],item['question'],frames,item['expected'].lower()


def calibration(rows):
    groups={}
    for row in rows:
        c=row.get('confidence')
        band='unscored' if c is None else 'high' if c>=.9 else 'medium' if c>=.7 else 'low'
        group=groups.setdefault(row['case'],{}).setdefault(band,[])
        group.append(row)
    for bands in groups.values():
        for band,items in bands.items():
            n=len(items)
            accuracy=sum(r['correct'] for r in items)/n
            avg=None if band=='unscored' else sum(r['confidence'] for r in items)/n
            lower=(accuracy+1.96**2/(2*n)-1.96*((accuracy*(1-accuracy)+1.96**2/(4*n))/n)**.5)/(1+1.96**2/n)
            bands[band]=dict(count=n,accuracy=accuracy,mean_confidence=avg,
                             wilson_lower_95=round(max(0,lower),4),manual_review=avg is None or lower<.95)
    return groups
