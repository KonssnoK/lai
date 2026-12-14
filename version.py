"""Identify the code a process runs, so clients can tell when a worker or MCP server is older than the checkout."""
import hashlib
import subprocess as sp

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


def warnings(worker):
    """Short notices for tool results, without the git call status() makes."""
    now=fingerprint()
    notes=[]
    if RUNNING['fingerprint']!=now:
        notes.append('This LAI MCP server runs older code than the checkout. Reconnect or restart the MCP client.')
    running=bool(worker) and not worker.get('stale') and not worker.get('stopped')
    if running and (worker.get('code') or {}).get('fingerprint')!=now:
        notes.append('The LAI worker runs older code than the checkout. Call restart_worker.')
    return notes


def status(worker):
    """Compare the checkout with this process and with the worker's engine.json record (None when no worker runs)."""
    checkout=current()
    running=bool(worker) and not worker.get('stale') and not worker.get('stopped')
    code=worker.get('code') if running else None
    return dict(checkout=checkout,mcp_server=RUNNING,worker=code,worker_running=running,
                restart_needed=dict(
                    # Workers from before version stamping report no code and are always older than the checkout.
                    worker=running and (not code or code['fingerprint']!=checkout['fingerprint']),
                    mcp_server=RUNNING['fingerprint']!=checkout['fingerprint']),
                guidance='Call restart_worker to reload the worker. Restart or reconnect the MCP client to reload its server.')
