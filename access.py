"""Per-task access: a client asks for the paths a task needs, within a ceiling the owner sets per project.

Project configuration (all optional):

    "access": {"read": ["*"], "write": ["*"], "deny": ["private/*"]}

`read` and `write` are the most any task may be granted without asking. A request inside them is granted
when the task is submitted. A request beyond them waits for a one-time owner approval in the dashboard when
the task starts. Without an `access` entry the ceiling is the project's own `files` and `editable` patterns,
so every extra path needs approval. Write grants apply to worktree tasks only, which produce a patch. Live edits
and installs keep their own approvals. The deny list, plus the built-in one below, always wins.
"""
from common import matches

# Never readable or writable, whatever a request or ceiling says.
DENY=['.git/*','.git','*.env','.env*','*/.env*','*.pem','*.key','*.p12','*.pfx','*id_rsa*','*id_ed25519*',
      '*secret*','*Secret*','*SECRET*','*credential*','*Credential*','*password*','*token*.json']
MAX_PATTERNS=32


def validate(request):
    """Normalise a client's access request: {"read": [...], "write": [...]} of relative patterns."""
    if request is None:
        return {}
    if not isinstance(request,dict) or set(request)-{'read','write'}:
        raise ValueError('access must be {"read": [patterns], "write": [patterns]}')
    clean={}
    for key in ('read','write'):
        items=request.get(key) or []
        if (not isinstance(items,list) or len(items)>MAX_PATTERNS or not all(
                isinstance(p,str) and 0<len(p)<=200 and not p.startswith(('/','\\')) and ':' not in p and '\\' not in p
                and '..' not in p.split('/') for p in items)):
            raise ValueError(f'access.{key} must be up to {MAX_PATTERNS} relative patterns such as "planning/*.md"')
        if items:
            clean[key]=sorted(set(items))
    return clean


def ceiling(project):
    spec=project.get('access') or {}
    return dict(read=spec.get('read',project.get('files',[])),write=spec.get('write',project.get('editable',[])))


def denied(project,name):
    return matches(name,DENY+list((project.get('access') or {}).get('deny',[])))


def covered(pattern,allowed):
    """True when every path the pattern can match is inside one of the allowed patterns (fnmatch on the pattern)."""
    return matches(pattern,allowed)


def resolve(project,request):
    """Split a request into what the ceiling grants now and what needs the owner. Denied patterns are refused."""
    top=ceiling(project)
    granted,pending={},{}
    for key in ('read','write'):
        for pattern in request.get(key,[]):
            if denied(project,pattern):
                raise ValueError(f'{pattern} is on the deny list and cannot be granted')
            # Writing implies reading the same file.
            inside=covered(pattern,top[key]) and (key=='read' or covered(pattern,top['read']) or covered(pattern,top['write']))
            (granted if inside else pending).setdefault(key,[]).append(pattern)
    return granted,pending


def effective(project,task):
    """The project as this task sees it: its files and editable patterns widened by the granted access."""
    grant=(task.get('access') or {}).get('granted') or {}
    if not grant:
        return project
    read,write=grant.get('read',[]),grant.get('write',[])
    view=dict(project,files=[*project.get('files',[]),*read,*write])
    if task.get('mode','worktree')=='worktree':
        view['editable']=[*project.get('editable',[]),*write]
    return view
