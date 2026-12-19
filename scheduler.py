"""The worker loop: admit queued tasks by slot, context pool, model and device."""
from concurrent.futures import ThreadPoolExecutor, wait as wait_all
from contextlib import ExitStack
import os
from statistics import median
import time
import traceback

from filelock import FileLock
import psutil

import gateway
import pause
import version
import store
from engine import CFG, MEMORY_WAIT, Engine, Shortage, comfy, context_for, device_choice, efforts, training_busy, tuning
from runner import requeue_once, fail, run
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


def memory_wait(t,error):
    """Keep a task queued while memory is short at load, so it loads once VRAM or RAM frees up.
    Returns False once it has waited MEMORY_WAIT seconds, and then the task escalates with how long it waited."""
    if t.get('provider'):
        return False  # an interactive request cannot wait hours for memory
    since=t.setdefault('memory_wait_since',time.time())
    waited=time.time()-since
    gpu=t.get('allocation_reason','')
    if waited>=MEMORY_WAIT:
        error.args=(f'{error} (waited {waited/3600:.1f} h for memory; GPU: {gpu})',)
        return False
    t.pop('loading_at',None)
    t.pop('load_seconds',None)
    waiting(t,f'Waiting for memory ({int(waited/60)} of {MEMORY_WAIT//60} min): {error}; GPU: {gpu}. '
              'If ComfyUI is idle, the free_gpu tool releases its VRAM')
    return True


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
    t.update(status='running',start=time.time(),worker_pid=os.getpid())
    save(t)


RESTART='worker.restart'
SCRIPT_SLOTS=2  # Concurrent script jobs across projects; local.json "script_slots" (1-8) overrides it


def script_slots():
    value=CFG.get('script_slots',SCRIPT_SLOTS)
    return value if type(value) is int and 1<=value<=8 else SCRIPT_SLOTS


def comfy_script(t):
    """A sandbox script job of a project that reaches ComfyUI. Host steps (LoRA training) are not."""
    project=CFG['projects'].get(t['project']) or {}
    return t['script'] not in (project.get('host_commands') or {}) and project.get('network')=={'comfyui':True}


def request_restart():
    """Ask the running worker to finish its active jobs, take no new ones and exit."""
    (store.S/RESTART).touch()


# Said wherever a client sees a task that ran on agent_fallback: the small model is much weaker than the one asked for.
WEAK_FALLBACK=('LOW QUALITY: ran on the small fallback model {model} instead of {requested}, because {requested} did not fit '
               'the GPU. It is far weaker: expect mistakes in code and judgement, and check its work before using it. To '
               'insist on {requested}, submit again with fallback=False (it then runs on CPU or waits), or retry() a '
               'failed task.')


def fallback_for(t):
    """The project's fallback setting for this task: vision_fallback for a vision model, agent_fallback for a text one."""
    vision=bool(CFG['models'].get(t['model'],{}).get('mmproj'))
    key='vision_fallback' if vision else 'agent_fallback'
    return key,CFG['projects'].get(t['project'],{}).get(key)


def vision_fallback(t,mode,current):
    """In mixed mode, swap to the project's smaller model (vision_fallback for vision tasks, agent_fallback for text
    ones) when the requested one would run on CPU but the fallback fits the GPU. Returns the allocation reason, or None
    to keep the requested model."""
    key,name=fallback_for(t)
    models=CFG['models']
    if (mode!='mixed' or not name or name==t['model'] or t.get('provider') or t.get('direct') or t.get('model_fallback')
            or t.get('no_fallback')
            or name not in models or bool(models[name].get('mmproj'))!=(key=='vision_fallback')
            or t.get('reasoning_effort','off') not in efforts(name)):
        return None
    if device_choice(t['model'],mode,current)[0]=='gpu':
        return None
    device,reason=device_choice(name,mode,current)
    return reason if device=='gpu' else None


