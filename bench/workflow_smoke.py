"""Submit the bundled non-generative preview through the actual queue."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))  # Import LAI modules when run from bench/.

import uuid
import lai
import store
from engine import comfy, training_busy

if __name__=='__main__':
    if comfy()!=0 or training_busy():
        raise SystemExit('ComfyUI must be running and idle')
    store.S = store.S/'workflow-smoke'/uuid.uuid4().hex
    store.S.mkdir(parents=True)
    uid=lai.submit('demo','Verify preview',role='creative',workflow='diagnostic',parameters={'color':255})
    lai.worker(exit_when_idle=True)
    outcome=lai.result(uid)
    print(outcome)
    assert outcome['status']=='passed' and outcome['validation'][0]['size']==[64,64]
    assert Path(outcome['artifacts'][0]).is_file()
    from PIL import Image
    with Image.open(outcome['artifacts'][0]) as im:
        assert im.convert('RGB').getpixel((0,0))==(0,0,255)
