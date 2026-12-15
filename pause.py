"""Owner pause: free the CPU while the owner needs the machine, without failing or dropping work.

pause:      the worker starts nothing new, llama-server is suspended (0% CPU) and inference waits. Time spent
            paused is not counted against task, inference or wait timeouts. A request cut by the pause is retried.
background: work continues at Idle priority, so anything the owner runs comes first.
normal:     everything runs as usual.
"""
import json
import os
import sys
import time
import uuid

import store

MODES=('normal','background','pause')


def state():
    try:
        data=json.loads((store.S/'pause.json').read_text('utf8'))
    except (OSError,ValueError):
        return dict(mode='normal',total=0)
    return data if isinstance(data,dict) and data.get('mode') in MODES else dict(mode='normal',total=0)


def mode():
    return state()['mode']


def paused():
    return mode()=='pause'


def total(data=None):
    """Seconds spent paused so far, the current pause included. Clocks add the growth of this to their limits."""
    data=data or state()
    return data.get('total',0)+(max(0,time.time()-data.get('since',time.time())) if data['mode']=='pause' else 0)


def set_mode(new,reason=''):
    if new not in MODES:
        raise ValueError('Mode must be normal, background or pause')
    data=state()
    if data['mode']==new:
        return describe(data)
    now=time.time()
    data=dict(mode=new,total=total(data),changed=now,reason=str(reason)[:200])
    if new=='pause':
        data['since']=now
    path=store.S/'pause.json'
    tmp=path.with_suffix('.'+uuid.uuid4().hex)
    tmp.write_text(json.dumps(data),encoding='utf8')
    for _ in range(50):
        try:
            tmp.replace(path)
            break
        except PermissionError:
            time.sleep(.02)
    (store.S/'queue.signal').touch()  # wake the worker now
    return describe(data)


def describe(data=None):
    data=data or state()
    out=dict(mode=data['mode'],paused_seconds_total=round(total(data)))
    if data['mode']=='pause':
        out['paused_for']=round(time.time()-data['since'])
    if data.get('reason'):
        out['reason']=data['reason']
    return out


def hold(cancel=None):
    """Block while paused. cancel, if given, is called each second and may raise to stop waiting."""
    while paused():
        if cancel:
            cancel()
        time.sleep(1)


def priority(process,low):
    """Idle priority when low, otherwise normal. process is a psutil.Process."""
    import psutil
    if sys.platform=='win32':
        process.nice(psutil.IDLE_PRIORITY_CLASS if low else psutil.NORMAL_PRIORITY_CLASS)
    elif low or os.getuid()==0:
        process.nice(19 if low else 0)


def clock():
    """Wall time minus paused time: a deadline on this clock stands still while LAI is paused."""
    return time.time()-total()
