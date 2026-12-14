"""Task records under state/: atomic JSON files, the queue lock and saved settings."""
import json
import re
import sys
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
    return json.loads(path.read_text('utf8')) if path.exists() else default


def folder(task_id):
    if not isinstance(task_id,str) or not TASK_ID.fullmatch(task_id):
        raise ValueError('Invalid task ID')
    return S/task_id


def save(task):
    write(folder(task['id'])/'task.json',task)


def tasks():
    records=[]
    for path in S.glob('*/task.json'):
        if not TASK_ID.fullmatch(path.parent.name):
            continue
        try:
            row=read(path)
        except FileNotFoundError:
            continue  # Dashboard removed a finished record during the scan.
        if row and row.get('id')==path.parent.name:
            records.append(row)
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
        if sum(t['status'] in ('queued','running') for t in rows)>=CFG['queue_limit']:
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

