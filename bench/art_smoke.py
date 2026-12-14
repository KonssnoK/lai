"""Exercise the vision agent and Docker image using a synthetic fixture only."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))  # Import LAI modules when run from bench/.

import argparse
import tempfile
import time
from PIL import Image
import agent
import engine
import lai
import store


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',default='vision',choices=[
        key for key,spec in engine.CFG['models'].items() if spec.get('mmproj')])
    model=parser.parse_args().model
    with tempfile.TemporaryDirectory(dir=engine.S) as tmp:
        root=Path(tmp)
        engine.S=store.S=root
        engine.CFG.update(port=18190,slots=1,context_pool=16384,max_context=16384)
        engine.API='http://127.0.0.1:18190'
        Image.new('RGB',(128,128),'red').save(root/'sample.png')
        project=dict(path=str(root/'repo'),files=['*.txt'],editable=[],image='lai-art:2',permissions=dict(docker='allow'),
                     mounts={'test':dict(path=tmp,files=['sample.png'])},export_png=True,
                     checks=[['python','-c',"import cv2,numpy,PIL; a=cv2.imread('/inputs/@test/sample.png'); "
                              "assert a.shape==(128,128,3); assert cv2.imwrite('/output/sheet.png',a)"]])
        engine.CFG['projects']['fixture']=project
        agent.git(root,'init','repo')
        agent.git(root/'repo','-c','user.email=test@example.invalid','-c','user.name=LAI','commit','--allow-empty','-m','fixture')
        uid=lai.submit('fixture','Use view on @test/sample.png with box [0,0,64,64] and scale 4. '
                       'Name its color in English in summary. Pass if uniform.',role='reviewer',
                       model=model,context=16384,inputs=['@test/sample.png'])
        server=engine.Engine()
        try:
            server.load(model,'cpu')
            task=lai.tasks()[0]
            task.update(status='running',start=time.time())
            lai.run(task)
            print(lai.result(uid),flush=True)
            if task['status']!='passed' or 'red' not in task['summary'].lower() or not task['artifact_info']:
                print((root/uid/'trace.jsonl').read_text()[-1500:])
                raise RuntimeError('Smoke test failed')
        finally:
            server.stop()


if __name__=='__main__':
    main()
