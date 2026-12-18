"""Loopback-only LAI console using the same queue and actions as MCP."""
import argparse
import hashlib
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import subprocess as sp
import sys
import threading
import time
from urllib.parse import urlsplit
import httpx
import psutil

from filelock import FileLock, Timeout

import bench_report
import lai
import store
import version
import permissions
import delivery
from engine import CFG, ROOT, tuning, validate_tuning

WEB=ROOT/'web'
ASSETS={'/':('index.html','text/html'),'/app.js':('app.js','text/javascript'),
        '/style.css':('style.css','text/css')}


# lai.cmd sets LAI_RESTARTABLE and runs the dashboard again when it exits with RESTART_EXIT.
RESTART_EXIT=75
RESTARTABLE=os.environ.get('LAI_RESTARTABLE')=='1'


def comparisons():
    base=store.S/'repo-bench'
    path=base/'results.jsonl'
    if not path.exists():
        return []
    rows=[]
    for line in path.read_text('utf8').splitlines()[-80:]:
        try:
            row=json.loads(line)
            if 'error' not in row and re.fullmatch('[a-f0-9]{32}',row['run']):
                rows.extend(bench_report.report([row],base))
        except (ValueError,TypeError,KeyError,OSError,ZeroDivisionError):
            continue
    return rows[::-1]


def chat_list(rows):
    roots=lai.chat_index(rows)
    parents={t.get('parent_id') for t in rows if t.get('direct')}
    titles={t['id']:' '.join(t['goal'].split())[:72] for t in rows if roots.get(t['id'])==t['id']}
    return [dict(id=t['id'],title=titles[roots[t['id']]],model=t['model'],status=t['status'],
                 turn=t.get('turn',1),created=t['created'])
            for t in reversed(rows) if t['id'] in roots and t['id'] not in parents
            and not (lai.folder(roots[t['id']])/'archived').exists()]


def archive_chat(task_id,archived):
    if type(archived) is not bool:
        raise ValueError('Expected archive flag')
    with FileLock(store.S/'queue.lock',timeout=3):
        rows=lai.tasks()
        roots=lai.chat_index(rows)
        if task_id not in roots:
            raise ValueError('Unknown chat')
        root=roots[task_id]
        marker=lai.folder(root)/'archived'
        if archived:
            if any(roots.get(t['id'])==root and t['status'] in ('queued','running') for t in rows):
                raise ValueError('Stop active replies in this chat before archiving')
            marker.touch()
        else:
            marker.unlink(missing_ok=True)
    return root


def bulk(operation,ids,scope,confirmation=None):
    """Validate the entire selection under the queue lock before changing any record."""
    if (operation not in ('stop','delete','archive','restore') or scope not in ('tasks','chats')
            or not isinstance(ids,list) or not 1<=len(ids)<=800
            or not all(isinstance(uid,str) for uid in ids)):
        raise ValueError('Choose an action and between 1 and 800 items')
    with FileLock(store.S/'queue.lock',timeout=3):
        rows=lai.tasks()
        by_id={row['id']:row for row in rows}
        roots=lai.chat_index(rows)
        selected=set(ids)
        if not selected<=by_id.keys():
            raise ValueError('Selection has changed. Refresh and try again.')
        if scope=='chats' or operation in ('archive','restore'):
            if not selected<=roots.keys():
                raise ValueError('Select chats only')
            families={roots[k] for k in selected}
            selected={k for k,root in roots.items() if root in families}
        for uid in selected:
            path=lai.folder(uid)
            if path.resolve()!=store.S.resolve()/uid or path.is_symlink() or (path/'task.json').is_symlink():
                raise ValueError('Unsafe task location')
        if any(by_id[uid].get('installing') for uid in selected):
            raise ValueError('Wait for installation to finish')
        active={uid for uid in selected if by_id[uid]['status'] in ('queued','running')}
        if operation=='stop':
            for uid in active:
                lai.request_cancel(uid,'the operator, from the dashboard (Stop on selected tasks)')
            return dict(affected=sorted(active))
        if active:
            raise ValueError('Stop running or queued items first, then wait for cancellation.')
        if operation in ('archive','restore'):
            for root in families:
                marker=lai.folder(root)/'archived'
                if operation=='archive':
                    marker.touch()
                else:
                    marker.unlink(missing_ok=True)
            return dict(affected=sorted(selected))
        if any(t.get('parent_id') in selected and t['id'] not in selected for t in rows):
            raise ValueError('Select the later turns too, or delete the entire conversation from Chats.')
        ordered=[t['id'] for t in reversed(rows) if t['id'] in selected]
        digest=hashlib.sha256(''.join(ordered).encode()).hexdigest()
        if confirmation is None:
            return dict(confirmation=digest,count=len(ordered),turns=len(selected & roots.keys()))
        if confirmation!=digest:
            raise ValueError('Conversation changed. Review the selection again.')
        for uid in ordered:
            path=lai.folder(uid)
            if (store.S/'memory.sqlite3').exists():
                with lai.memory.database(store.S) as db:
                    db.execute("DELETE FROM notes WHERE kind='checkpoint' AND id=?",(uid,))
            # Never recursively remove a project worktree, output or mounted path.
            if uid in roots:
                for name in ('answer.json','partial.json','archived','cancel'):
                    (path/name).unlink(missing_ok=True)
            (path/'task.json').unlink()
            try:
                path.rmdir()
            except OSError:
                pass  # Keep any other files, including project artifacts.
        return dict(affected=ordered)


