"""Run a small, CPU-only visual regression suite without using project data."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))  # Import LAI modules when run from bench/.

import argparse
import json
import time
import uuid

from PIL import Image, ImageDraw

import assets
import vision_detail
import engine


def cases(folder):
    # Both versions share the same coordinates. Only the bottom-left mark changes.
    paths=[]
    for i,color in enumerate(('green','blue')):
        frame=Image.new('RGB',(256,256),'white')
        draw=ImageDraw.Draw(frame)
        draw.rectangle((30,30,98,98),fill='red')
        draw.ellipse((154,30,222,98),fill='blue')
        draw.rectangle((30,154,98,222),fill=color)
        draw.ellipse((154,154,222,222),fill='orange')
        path=folder/f'{i}.png'
        frame.save(path)
        paths.append(path)
    original,changed=map(assets.view,paths)
    yield 'shape','What shape is the top right mark? circle or square',[original],'circle'
    yield 'crop','What color is the central mark? red, blue, green or orange',[
        assets.view(paths[0],[16,140,112,236],4)],'green'
    prompt='Which quadrant changed color? Answer top-left, top-right, bottom-left, bottom-right or none.'
    yield 'difference',prompt,[original,changed],'bottom-left'
    yield 'control',prompt,[original,original],'none'


def measure(model,folder,detail=False,manifest=None,project=None):
    engine.S=folder/model
    engine.S.mkdir()
    server=engine.Engine()
    try:
        start=time.perf_counter()
        server.load(model,'cpu')
        load=time.perf_counter()-start
        rows=[]
        suite=vision_detail.cases(engine.S,manifest) if detail else cases(engine.S)
        for name,prompt,images,expected in suite:
            schema=' Return JSON with a short string "answer" and numeric "confidence" from 0 to 1.' if detail else ' Return JSON with one string field "answer".'
            if detail and expected in ('yes','no'):
                schema+=' Answer yes or no.'
            content=[dict(type='text',text=prompt+schema),*images]
            start=time.perf_counter()
            raw,usage,_=engine.infer([dict(role='user',content=content)],64,180)
            seconds=time.perf_counter()-start
            try:
                answer=json.loads(raw)['answer'].strip().lower()
            except (ValueError,TypeError,KeyError,AttributeError):
                answer=None
            confidence=None
            if detail and answer:
                value=json.loads(raw).get('confidence')
                if type(value) in (float,int) and 0<=value<=1:
                    confidence=value
            rows.append(dict(confidence=confidence,case=name,answer=answer,expected=expected,correct=answer==expected,
                             seconds=round(seconds,3),generated=usage['completion_tokens']))
            print(model,rows[-1],flush=True)
        elapsed=sum(r['seconds'] for r in rows)
        result=dict(model=model,device='cpu',threads=engine.CFG['threads'],load_seconds=round(load,3),
                    correct=sum(r['correct'] for r in rows),total=len(rows),seconds=round(elapsed,3),
                    checks_per_minute=round(60*len(rows)/elapsed,2),cases=rows)
        if detail:
            result['calibration']=vision_detail.calibration(rows)
        if project:
            result['project']=project
        (engine.S/'result.json').write_text(json.dumps(result,indent=2),encoding='utf8')
        print({k:v for k,v in result.items() if k!='cases'},flush=True)
    finally:
        server.stop()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('models',nargs='*',default=['vision','qwen4-vision'])
    parser.add_argument('--detail',action='store_true')
    parser.add_argument('--manifest',type=engine.Path)
    parser.add_argument('--project',help='Registered project whose labelled manifest this is. Calibrates its vision_check names.')
    args=parser.parse_args()
    models=args.models
    if args.project and not args.manifest:
        parser.error('--project needs the project\'s labelled --manifest')
    if any(m not in ('vision','qwen4-vision','qwen4-lora-vision') for m in models):
        parser.error('Choose vision, qwen4-vision or qwen4-lora-vision')
    folder=engine.S/'vision-bench'/uuid.uuid4().hex
    folder.mkdir(parents=True)
    print(folder,flush=True)
    engine.CFG.update(port=18191,slots=1,context_pool=16384,max_context=16384)
    engine.API='http://127.0.0.1:18191'
    for model in models:
        measure(model,folder,args.detail or bool(args.manifest),args.manifest,args.project)


if __name__=='__main__':
    main()
