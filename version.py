"""Identify the code a process runs, so clients can tell when a worker or MCP server is older than the checkout."""
import hashlib
import subprocess as sp
import sys

from pathlib import Path

from engine import ROOT

_cache={}


def files():
    # Web assets are left out: the dashboard reads them from disk on each request, so changing them never
    # needs a worker or MCP restart.
    return sorted([*ROOT.glob('*.py'),ROOT/'config.json'])


def fingerprint():
    """Hash of the runtime modules and config.json. Uncommitted edits change it too."""
    key=tuple((p.name,p.stat().st_mtime_ns,p.stat().st_size) for p in files() if p.is_file())
    if key not in _cache:
        digest=hashlib.sha256()
        for path in files():
            if path.is_file():
                digest.update(path.relative_to(ROOT).as_posix().encode()+b'\0'+path.read_bytes()+b'\0')
        _cache.clear()
        _cache[key]=digest.hexdigest()[:12]
    return _cache[key]


def commit():
    try:
        return sp.run(['git','-C',ROOT,'rev-parse','--short','HEAD'],capture_output=True,text=True,timeout=5).stdout.strip() or None
    except (OSError,sp.SubprocessError):
        return None


def current():
    return dict(commit=commit(),fingerprint=fingerprint())


# What this process loaded at startup.
RUNNING=current()
MODULES=None  # file name -> hash of each runtime file this process loaded, taken once by running()


def _hash(path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    except OSError:
        return None


def running():
    """RUNNING plus the hashes of the checkout modules this process imported (and config.json). Call it once the
    process has finished importing: a process is behind only when one of those files changed, not on any commit."""
    global MODULES
    if MODULES is None:
        names={Path(m.__file__).name for m in list(sys.modules.values())
               if getattr(m,'__file__',None) and Path(m.__file__).parent==ROOT and m.__file__.endswith('.py')}
        MODULES={name:_hash(ROOT/name) for name in sorted(names|{'config.json'})}
    return dict(RUNNING,modules=MODULES)


def behind(code):
    """Whether a process with this code record runs older code than the checkout. Records with module hashes compare
    only the files that process loaded; older records compare the whole fingerprint."""
    if not code:
        return True
    if code.get('modules'):
        return any(_hash(ROOT/name)!=digest for name,digest in code['modules'].items())
    return code.get('fingerprint')!=fingerprint()


def changed(code):
    """Names of the loaded files that changed since the process started (empty for older records)."""
    return [name for name,digest in (code or {}).get('modules',{}).items() if _hash(ROOT/name)!=digest]


def own():
    return dict(RUNNING,modules=MODULES) if MODULES else RUNNING


def warnings(worker):
    """Short notices for tool results, without the git call status() makes."""
    notes=[]
    if behind(own()):
        notes.append('This LAI MCP server runs older code than the checkout. Reconnect or restart the MCP client.')
    running=bool(worker) and not worker.get('stale') and not worker.get('stopped')
    if running and behind(worker.get('code')):
        notes.append('The LAI worker runs older code than the checkout. Call restart_worker.')
    return notes


def status(worker):
    """Compare the checkout with this process and with the worker's engine.json record (None when no worker runs)."""
    checkout=current()
    running=bool(worker) and not worker.get('stale') and not worker.get('stopped')
    code=worker.get('code') if running else None
    brief=lambda c:{k:v for k,v in c.items() if k!='modules'} if c else c
    return dict(checkout=checkout,mcp_server=RUNNING,worker=brief(code),worker_running=running,
                restart_needed=dict(
                    # Workers from before version stamping report no code and are always older than the checkout.
                    worker=running and behind(code),
                    mcp_server=behind(own())),
                guidance='Call restart_worker to reload the worker. Restart or reconnect the MCP client to reload its server.')


def stamp(path,kind):
    """Write this process's code version into its client marker, so others can see which clients are behind."""
    import json
    import os
    import time
    import psutil
    client=None
    try:
        process=psutil.Process()
        for ancestor in process.parents():
            if not ancestor.name().lower().startswith('python'):
                client=dict(pid=ancestor.pid,name=ancestor.name())
                break
    except psutil.Error:
        pass
    path.write_text(json.dumps(dict(pid=os.getpid(),kind=kind,started=time.time(),client=client,**running())),encoding='utf8')


def clients(state):
    """Live LAI processes from their state/<pid>.client markers, each with its code version and whether it is behind
    the checkout. Markers of processes that are gone are removed."""
    import json
    import psutil
    out=[]
    for marker in sorted(state.glob('*.client')):
        if not marker.stem.isdigit():
            continue
        pid=int(marker.stem)
        try:
            data=json.loads(marker.read_text('utf8') or '{}')
        except (OSError,ValueError):
            data={}
        try:
            created=psutil.Process(pid).create_time() if psutil.pid_exists(pid) else None
            # A reused pid belongs to a process younger than the marker (stamped start, or the file's own time).
            alive=created is not None and created<=(data.get('started') or marker.stat().st_mtime)+5
        except psutil.Error:
            alive=False
        if not alive:
            marker.unlink(missing_ok=True)  # the process ended without removing it, or the pid was reused
            continue
        if data.get('fingerprint'):
            current=not behind(data)
        else:
            # A marker from before stamping holds no version: the process is current if it started after the newest
            # runtime file changed.
            current=created>max(f.stat().st_mtime for f in files() if f.is_file())
        out.append(dict(pid=pid,kind=data.get('kind','unknown'),started=data.get('started') or created,client=data.get('client'),
                        commit=data.get('commit'),current=current,changed=changed(data)))
    return out