def standalone():
    jobs=[]
    scripts={'vision_bench.py':'Vision benchmark','repo_bench.py':'Repository benchmark',
             'model_bench.py':'Model benchmark','pool_smoke.py':'Pool smoke test','art_smoke.py':'Art smoke test'}
    for proc in psutil.process_iter(['name']):
        if proc.info['name']!='python.exe':
            continue
        try:
            if Path(proc.exe()).parent==ROOT/'.venv/Scripts':
                continue  # Windows venv launcher, not the Python child.
            args=[s for s in proc.cmdline()[1:] if not s.startswith('-')]
            if not args or Path(args[0]).name not in scripts:
                continue
            script=(Path(proc.cwd())/args[0]).resolve()
            if script.parent==ROOT/'bench':
                jobs.append(dict(name=scripts[script.name],start=proc.create_time()))
        except (psutil.Error,OSError,ValueError):
            continue
    return jobs


def vision_reports():
    reports=[]
    for p in (store.S/'vision-bench').glob('*/*/result.json'):
        try:
            row=lai.read(p)
            reports.append(dict(model=row['model'],correct=row['correct'],total=row['total'],
                                detail='calibration' in row,time=p.stat().st_mtime,seconds=row['seconds']))
        except (OSError,ValueError,TypeError,KeyError):
            continue
    return sorted(reports,key=lambda r:-r['time'])[:10]


def snapshot():
    data=lai.metrics()
    data['memory_days']=CFG.get('memory_days',30)
    data['standalone']=standalone()
    data['vision_reports']=vision_reports()
    data['now']=time.time()
    data['restartable']=RESTARTABLE
    data['dashboard_pid']=os.getpid()
    data['options']=lai.options()
    data['settings']=tuning()
    data['models']={k:{'file':m['file'],'installed':all((ROOT/'models'/m[f]).is_file()
                    for f in ('file','mmproj','lora') if f in m)}
                    for k,m in CFG['models'].items()}
    keys=('id','project','role','model','provider','session','workflow','script','progress','status','summary','created','start',
          'seconds','tokens','device','context','escalation','loading_at','load_seconds','queue_reason','live')
    rows=lai.tasks()
    roots=lai.chat_index(rows)
    archived={root for root in set(roots.values()) if (lai.folder(root)/'archived').exists()}
    data['pending']=[t['id'] for t in rows if t.get('approval',{}).get('expires',0)>time.time() and t['status'] in ('passed','running')]
    data['tasks']=[dict({k:t.get(k) for k in keys},chat=roots.get(t['id']),
                        archived=roots.get(t['id']) in archived) for t in reversed(rows)]
    return data