def worker(exit_when_idle=False,wait=0):
    """Dispatch queued tasks. With exit_when_idle, stop once no client, job or queued task remains.
    wait is how long to wait for a previous worker to release the lock (used by restart)."""
    engine = Engine()
    handed_off=False
    # held (the worker lock and the IDE port) is released before the pool, so a draining worker can hand the
    # queue to its successor while it still watches its own script jobs.
    with ThreadPoolExecutor(max(8,CFG['slots']+1+8)) as pool,ExitStack() as held:
        held.enter_context(FileLock(store.S/'worker.lock',timeout=wait))
        provider=held.enter_context(gateway.serve(store.S))
        (store.S/RESTART).unlink(missing_ok=True)  # A restart request was for the previous worker.
        for t in tasks():
            owner=t.get('worker_pid')
            if t['status']=='running' and owner and owner!=os.getpid() and psutil.pid_exists(owner):
                continue  # A previous worker that handed over the queue is still finishing this script job.
            if t['status']=='running' or (t.get('provider') and t['status']=='queued' and t['id'] not in gateway.pending):
                fail(t,RuntimeError('Worker interrupted'))
                reason='Interrupted: the worker stopped while this task ran'
                t.update(escalation=reason,issues=[reason],interrupted=True)
                requeue_once(t,reason)
                save(t)
        busy = {}
        scripts = set()  # Script jobs: no model, no slot, no context
        niced=None  # (low priority?, llama-server pid) last applied
        last = time.time()
        signal=store.S/'queue.signal'
        signal.touch()
        try:
            while True:
                try:
                    draining=(store.S/RESTART).exists()
                    scripts = {f for f in scripts if not f.done()}
                    if draining and not any(not f.done() for f in busy):
                        if scripts:
                            # Only script jobs remain. They need no model, so hand over now instead of holding the
                            # queue for hours: stop the model, free the lock and port, then wait for them here.
                            engine.stop()
                            write(store.S/'engine.json',dict(loaded=None,heartbeat=time.time(),stopped=True,code=version.running(),
                                                              handed_off_scripts=len(scripts)))
                            handed_off=True
                            held.close()
                            wait_all(scripts)
                        else:
                            (store.S/RESTART).unlink(missing_ok=True)
                        break
                    if exit_when_idle and not busy and not scripts and not any(
                        psutil.pid_exists(int(p.stem)) for p in store.S.glob('*.client') if p.stem.isdigit()
                    ) and not any(t['status']=='queued' for t in tasks()):
                        break
                    busy = {f:v for f,v in busy.items() if not f.done()}
                    if not busy:
                        before=tuning()
                        if refresh_settings() or any(before[k]!=CFG[k] for k in ('slots','context_pool','max_context')):
                            engine.stop()
                    mode = read(store.S/'profile.json','auto')
                    owner=pause.mode()
                    engine.hold(owner=='pause')
                    wanted=(owner!='normal',engine.proc.pid if engine.proc and engine.proc.poll() is None else None)
                    if wanted!=niced:
                        for process in (psutil.Process(),*([psutil.Process(wanted[1])] if wanted[1] else [])):
                            try:
                                pause.priority(process,wanted[0])
                            except psutil.Error:
                                pass
                        niced=wanted
                    if not busy and engine.key:
                        queue=comfy() if engine.key[1]=='gpu' else None
                        if time.time()-last>300 or (engine.key[1]=='gpu' and (
                                mode=='creative' or training_busy() or queue or (mode=='auto' and queue is not None))):
                            engine.stop()
                    write(store.S/'engine.json',dict(loaded=engine.key,heartbeat=time.time(),direct=True,provider_port=provider,
                                              settings=tuning(),code=version.running(),pid=os.getpid(),draining=draining,
                                              owner_mode=owner,suspended=engine.suspended,
                                              reserved_context=sum(busy.values()),pool=CFG['context_pool']))
                    revision=signal.stat().st_mtime_ns
                    blocked=None
                    # While draining for a restart, start nothing new. The next worker takes the queue.
                    rows=order(tasks())
                    if draining:
                        # Agent jobs wait for the new worker; say so instead of showing a silent queue. Script jobs need
                        # no model, so they still start here and are handed over with the others.
                        for t in rows:
                            if t['status']=='queued' and not t.get('script'):
                                waiting(t,'Worker restarting onto new code: starts when the running agent jobs finish')
                        rows=[t for t in rows if t.get('script')]
                    if owner=='pause':
                        # The owner needs the CPU: start nothing. Queued work keeps its place; running agents wait
                        # at their next model request, which the suspended server could not answer anyway.
                        for t in rows:
                            if t['status']=='queued':
                                waiting(t,'Paused by the owner: starts when LAI is resumed')
                        rows=[]
                    # Script jobs of any worker count, including one still finishing after a handover.
                    running_scripts=sum(1 for r in rows if r['status']=='running' and r.get('script'))
                    for t in rows:
                        if t['status']!='queued':
                            continue
                        if (folder(t['id'])/'cancel').exists():
                            fail(t,InterruptedError())
                            save(t)
                            continue
                        if t.get('after'):
                            # A follow-up task starts once every job its earlier step queued has ended.
                            open_jobs=[i for i in t['after'] if (read(folder(i)/'task.json') or {}).get('status') in ('queued','running')]
                            if open_jobs:
                                waiting(t,'Waiting for the jobs its earlier step queued: '+', '.join(i[:8] for i in open_jobs))
                                continue
                        if t.get('script'):
                            if max(len(scripts),running_scripts)>=script_slots():
                                waiting(t,'All script slots occupied')
                                continue
                            if comfy_script(t) and training_busy():
                                # Its ComfyUI calls would be refused while a training run holds the GPU: start it
                                # once the lock is gone instead of failing it now.
                                waiting(t,'Waiting for GPU training to finish: this job uses ComfyUI')
                                continue
                            t.pop('queue_reason',None)
                            t.update(status='running',start=time.time(),device='docker',worker_pid=os.getpid(),
                                     allocation_reason='Script job, no model')
                            save(t)
                            scripts.add(pool.submit(run,t))
                            running_scripts+=1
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
                                t.update(status='running',start=time.time(),device='comfyui',worker_pid=os.getpid(),
                                         allocation_reason='Approved workflow, GPU training lock absent')
                                save(t)
                                busy[pool.submit(run,t)] = 0
                                continue
                            t['context'] = context_for(t['role'],t.get('context'))
                            if sum(busy.values())+t['context']>CFG['context_pool']:
                                blocked='Waiting for free context tokens'
                                waiting(t,blocked)
                                continue
                            fallback=None if rendering else vision_fallback(t,mode,engine.key)
                            if fallback:
                                key,name=fallback_for(t)
                                t['model_fallback']=dict(requested=t['model'],model=name,reason=fallback)
                                if key=='agent_fallback':
                                    t['model_fallback']['warning']=WEAK_FALLBACK.format(model=name,requested=t['model'])
                                t['model']=t['model_fallback']['model']
                                save(t)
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
                            t.pop('memory_wait_since',None)
                            busy[pool.submit(run,t)] = t['context']
                        except Shortage as error:
                            if not memory_wait(t,error):
                                fail(t,error)
                                save(t)
                        except Exception as error:
                            fail(t,error)
                            save(t)
                    if busy or scripts:
                        last=time.time()
                    # React quickly to new work without re-reading all task records every 100 ms.
                    for _ in range(10):
                        if signal.stat().st_mtime_ns!=revision or any(f.done() for f in [*busy,*scripts]):
                            break
                        time.sleep(.1)
                except Exception:
                    # One bad pass (a record read mid-write, a transient OS error) must never take the worker down:
                    # its exit would stop the model server under every running task.
                    traceback.print_exc()
                    time.sleep(1)
        finally:
            engine.stop()
            if not handed_off:  # after a handover, engine.json belongs to the next worker
                write(store.S/'engine.json',dict(loaded=None,heartbeat=time.time(),stopped=True,code=version.running()))

