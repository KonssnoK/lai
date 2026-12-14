"""Shared helpers with no LAI module dependencies: redaction, Git and path safety."""
import fnmatch
import re
import subprocess as sp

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
