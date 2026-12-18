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
from engine import project_root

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
                isinstance(p,str) and 0<len(p)<=200 and (not p.startswith(('/','\\')) or (key=='read' and p.startswith('/live/')))
                and ':' not in p and '\\' not in p and '..' not in p.split('/') for p in items)):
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
            if denied(project,pattern) or denied(project,pattern.split('/',3)[-1]):
                raise ValueError(f'{pattern} is on the deny list and cannot be granted')
            if pattern.startswith('/live/') and pattern.split('/')[2] not in (project.get('live_mounts') or {}):
                raise ValueError(f'{pattern}: this project has no live mount of that name')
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


def live_path(project,name):
    """Host path for /live/<alias>/<relative path>, which must stay inside that live mount."""
    parts=name.split('/') if isinstance(name,str) else []
    mounts=project.get('live_mounts') or {}
    if len(parts)<4 or parts[:2]!=['','live'] or parts[2] not in mounts or any(x in ('','.','..') for x in parts[3:]):
        raise ValueError('reference must be a /live/<alias>/... path of a live mount')
    root=project_root(mounts[parts[2]]).resolve()
    path=(root/'/'.join(parts[3:])).resolve()
    if root not in path.parents or not path.is_file():
        raise ValueError('reference not found inside the live mount: '+name)
    return path


def live_listing(project,task,name,limit=300):
    """The entries of a /live/<alias>/<folder> this agent task may read, as /live paths (folders end in /)."""
    parts=name.rstrip('/').split('/') if isinstance(name,str) else []
    mounts=project.get('live_mounts') or {}
    if len(parts)<3 or parts[:2]!=['','live'] or parts[2] not in mounts or any(x in ('','.','..') for x in parts[3:]):
        raise ValueError('list a /live/<alias>/<folder> of a live mount: '+', '.join('/live/'+a for a in sorted(mounts)))
    root=project_root(mounts[parts[2]]).resolve()
    folder=(root/'/'.join(parts[3:])).resolve()
    if (folder!=root and root not in folder.parents) or not folder.is_dir():
        raise ValueError(f'{name} is not a folder inside the live mount')
    grant=((task.get('access') or {}).get('granted') or {}).get('read',[])
    patterns=[q for p in grant if p.startswith('/live/') for q in (p,p.rstrip('/')+'/*')]
    base='/'.join(parts)
    out=[]
    for entry in sorted(folder.iterdir(),key=lambda e:e.name):
        if entry.is_symlink():
            continue
        path=f'{base}/{entry.name}'
        probe=path+'/x' if entry.is_dir() else path
        if matches(probe,patterns) and not denied(project,probe.split('/',3)[-1]):
            out.append(path+('/' if entry.is_dir() else ''))
            if len(out)>=limit:
                out.append(f'... (first {limit} entries)')
                break
    return out


def live_alias(project,repo,name):
    """The /live/<alias>/... path of a checkout file when one of the project's live mounts holds it, else None.
    The deepest mount wins, so a mount of the whole working tree serves whatever narrower mounts do not."""
    target=(repo/name).resolve()
    best=None
    for alias,spec in (project.get('live_mounts') or {}).items():
        if not isinstance(spec,dict) or not spec.get('path'):
            continue
        root=project_root(spec).resolve()
        if root in target.parents and (best is None or len(root.parts)>len(best[1].parts)):
            best=(alias,root)
    if not best:
        return None
    return f'/live/{best[0]}/'+target.relative_to(best[1]).as_posix()


def live_readable(project,task,name):
    """Host path of a /live/<alias>/... file this agent task may read: its granted read patterns must cover it."""
    grant=((task.get('access') or {}).get('granted') or {}).get('read',[])
    # A granted folder covers everything under it, as a folder named in a goal is meant to.
    patterns=[q for p in grant if p.startswith('/live/') for q in (p,p.rstrip('/')+'/*')]
    if not matches(name,patterns) or denied(project,name.split('/',3)[-1]):
        raise ValueError(f'{name} is not in this task\'s read access, and access cannot be added while the task runs. '
                         'Work with the granted files; if this one is essential, finish and report that the task needs '
                         f'access={{"read": ["{name}"]}} at submit.')
    return live_path(project,name)