def action(name,params):
    if name=='recall':
        return lai.recall(**params)
    if name=='remember':
        return lai.remember(**params)
    if name=='forget':
        return lai.memory.forget(store.S,params['project'],params['id'])
    if name=='delivery':
        return delivery.request(params['task_id'],params['kind'],params.get('index',0))
    if name=='review':
        task=lai.read(lai.folder(params['task_id'])/'task.json',{})
        if task.get('status')=='passed':
            return delivery.decide(params['task_id'],params['request_id'],params['allow'],params.get('choice'))
        return permissions.decide(lai.folder(params['task_id']),params['request_id'],params['allow'])
    if name=='pending':
        return [dict(task_id=t['id'],project=t['project'],goal=t['goal'],model=t['model'],**t['approval'])
                for t in lai.tasks() if t.get('approval',{}).get('expires',0)>time.time() and t['status'] in ('passed','running')]
    if name=='bulk':
        return bulk(**params)
    if name=='chats':
        return chat_list(lai.tasks())
    if name=='chat_titles':
        return {t['id']:' '.join(t['goal'].split())[:72] for t in lai.tasks() if t.get('direct')}
    if name=='archive':
        return archive_chat(**params)
    if name=='prompt':
        if not (lai.read(store.S/'engine.json') or {}).get('direct'):
            raise ValueError('Start the updated LAI worker before sending prompts')
        return lai.prompt(**params)
    if name=='submit':
        if not params.get('goal','').strip():
            raise ValueError('Enter a goal')
        if params.get('workflow') and 'settings' not in (lai.read(store.S/'engine.json') or {}):
            raise ValueError('Restart the older worker before submitting a workflow')
        return lai.submit(**params)
    if name=='cancel':
        return lai.request_cancel(params.get('task_id'),'the operator, from the dashboard (Cancel task)')
    if name=='retry':
        return lai.retry(**params)
    if name=='profile':
        return lai.profile(**params)
    if name=='pause':
        return lai.pause(params.get('mode','pause'),'the operator, from the dashboard')
    if name=='settings':
        values=validate_tuning(params)
        with FileLock(store.S/'queue.lock',timeout=3):
            if any(t['status'] in ('queued','running') for t in lai.tasks()):
                raise ValueError('Wait for the queue to drain before changing limits.')
            lai.write(store.S/'dashboard-settings.json',values)
            CFG.update(values)
        return values
    if name=='task':
        uid=params['task_id']
        record=lai.read(lai.folder(uid)/'task.json')
        if not record:
            raise ValueError('Unknown task')
        t=lai.summarize(record)
        t['install_available']=bool(CFG['projects'].get(t['project'],{}).get('install'))
        t.update(goal=record['goal'],created=record['created'],start=record.get('start'),now=time.time())
        if t.get('direct'):
            if t['status']=='passed':
                t['answer']=lai.read(lai.folder(uid)/'answer.json')
            elif t['status']=='running':
                try:
                    t['partial']=lai.read(lai.folder(uid)/'partial.json')
                except FileNotFoundError:
                    pass  # The worker just finalized the answer.
            try:
                t['history']=lai.history(t.get('parent_id'))
            except ValueError:
                t['missing_history']=True
        return t
    if name=='detail':
        return lai.detail(**params)
    raise ValueError('Unknown action')


def artifact(uid,index):
    parent=lai.folder(uid)
    path=Path(lai.result(uid)['artifacts'][index])
    if (path.parent!=parent or path.is_symlink() or parent.is_symlink() or
            not re.fullmatch(r'change\.patch|output-\d{1,4}\.png',path.name) or
            path.resolve().parent!=parent.resolve() or path.stat().st_size>64*1024**2):
        raise ValueError('Invalid artifact')
    return path


def thumbnail(path):
    from io import BytesIO
    from PIL import Image
    with Image.open(path,formats=['PNG']) as im:
        if im.width*im.height>32000000:
            raise ValueError('Image too large')
        im.thumbnail((180,140))
        im.info.clear()
        buf=BytesIO()
        im.save(buf,'PNG')
        return buf.getvalue()


MAX_BODY=262144  # A request with a 32000-character goal and brief, as UTF-8 JSON


