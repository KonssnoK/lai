"""Shared helpers with no LAI module dependencies: redaction, Git and path safety."""
import fnmatch
import re
import subprocess as sp
import time

SECRET = re.compile(r'(?i)private key|(?:password|passwd|secret|api[_-]?key|token|authorization)\s*["\x27]?\s*[:=]|sk-[\w-]{15,}|gh[pousr]_\w{15,}|AKIA[A-Z0-9]{16}|eyJ[\w-]+\.[\w-]+\.|://[^/\s]+:[^/\s]+@')
BLOCK = re.compile(r'(?i)(^|/)(\.git|\.env|\.ssh|\.aws|\.npmrc|credentials|secrets?|id_rsa)|\.(key|pem|pfx|kdbx)$')


def clean(value):
    return '\n'.join('[redacted]' if SECRET.search(line) else line for line in str(value).splitlines())


def git(path,*args):
    return sp.check_output(['git','-c','core.hooksPath=NUL','-C',path,*args],
                           stderr=sp.PIPE,timeout=60).decode('utf8')


def matches(name,patterns):
    return any(fnmatch.fnmatchcase(name,p) for p in patterns)


def safe(root,name):
    if not re.fullmatch(r'[\w./ @+-]{1,220}',name) or BLOCK.search(name):
        return False
    if any(not p or p.endswith((' ','.')) for p in name.split('/')):
        return False
    path = root/name
    return path.resolve().is_relative_to(root) and not path.is_symlink() and not path.is_dir()



def regular(repo,name):
    if not safe(repo,name):
        return False
    current=repo
    for part in name.split('/'):
        current=current/part
        if current.is_reserved() or current.is_symlink() or current.is_junction():
            return False
    return True


def account(task,usage,timing=None):
    """Add one model call to a task. new_tokens counts work the model actually did: prompt tokens not served
    from llama.cpp's cache, plus generated tokens. tokens keeps the full total for older readers."""
    cached=(usage.get('prompt_tokens_details') or {}).get('cached_tokens')
    if cached is None:
        cached=(timing or {}).get('cache_n',0)
    cached=min(cached or 0,usage.get('prompt_tokens',usage['total_tokens']))
    task['tokens']=task.get('tokens',0)+usage['total_tokens']
    task['generated_tokens']=task.get('generated_tokens',0)+usage.get('completion_tokens',0)
    task['cached_tokens']=task.get('cached_tokens',0)+cached
    task['new_tokens']=task.get('new_tokens',0)+usage['total_tokens']-cached


UNCAPPED_SLICE=3600  # With no time cap, one inference or command still gets at most this many seconds


def task_clock(task,folder,limit):
    """Time left for a task. Time spent waiting for an owner's approval (paused_seconds) is not counted.
    A limit of 0 means no cap: cancellation still works, and each call gets UNCAPPED_SLICE seconds.
    Time the owner paused LAI (pause.py) is not counted either."""
    import pause  # the one LAI dependency, imported late so the helpers above stay importable on their own
    end=time.monotonic()+limit
    base=task.get('paused_seconds',0)+pause.total()
    def remaining():
        if (folder/'cancel').exists():
            raise InterruptedError()
        if not limit:
            return UNCAPPED_SLICE
        left=end+task.get('paused_seconds',0)+pause.total()-base-time.monotonic()
        if left<=0:
            raise TimeoutError()
        return left
    return remaining
