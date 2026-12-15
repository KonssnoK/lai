"""Apply the task retention policy from docs/AGENTS.md. Previews by default; --apply changes files.

Task records, patches and generated artifacts are kept. Logs, Git worktrees and validation
snapshots are removed once they are old enough. Before a worktree with unsaved edits is removed,
those edits are saved to recovered.patch in the task folder.
"""
import argparse
from dataclasses import dataclass
import json
import shutil
import subprocess as sp
import time
from pathlib import Path

import store
from common import git

DAY=86400
FINISHED=('passed','rejected','escalated','cancelled')


@dataclass
class Policy:
    log_days: float = 30
    passed_hours: float = 24
    failed_days: float = 7


@dataclass
class Action:
    task_id: str
    kind: str  # log, validation, worktree
    path: Path
    reason: str


def finished_at(task,folder):
    if task.get('ended'):
        return task['ended']
    if task.get('start') and task.get('seconds') is not None:
        return task['start']+task['seconds']
    return task.get('created') or folder.stat().st_mtime


def plan(state,policy=Policy(),now=None):
    """List what the policy would remove. Active tasks and unknown folders are never touched."""
    now=time.time() if now is None else now
    actions=[]
    for folder in sorted(p for p in state.iterdir() if p.is_dir() and store.TASK_ID.fullmatch(p.name)):
        if folder.is_symlink():
            continue
        record=folder/'task.json'
        try:
            task=json.loads(record.read_text('utf8')) if record.exists() else None
        except (OSError,ValueError):
            continue
        if task is None:
            # The dashboard deletes the record but keeps other files. Treat leftovers as failed work.
            status,age='deleted',now-folder.stat().st_mtime
        elif task.get('status') in FINISHED:
            status,age=task['status'],now-finished_at(task,folder)
        else:
            continue
        uid=folder.name
        log=folder/'trace.jsonl'
        if log.is_file() and age>=policy.log_days*DAY:
            actions.append(Action(uid,'log',log,f'{status} {age/DAY:.0f} days ago'))
        validation=folder/'validation'
        if validation.is_dir() and not validation.is_symlink():
            actions.append(Action(uid,'validation',validation,'task finished'))
        tree=folder/'tree'
        if (tree/'.git').is_file():
            limit=policy.passed_hours*3600 if status=='passed' else policy.failed_days*DAY
            if age>=limit:
                actions.append(Action(uid,'worktree',tree,f'{status} {age/3600:.0f} hours ago'))
    return actions


def owner(tree):
    """The main checkout that registered this worktree, or None if it no longer exists."""
    try:
        common=Path(git(tree,'rev-parse','--path-format=absolute','--git-common-dir').strip())
    except (sp.CalledProcessError,OSError):
        return None
    root=common.parent
    return root if (root/'.git').exists() else None


def written(task):
    """Files a task is known to have written. They may be git-ignored, so status alone would not show them."""
    task=task or {}
    names=set(task.get('modified') or [])|set(task.get('partial') or [])|set((task.get('progress') or {}).get('changed') or [])
    return sorted(n for n in names if isinstance(n,str))


def remove_worktree(tree,names=()):
    """Remove a task's worktree. Edits not already in change.patch or partial.patch are saved to recovered.patch."""
    folder=tree.parent
    repo=owner(tree)
    try:
        dirty=git(tree,'status','--porcelain','--untracked-files=all').strip() if repo else ''
    except sp.CalledProcessError:
        dirty=''
    names=[n for n in names if (tree/n).is_file()]
    if (dirty or names) and not (folder/'change.patch').exists() and not (folder/'partial.patch').exists():
        try:
            git(tree,'add','-A')
            if names:
                git(tree,'add','-f','--',*names)
            diff=git(tree,'diff','--cached','--binary','--no-ext-diff','--no-textconv')
        except sp.CalledProcessError:
            diff=''
        if diff:
            (folder/'recovered.patch').write_text(diff,encoding='utf8')
    if repo:
        git(repo,'worktree','remove','--force',str(tree))
        git(repo,'worktree','prune')
    else:
        shutil.rmtree(tree)


def release(task,folder):
    """Remove a finished task's worktree right away: later steps (retry, follow-ups, chats) use its saved patches,
    never the tree, and a tree left behind is one more entry in the project's `git worktree list`."""
    tree=folder/'tree'
    if (tree/'.git').is_file():
        remove_worktree(tree,written(task))


def apply(actions):
    done,errors=[],[]
    for action in actions:
        try:
            if action.kind=='log':
                action.path.unlink(missing_ok=True)
            elif action.kind=='validation':
                shutil.rmtree(action.path)
            else:
                remove_worktree(action.path,written(store.read(action.path.parent/'task.json')))
            done.append(action)
        except (OSError,sp.CalledProcessError) as error:
            errors.append((action,error))
    return done,errors


def size(path):
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob('*') if p.is_file() and not p.is_symlink())


def main(argv):
    parser=argparse.ArgumentParser(prog='lai.cmd cleanup',description=__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--apply',action='store_true',help='Remove the listed files. Without it, only preview.')
    parser.add_argument('--log-days',type=float,default=30)
    parser.add_argument('--passed-hours',type=float,default=24)
    parser.add_argument('--failed-days',type=float,default=7)
    args=parser.parse_args(argv)
    actions=plan(store.S,Policy(args.log_days,args.passed_hours,args.failed_days))
    total=0
    for a in actions:
        bytes_=size(a.path)
        total+=bytes_
        print(f'{a.kind:10} {a.task_id}  {bytes_/2**20:8.1f} MiB  {a.reason}')
    print(f'{len(actions)} items, {total/2**20:.1f} MiB')
    if not args.apply:
        if actions:
            print('Preview only. Run again with --apply to remove them.')
        return 0
    done,errors=apply(actions)
    for action,error in errors:
        print(f'Failed {action.kind} {action.task_id}: {error}')
    print(f'Removed {len(done)} of {len(actions)} items')
    return 1 if errors else 0