class Console(ThreadingHTTPServer):
    daemon_threads=True

    def __init__(self,port):
        super().__init__(('127.0.0.1',port),Handler)
        self.token=secrets.token_urlsafe(32)
        self.restart=False
        self.history=deque(maxlen=60)
        self.data=None
        self.stop_event=threading.Event()

    def sample(self):
        while not self.stop_event.is_set():
            try:
                data=snapshot()
                live=data['throughput']['live']
                self.history.append(dict(at=data['now'],**data['hardware'],
                                         token_rate=(live['prompt_per_second'] or 0)+(live['predicted_per_second'] or 0),
                                         rate=data['throughput']['validated_per_minute']))
                data['history']=list(self.history)
                self.data=data
            except Exception:
                self.data=None
            self.stop_event.wait(3)


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def send(self,body,mime='application/json',code=200,filename=None):
        if not isinstance(body,bytes):
            body=json.dumps(body).encode()
        self.send_response(code)
        self.send_header('Content-Type',mime)
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        if filename:
            self.send_header('Content-Disposition',f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        host=self.headers.get('Host')
        if host not in (f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'):
            return False
        if (urlsplit(self.path).path=='/' and self.command=='GET' and self.headers.get('Sec-Fetch-Mode')=='navigate'
                and self.headers.get('Sec-Fetch-Dest')=='document'):
            # Opening the page from a link in another app (an editor, a chat) is a cross-site navigation. The other
            # site cannot read the page or frame it (frame-ancestors 'none'); every API call stays same-origin only.
            return True
        return (self.headers.get('Origin','http://'+host)=='http://'+host and
                self.headers.get('Sec-Fetch-Site','none') in ('same-origin','none'))

    def do_GET(self):
        if not self.authorized():
            return self.send({},code=403)
        path=urlsplit(self.path).path
        if path in ASSETS:
            name,mime=ASSETS[path]
            try:
                body=(WEB/name).read_bytes()
            except FileNotFoundError:
                return self.send({},code=404)
            if path=='/':
                body=body.replace(b'__SESSION__',self.server.token.encode())
            return self.send(body,mime+'; charset=utf-8')
        if path=='/api/state':
            return self.send(self.server.data or {},code=200 if self.server.data else 503)
        if path=='/api/benchmarks':
            return self.send(comparisons())
        match=re.fullmatch(r'/(?:artifact|preview)/([0-9a-f]{32})/(\d{1,4})',path)
        if match:
            try:
                p=artifact(match[1],int(match[2]))
                if path.startswith('/preview/'):
                    if p.suffix!='.png':
                        raise ValueError('PNG required')
                    return self.send(thumbnail(p),'image/png')
                return self.send(p.read_bytes(),'application/octet-stream',filename=p.name)
            except (OSError,ValueError,IndexError):
                pass
        self.send({},code=404)

    def do_POST(self):
        if not self.authorized() or self.headers.get('X-LAI')!=self.server.token or self.headers.get_content_type()!='application/json':
            # Read (a bounded amount of) the body first: on Windows, replying over unread request bytes resets the
            # connection and the client never sees the 403.
            try:
                self.rfile.read(min(max(0,int(self.headers.get('Content-Length','0'))),MAX_BODY))
            except (ValueError,OSError):
                pass
            self.close_connection=True
            return self.send({},code=403)
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=MAX_BODY:
                raise ValueError('Invalid request length')
            params=json.loads(self.rfile.read(n))
            if not isinstance(params,dict) or not self.path.startswith('/api/'):
                raise ValueError('Invalid request')
            if self.path=='/api/restart':
                if not RESTARTABLE:
                    raise ValueError('This dashboard was not started with lai.cmd dashboard, so it cannot start itself again. '
                                     'Stop it and run lai.cmd dashboard.')
                # Start only a dashboard that can load: a checkout caught mid-edit would leave none running.
                probe=sp.run([sys.executable,'-c','import dashboard'],cwd=ROOT,capture_output=True,text=True,timeout=60)
                if probe.returncode:
                    raise ValueError('Not restarted: the current checkout does not load. '+
                                     (probe.stderr.strip().splitlines() or ['(no output)'])[-1][:120])
                self.server.restart=True
                self.send({'result':'restarting'})
                self.server.shutdown()
                return
            if self.path=='/api/stop':
                self.send({'result':'stopping'})
                self.server.shutdown()
                return
            self.send({'result':action(self.path[5:],params)})
        except ValueError as exc:
            self.send({'error':str(exc)[:180]},code=400)
        except (TypeError,KeyError,AttributeError,OSError,Timeout):
            self.send({'error':'Invalid request or unavailable file.'},code=400)


def supervise(server):
    """Contend only when there is no MCP or CLI worker."""
    while not server.stop_event.is_set():
        try:
            with FileLock(store.S/'worker.lock',timeout=0):
                pass
            with (store.S/'worker.log').open('ab') as log:
                proc=sp.Popen([sys.executable,ROOT/'lai.py','worker','--exit-when-idle'],cwd=ROOT,
                              stdin=sp.DEVNULL,stdout=log,stderr=log)
            while proc.poll() is None and not server.stop_event.wait(2):
                pass
        except Timeout:
            pass
        server.stop_event.wait(4)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=CFG.get('dashboard_port',18741))
    parser.add_argument('--stop',action='store_true')
    args=parser.parse_args(sys.argv[2:])
    if args.stop:
        with httpx.Client(base_url=f'http://127.0.0.1:{args.port}',trust_env=False) as client:
            page=client.get('/').raise_for_status().text
            token=re.search(r'<meta name="session" content="([\w-]{43})">',page)
            if not token or '<title>LAI · Local agents</title>' not in page:
                raise SystemExit('No LAI dashboard detected on this port')
            client.post('/api/stop',json={},headers={'X-LAI':token[1]}).raise_for_status()
            print('Dashboard stopping')
        return
    with Console(args.port) as server:
        marker=store.S/f'{os.getpid()}.client'
        version.stamp(marker,'dashboard')
        try:
            threading.Thread(target=server.sample,daemon=True).start()
            threading.Thread(target=supervise,args=(server,),daemon=True).start()
            print(f'LAI dashboard http://127.0.0.1:{server.server_port}',flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.stop_event.set()
            marker.unlink(missing_ok=True)
    if server.restart:
        # lai.cmd starts the dashboard again on this exit code, so the new process loads the current checkout.
        sys.exit(RESTART_EXIT)
