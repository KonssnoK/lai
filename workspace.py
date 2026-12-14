"""Registered workspaces. Live jobs edit a private snapshot until final approval."""
import os
from pathlib import Path
import subprocess
import tempfile

from filelock import FileLock
from permissions import review

MODES=('read_only','workspace_write','worktree')


def validate(mode,tools):
    if mode not in MODES:
        raise ValueError('Unknown workspace mode')
    if mode!='worktree' and any(n=='host_python' or n.startswith('mcp_') for n in tools):
        raise ValueError('Live workspaces do not support host tools')


def regular(repo,name):
    from agent import safe
    if not safe(repo,name):
        return False
    current=repo
    for part in name.split('/'):
        current=current/part
        if current.is_reserved() or current.is_symlink() or current.is_junction():
            return False
    return True


def snapshot(repo,root,project):
    from agent import git,matches,SECRET
    before={}
    total=0
    if Path(git(repo,'rev-parse','--show-toplevel').strip()).resolve()!=repo:
        raise RuntimeError('Live workspace must be the registered Git root')
    for name in git(repo,'ls-files','-z','--cached','--others','--exclude-standard').split('\0'):
        if not name or not matches(name,project['files']) or not regular(repo,name):
            continue
        src=repo/name
        if not src.is_file() or src.stat().st_size>=512000:
            continue
        data=src.read_bytes()
        try:
            if b'\0' in data or SECRET.search(data.decode('utf8')):
                continue
        except UnicodeError:
            continue
        total+=len(data)
        if total>64*1024**2:
            raise RuntimeError('Live snapshot exceeds 64 MiB. Narrow project files.')
        dest=root/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(data)
        before[name]=data
    return before


def unchanged(repo,name,old):
    path=repo/name
    if not regular(repo,name):
        raise RuntimeError('Unsafe live path: '+name)
    if old is None:
        # A tracked deletion or ignored path must not be recreated by a new-file write.
        for args in (['ls-files','--error-unmatch','--',name],['check-ignore','--',name]):
            if subprocess.run(['git','-C',repo,*args],capture_output=True,timeout=10).returncode!=1:
                raise RuntimeError('Unavailable live path: '+name)
        if not path.exists():
            return
    elif path.is_file() and path.stat().st_size==len(old) and path.read_bytes()==old:
        return
    raise RuntimeError('Live file changed. Retry with a fresh snapshot: '+name)


def publish(task,folder,repo,root,before,changed,save,remaining):
    edits={name:(root/name).read_bytes() for name in sorted(changed)}
    for name in edits:
        unchanged(repo,name,before.get(name))
    review(task,folder,save,remaining,'live_edit',dict(workspace=str(repo),
           files=[dict(path=n,before=before[n].decode() if n in before else None,
                       after=data.decode()) for n,data in edits.items()]))
    with FileLock(folder.parent/'workspace.lock',timeout=5):
        remaining()
        for name in edits:
            unchanged(repo,name,before.get(name))
        written=[]
        try:
            for name,data in edits.items():
                write_one(repo,name,data,before.get(name))
                written.append(name)
        except BaseException:
            rollback(repo,written,edits,before)
            raise
        task['modified'].extend(written)


def write_one(repo,name,data,old):
    dest=repo/name
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as f:
        tmp=Path(f.name)
    try:
        tmp.write_bytes(data)
        unchanged(repo,name,old)
        if old is not None:
            os.chmod(tmp,dest.stat().st_mode)
            tmp.replace(dest)
        else:
            # Exclusive creation even if an editor just saved a new file.
            os.link(tmp,dest)
    finally:
        tmp.unlink(missing_ok=True)


def rollback(repo,written,edits,before):
    """Undo a partial publish. Leave any file someone changed after LAI wrote it."""
    for name in reversed(written):
        path=repo/name
        try:
            if not path.is_file() or path.read_bytes()!=edits[name]:
                continue
            if name in before:
                path.write_bytes(before[name])
            else:
                path.unlink()
        except OSError:
            continue
