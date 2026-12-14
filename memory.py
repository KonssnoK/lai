"""Bounded, local project records. No IDE transcripts, executable instructions or global recall."""
from contextlib import contextmanager, closing
import hashlib
import heapq
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import time
import uuid

import engine


def scope(project):
    spec=engine.CFG['projects'].get(project)
    if not spec:
        raise ValueError('Choose a registered project')
    identity=[project,str(engine.project_root(spec)),spec.get('files',[])]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


@contextmanager
def database(state):
    days=engine.CFG.get('memory_days',30)
    if type(days)!=int or not 1<=days<=3650:
        raise ValueError('memory_days must be between 1 and 3650')
    with closing(sqlite3.connect(state/'memory.sqlite3')) as db,db:
        db.execute('PRAGMA secure_delete=ON')
        db.execute('CREATE TABLE IF NOT EXISTS notes (id TEXT PRIMARY KEY, scope TEXT, kind TEXT, updated REAL, body TEXT)')
        db.execute('DELETE FROM notes WHERE updated < ?', (time.time()-days*86400,))
        yield db


def remember(state,project,text,kind='note',task_id=None):
    from agent import SECRET
    key=scope(project)
    if not isinstance(text,str) or not text.strip() or len(text)>1600 or SECRET.search(text):
        raise ValueError('Use a non-sensitive note of 1–1600 characters')
    if kind not in ('note','checkpoint'):
        raise ValueError('Invalid record type')
    uid=task_id or uuid.uuid4().hex
    with database(state) as db:
        db.execute('INSERT OR REPLACE INTO notes VALUES(?,?,?,?,?)',(uid,key,kind,time.time(),text.strip()))
        db.execute('DELETE FROM notes WHERE id IN (SELECT id FROM notes WHERE scope=? ORDER BY updated DESC LIMIT -1 OFFSET 250)',(key,))
    return uid


def forget(state,project,uid):
    key=scope(project)
    with database(state) as db:
        return db.execute('DELETE FROM notes WHERE scope=? AND id=?',(key,uid)).rowcount


