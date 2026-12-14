"""The worker loop: admit queued tasks by slot, context pool, model and device."""
from concurrent.futures import ThreadPoolExecutor
from statistics import median
import time

from filelock import FileLock
import psutil

import gateway
import store
from engine import CFG, Engine, comfy, context_for, device_choice, training_busy, tuning
from runner import fail, run
from store import folder, read, refresh_settings, save, tasks, write


def order(rows):
    return sorted(rows,key=lambda t:(-t.get('priority',0),t['created']))


def lane_estimates(rows,now):
    lanes={}
    for name in ('render','inference'):
        group=[t for t in rows if bool(t.get('workflow'))==(name=='render')]
        samples=[t['seconds'] for t in group if t['status']=='passed' and t.get('seconds')][-20:]
        pending=[t for t in group if t['status'] in ('running','queued')]
        seconds=0
        if pending:
            seconds=None
            if samples:
                estimate=median(samples)
                work=[max(1,estimate-(now-t['start'])) if t['status']=='running' else estimate for t in pending]
                seconds=round(max(max(work),sum(work)/(1 if name=='render' else CFG['slots'])))
        lanes[name]=dict(jobs=len(pending),eta_seconds=seconds,samples=len(samples))
    return lanes


def live_rates(rows,now):
    prefill=decode=0
    active=0
    for task in rows:
        if task['status']!='running' or task.get('approval') or task.get('workflow'):
            continue
        active+=1
        sample=task.get('live',{})
        if not sample or now-sample['at']>45:
            continue
        if sample.get('predicted_n'):
            decode+=sample.get('predicted_per_second') or 0
        else:
            prefill+=sample.get('prompt_per_second') or 0
    return dict(active=active,prompt_per_second=round(prefill,2) or None,
                predicted_per_second=round(decode,2) or None)


def waiting(task,reason):
    if task.get('queue_reason')!=reason:
        task['queue_reason']=reason
        save(task)


def prepare_model(engine,t,key,reason):
    t.update(device=key[1],allocation_reason=reason)
    if engine.key!=key or engine.proc.poll() is not None:
        t.update(loading_at=time.time(),queue_reason='Loading model on '+key[1].upper())
        save(t)
        try:
            engine.load(*key)
        finally:
            t['load_seconds']=round(time.time()-t['loading_at'],3)
    t.pop('queue_reason',None)
    if (folder(t['id'])/'cancel').exists():
        raise InterruptedError()


def load_for_task(engine,t,key,reason):
    prepare_model(engine,t,key,reason)
    t.update(status='running',start=time.time())
    save(t)


def worker(exit_when_idle=False):
    """Dispatch queued tasks. With exit_when_idle, stop once no client, job or queued task remains."""
    engine = Engine()
    with FileLock(store.S/'worker.lock',timeout=0),gateway.serve(store.S) as provider,ThreadPoolExecutor(max(8,CFG['slots']+1)) as pool:
        for t in tasks():
            if t['status']=='running' or (t.get('provider') and t['status']=='queued' and t['id'] not in gateway.pending):
                fail(t,RuntimeError('Worker interrupted'))
                save(t)
        busy = {}
        last = time.time()
        signal=store.S/'queue.signal'
        signal.touch()
        try:
            while True:
                if exit_when_idle and not busy and not any(
                    psutil.pid_exists(int(p.stem)) for p in store.S.glob('*.client') if p.stem.isdigit()
                ) and not any(t['status']=='queued' for t in tasks()):
                    break
                busy = {f:v for f,v in busy.items() if not f.done()}
                if not busy:
                    before=tuning()
                    if refresh_settings() or any(before[k]!=CFG[k] for k in ('slots','context_pool','max_context')):
                        engine.stop()
                mode = read(store.S/'profile.json','auto')
                if not busy and engine.key:
                    queue=comfy() if engine.key[1]=='gpu' else None
                    if time.time()-last>300 or (engine.key[1]=='gpu' and (
                            mode=='creative' or training_busy() or queue or (mode=='auto' and queue is not None))):
                        engine.stop()
                write(store.S/'engine.json',dict(loaded=engine.key,heartbeat=time.time(),direct=True,provider_port=provider,
                                          settings=tuning(),
                                          reserved_context=sum(busy.values()),pool=CFG['context_pool']))
                revision=signal.stat().st_mtime_ns
                blocked=None
                for t in order(tasks()):
                    if t['status']!='queued':
                        continue
                    if (folder(t['id'])/'cancel').exists():
                        fail(t,InterruptedError())
                        save(t)
                        continue
                    rendering=0 in busy.values()
                    inferring=sum(bool(v) for v in busy.values())
                    if (provider and not t.get('workflow') and not t.get('provider') and
                            inferring==CFG['slots']-1 and gateway.interactive_hold()):
                        waiting(t,'Last slot reserved briefly for IDE follow-up')
                        continue
                    if not t.get('workflow') and (blocked or inferring>=CFG['slots']):
                        waiting(t,blocked or 'All agent slots occupied')
                        continue
                    try:
                        if t.get('workflow'):
                            if rendering:
                                waiting(t,'Waiting for the render lane')
                                continue
                            if inferring and engine.key[1]=='gpu':
                                blocked='Yielding GPU to ComfyUI after current requests'
                                waiting(t,blocked)
                                continue
                            if engine.key and engine.key[1]=='gpu':
                                engine.stop()
                            if training_busy() or comfy():
                                if time.time()-t['created']>=CFG['timeout']:
                                    raise RuntimeError('ComfyUI or training remained busy')
                                waiting(t,'GPU training or ComfyUI busy')
                                continue
                            t.pop('queue_reason',None)
                            t.update(status='running',start=time.time(),device='comfyui',allocation_reason='Approved workflow, GPU training lock absent')
                            save(t)
                            busy[pool.submit(run,t)] = 0
                            continue
                        t['context'] = context_for(t['role'],t.get('context'))
                        if sum(busy.values())+t['context']>CFG['context_pool']:
                            blocked='Waiting for free context tokens'
                            waiting(t,blocked)
                            continue
                        if engine.key and engine.key[0]!=t['model']:
                            if inferring:
                                blocked='Waiting for active agents before switching models'
                                waiting(t,blocked)
                                continue
                            engine.stop()
                        device,reason=('cpu','GPU reserved for active render') if rendering else device_choice(t['model'],mode,engine.key)
                        key = (t['model'],device)
                        if inferring and engine.key!=key:
                            blocked='Waiting for active agents before switching devices'
                            waiting(t,blocked)
                            continue
                        if t.get('provider'):
                            prepare_model(engine,t,key,reason)
                            gateway.reserve(t)
                            if sum(busy.values())+t['context']>CFG['context_pool']:
                                blocked='Waiting for interactive context'
                                waiting(t,blocked)
                                continue
                        load_for_task(engine,t,key,reason)
                        busy[pool.submit(run,t)] = t['context']
                    except Exception as error:
                        fail(t,error)
                        save(t)
                if busy:
                    last=time.time()
                # React quickly to new work without re-reading all task records every 100 ms.
                for _ in range(10):
                    if signal.stat().st_mtime_ns!=revision or any(f.done() for f in busy):
                        break
                    time.sleep(.1)
        finally:
            engine.stop()
            write(store.S/'engine.json',dict(loaded=None,heartbeat=time.time()))

