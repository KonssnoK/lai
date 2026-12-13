"""Submit the bundled non-generative preview through the actual queue."""
import sys
import uuid
from pathlib import Path
import lai
from engine import comfy

if __name__=='__main__':
    if comfy()!=0:
        raise SystemExit('ComfyUI must be running and idle')
    lai.S = lai.S/'workflow-smoke'/uuid.uuid4().hex
    lai.S.mkdir(parents=True)
    uid=lai.submit('demo','Verify preview',role='creative',workflow='diagnostic')
    sys.argv=['lai.py','worker','auto']
    lai.worker()
    outcome=lai.result(uid)
    print(outcome)
    assert outcome['status']=='passed' and outcome['validation'][0]['size']==[64,64]
    assert Path(outcome['artifacts'][0]).is_file()