def compact(prior,budget):
    """Keep complete recent turns and bounded extracts from earlier turns."""
    def cost(turn):
        return sum(len(m['content'].encode())+32 for m in turn)
    if not prior or cost(prior)<=budget:
        return prior
    if budget<200:
        return []
    start=len(prior)
    space=budget-min(1024,budget//3)
    while start>=2 and cost(prior[start-2:start])<=space:
        space-=cost(prior[start-2:start])
        start-=2
    older=prior[:start]
    size=(budget-cost(prior[start:])-64)//2
    pair=[]
    for role in ('user','assistant'):
        selected=[m['content'] for m in older if m['role']==role]
        excerpt='[Earlier excerpts, incomplete]\n'
        for text in [selected[0],*reversed(selected[1:])][:5]:
            excerpt+=text[:min(150,size//3)]+' …\n'
        pair.append(dict(role=role,content=excerpt.encode()[:size].decode('utf8','ignore')))
    return pair+prior[start:]


def save_handoff(state,task,project,text):
    """Persist only a complete, bounded Kilo handoff, never its prompt or reasoning."""
    from agent import SECRET
    if not text.strip() or len(text)>1600 or SECRET.search(text):
        task['checkpoint_skipped']=True
        return
    try:
        remember(state,project,text,'checkpoint',task['id'])
        task['checkpoint_project']=project
    except (OSError,ValueError,KeyError,sqlite3.Error,RuntimeError,TypeError):
        task['checkpoint_error']=True


def try_checkpoint(state,t):
    try:
        checkpoint(state,t)
    except (OSError,ValueError,KeyError,sqlite3.Error,RuntimeError,TypeError):
        t['checkpoint_error']=True


def checkpoint(state,t):
    from agent import clean
    if t.get('provider') or t.get('workflow') or (t.get('direct') and not t.get('mode')):
        return
    if t['project'] not in engine.CFG['projects']:
        return
    summary=t.get('summary') or t.get('escalation') or ''
    if t.get('direct') and t['status']=='passed':
        summary=json.loads((state/t['id']/'answer.json').read_text('utf8'))
    text=f"{t['status']} · {t['role']} · {t.get('mode','worktree')} · step {t.get('steps',0)}\n"
    text+=t['goal'][:420]+'\n'+str(summary)[:660]
    text+='\nChanged files '+str(t.get('modified') or t.get('checkpoint_files',[]))[:260]
    text+='\nChecks '+str([x.get('exit') for x in t.get('validation',[])])[:90]
    remember(state,t['project'],clean(text)[:1600],'checkpoint',t['id'])


def file_chunks(project,stats):
    """Bounded live index. Re-check the allowlist on every request."""
    from agent import git, matches, SECRET
    from workspace import regular
    spec=engine.CFG['projects'][project]
    root=engine.project_root(spec)
    if Path(git(root,'rev-parse','--show-toplevel').strip()).resolve()!=root:
        raise ValueError('Expected registered Git root')
    stats.update(bytes=0,chunks=0,limited=False)
    for name in git(root,'ls-files','-z','--cached','--others','--exclude-standard').split('\0'):
        if not name or not matches(name,spec.get('files',[])) or not regular(root,name):
            continue
        path=root/name
        try:
            if not path.is_file() or path.stat().st_size>=512000:
                continue
            stats['bytes']+=path.stat().st_size
            if stats['bytes']>16*1024**2:
                stats['limited']=True
                return
            text=path.read_text('utf8')
        except (UnicodeError,OSError):
            continue
        if '\0' in text or SECRET.search(text):
            continue
        for offset in range(0,len(text),640):
            stats['chunks']+=1
            yield dict(kind='file',path=name,offset=offset,text=text[offset:offset+760])


def terms(text):
    return set(re.findall(r'[^\W_]+',text.lower()))


def candidates(project,words,stats):
    """Keep lexical hits and a stable sample across files for semantic retrieval."""
    hits=[]
    sample=[]
    for i,r in enumerate(file_chunks(project,stats)):
        text=r['text']
        path=r['path']
        score=len(words & terms(text))+.25*len(words & terms(path))
        if score:
            heapq.heappush(hits,(score,-i,r))
            if len(hits)>192:
                heapq.heappop(hits)
        priority=hashlib.blake2s(f"{path}:{r['offset']}".encode(),digest_size=8).digest()
        heapq.heappush(sample,(priority,-i,r))
        if len(sample)>256:
            heapq.heappop(sample)
    chosen={i:r for _,i,r in sorted(hits,reverse=True)}
    for _,i,r in sorted(sample,reverse=True):
        if len(chosen)>=256:
            break
        chosen[i]=r
    stats['ranked']=len(chosen)
    return chosen.values()


def search(state,project,query='',limit=5,files=False):
    from agent import SECRET
    key=scope(project)
    if not isinstance(query,str) or len(query)>500 or SECRET.search(query) or type(limit)!=int or not 1<=limit<=25:
        raise ValueError('Use a non-sensitive query up to 500 characters and limit 1–25')
    with database(state) as db:
        rows=[dict(id=i,kind=k,updated=t,text=b) for i,k,t,b in db.execute(
            'SELECT id,kind,updated,body FROM notes WHERE scope=? ORDER BY updated DESC',(key,))]
    if not query.strip():
        return dict(method='recent',results=rows[:limit])
    words=terms(query)
    stats={}
    if files:
        try:
            rows.extend(candidates(project,words,stats))
        except subprocess.SubprocessError as exc:
            raise ValueError('Unable to list files. Check Git access to the registered workspace.') from exc
    if not rows:
        return dict(method='empty',results=[],scan=stats)
    docs=[r.get('path','')+' '+r['text'] for r in rows]
    lexical=[len(words & terms(d))/max(1,len(words)) for d in docs]
    import retrieval
    semantic=retrieval.similarity(query,docs)
    scores=[x+.55*y for x,y in zip(semantic,lexical,strict=True)] if semantic is not None else lexical
    ranked=sorted(range(len(rows)),key=lambda i:-scores[i])
    return dict(method='hybrid' if semantic is not None else 'keyword',scan=stats,
                results=[rows[i] for i in ranked if scores[i]>=.28 or lexical[i]>0][:limit])
