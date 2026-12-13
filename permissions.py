"""One-use, local-dashboard approvals. No approval operation is exposed to MCP."""
import hashlib
import json
import time
import uuid
from filelock import FileLock


def review(task,folder,save,remaining,kind,details,policy='ask'):
    if policy=='allow' and kind in ('edit','docker'):
        return
    if policy!='ask':
        raise RuntimeError('Blocked by project policy: '+kind)
    encoded=json.dumps(details,ensure_ascii=True,sort_keys=True)
    if len(encoded)>128000:
        raise RuntimeError('Action too large to review. Split the work.')
    uid=uuid.uuid4().hex
    deadline=time.time()+min(remaining(),300)
    request=dict(id=uid,kind=kind,details=details,expires=deadline,
                 digest=hashlib.sha256(encoded.encode()).hexdigest())
    task['approval']=request
    save(task)
    decision=folder/('decision-'+uid)
    outcome='expired'
    try:
        while time.time()<deadline:
            remaining()
            if (folder/'cancel').exists():
                outcome='cancelled'
                raise InterruptedError()
            if decision.exists():
                with FileLock(folder/'review.lock',timeout=3):
                    allowed=decision.read_text('ascii')=='allow'
                remaining()
                if time.time()>=deadline:
                    break
                outcome='allowed' if allowed else 'denied'
                if not allowed:
                    raise RuntimeError('Permission denied: '+kind)
                return
            time.sleep(.25)
        raise RuntimeError('Permission request expired: '+kind)
    except InterruptedError:
        outcome='cancelled'
        raise
    finally:
        task.pop('approval',None)
        task.setdefault('reviews',[]).append(dict(kind=kind,outcome=outcome,time=time.time(),
                                                  digest=request['digest']))
        save(task)
        decision.unlink(missing_ok=True)


def decide(folder,request_id,allow):
    if type(allow) is not bool:
        raise ValueError('Choose allow or deny')
    with FileLock(folder/'review.lock',timeout=3):
        task=json.loads((folder/'task.json').read_text('utf8'))
        pending=task.get('approval')
        if (task['status']!='running' or not pending or pending['id']!=request_id or
                pending['expires']<=time.time() or (folder/'cancel').exists()):
            raise ValueError('This request is no longer pending')
        try:
            with (folder/('decision-'+pending['id'])).open('x',encoding='ascii') as f:
                f.write('allow' if allow else 'deny')
        except FileExistsError:
            raise ValueError('Already reviewed') from None
    return 'Approved once' if allow else 'Denied'
