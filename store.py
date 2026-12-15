"""Task records under state/: atomic JSON files, the queue lock and saved settings."""
import json
import os
import re
import sys
import threading
import time
import uuid

from filelock import FileLock

from engine import CFG, ROOT, S, efforts, refresh_catalog, validate_tuning

TASK_ID=re.compile('[a-f0-9]{32}')
_settings_error=None


def refresh_settings():
    """Apply saved dashboard settings. Keep the last valid values if the file is unusable."""
    global _settings_error
    if S!=ROOT/'state':
        return
    changed=refresh_catalog()
    try:
        settings=read(S/'dashboard-settings.json')
        if settings:
            CFG.update(validate_tuning(settings))
        _settings_error=None
    except (OSError,ValueError,TypeError,KeyError) as error:
        message=f'Ignoring state/dashboard-settings.json: {error}'
        if message!=_settings_error:
            # stderr only: stdout carries the MCP protocol.
            print(message,file=sys.stderr,flush=True)
            _settings_error=message
    return changed


def write(path,data):
    tmp = path.with_suffix('.'+uuid.uuid4().hex)
    tmp.write_text(json.dumps(data),encoding='utf8')
    for _ in range(50):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            time.sleep(.02)
    raise RuntimeError('State busy')


def read(path,default=None):
    for attempt in range(50):
        try:
            return json.loads(path.read_text('utf8')) if path.exists() else default
        except PermissionError:
            # Windows refuses a read while another thread replaces the file. It clears within milliseconds.
            if attempt==49:
                raise
            time.sleep(.02)


def folder(task_id):
    if not isinstance(task_id,str) or not TASK_ID.fullmatch(task_id):
        raise ValueError('Invalid task ID')
    return S/task_id


def save(task):
    write(folder(task['id'])/'task.json',task)


# Record text by path, reused while the file's (inode, mtime, size) is unchanged. Writes replace the file atomically.
_text_cache={}
_cache_lock=threading.Lock()


def _read_text(path):
    for attempt in range(50):
        try:
            with open(path,encoding='utf8') as f:
                return f.read()
        except PermissionError:
            if attempt==49:
                raise
            time.sleep(.02)


def tasks():
    """All task records, oldest first. Each call returns fresh dicts that callers may change."""
    records=[]
    seen=set()
    try:
        entries=list(os.scandir(S))
    except FileNotFoundError:
        return []
    for entry in entries:
        if not TASK_ID.fullmatch(entry.name):
            continue
        path=os.path.join(entry.path,'task.json')
        cached=None
        try:
            info=os.stat(path)
            key=(info.st_ino,info.st_mtime_ns,info.st_size)
            cached=_text_cache.get(path)
            if cached and cached[0]==key:
                text=cached[1]
            else:
                text=_read_text(path)
                with _cache_lock:
                    _text_cache[path]=(key,text)
        except (FileNotFoundError,NotADirectoryError):
            continue  # Dashboard removed a finished record during the scan.
        except PermissionError:
            # Still being replaced: use the previous text if there is one, else pick it up next scan.
            if not cached:
                continue
            text=cached[1]
        seen.add(path)
        row=json.loads(text)
        if row and row.get('id')==entry.name:
            records.append(row)
    with _cache_lock:
        for path in _text_cache.keys()-seen:
            _text_cache.pop(path,None)
    return sorted(records,key=lambda t:t['created'])


def chat_index(rows):
    """Map prompt turns, including old records and branches, to their first turn."""
    roots={}
    for row in rows:
        if row.get('direct'):
            roots[row['id']]=roots.get(row.get('parent_id'),row['id'])
    return roots


def enqueue(project,goal,role,model,context,reasoning_effort,exchange=None,pending=None,**extra):
    """Create a queued record. An IDE exchange is registered in pending before the worker can see the task."""
    allowed=['off'] if extra.get('workflow') else efforts(model)
    if reasoning_effort not in allowed:
        raise ValueError('Supported reasoning effort: '+', '.join(allowed))
    with FileLock(S/'queue.lock'):
        rows=tasks()
        # LAI's own internal jobs (the vision step's batch) and jobs an agent task queued (capped per task) never fill
        # the queue that clients share.
        if not extra.get('internal') and not extra.get('spawned_by') and sum(
                t['status'] in ('queued','running') and not t.get('internal') and not t.get('spawned_by') for t in rows)>=CFG['queue_limit']:
            raise ValueError('Queue full')
        if extra.get('parent_id'):
            root=chat_index(rows)[extra['parent_id']]
            if (folder(root)/'archived').exists():
                raise ValueError('Restore this chat from Tasks before continuing')
        uid = uuid.uuid4().hex
        folder(uid).mkdir()
        record=dict(id=uid,project=project,role=role,model=model,goal=goal,created=time.time(),
                  status='queued',context=context,tokens=0,summary='',modified=[],validation=[],artifacts=[],
                  issues=[],confidence='unverified',escalation=None,reasoning_effort=reasoning_effort,**extra)
        if exchange is not None:
            pending[uid]=exchange
        try:
            save(record)
        except Exception:
            if exchange is not None:
                pending.pop(uid,None)
            raise
        (S/'queue.signal').touch()
    return uid

