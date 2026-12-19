"""Run approved validation commands in a locked-down Docker container."""
import re
import shutil
import subprocess as sp
import tempfile
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

import assets
from common import SECRET, clean, matches, regular
from engine import CFG, ROOT, project_root, training_busy

PROXY_IMAGE='python:3.12-alpine'


def network_mode(project):
    """None (offline, the default) or 'comfyui': reach only the shared ComfyUI through the allowlisting proxy."""
    spec=project.get('network')
    if spec is None:
        return None
    if spec!={'comfyui':True}:
        raise RuntimeError('network must be {"comfyui": true} or omitted')
    return 'comfyui'


def docker(*args):
    return sp.run(['docker',*args],capture_output=True,text=True,timeout=60)


@contextmanager
def comfy_network(name,upstream='http://host.docker.internal:8188',queued=None):
    """An internal network whose only route out is a proxy container forwarding allowlisted ComfyUI calls.
    queued, if given, receives (prompt_id, time queued) for every prompt the proxy forwarded."""
    net,proxy=name+'-net',name+'-proxy'
    if training_busy():
        raise RuntimeError('GPU training lock present when this ComfyUI step started. Queued ComfyUI script jobs wait for '
                           'training to end before they start; a later step of a running job cannot. Queue it again after training.')
    # The proxy (not the job) sees each training lock's folder live, so it can refuse prompts while one appears.
    locks,lock_mounts=[],[]
    for i,lock in enumerate(CFG.get('gpu_locks',[])):
        path=project_root({'path':lock})
        if path.parent.is_dir():
            lock_mounts+=['--mount',f'type=bind,src={path.parent},dst=/locks/{i},readonly']
            locks.append(f'/locks/{i}/{path.name}')
    try:
        made=docker('network','create','--internal',net)
        if made.returncode:
            why=clean(made.stderr or made.stdout).strip()[:300]
            hint=' Docker is not running: start Docker Desktop, then retry.' if 'docker API' in why or 'daemon' in why else ''
            raise RuntimeError(f'Could not create the sandbox network ({why}).{hint}')
        started=docker('run','-d','--rm','--pull=never','--name',proxy,'--network',net,'--network-alias','comfyui',
                       '--memory=256m','--cpus=1','--pids-limit=32','--cap-drop=ALL','--user=65534',
                       '--security-opt=no-new-privileges','--read-only','--env','LAI_UPSTREAM='+upstream,
                       '--env','LAI_LOCKS='+':'.join(locks),*lock_mounts,
                       '--mount',f'type=bind,src={ROOT/"comfy_proxy.py"},dst=/proxy.py,readonly',
                       PROXY_IMAGE,'python','-I','/proxy.py')
        if started.returncode or docker('network','connect','bridge',proxy).returncode:
            raise RuntimeError('Could not start the ComfyUI proxy')
        yield net
    finally:
        if queued is not None:
            logs=docker('logs',proxy)
            for line in (logs.stderr or '').splitlines():
                part=line.split()
                if len(part)==3 and part[0]=='queued':
                    try:
                        queued.append((part[1],float(part[2])))
                    except ValueError:
                        pass
        docker('rm','-f',proxy)
        docker('network','rm',net)


def live_binds(project,command=None):
    """Docker arguments binding the project's live_mounts at /live/<alias>. Only script jobs get them. A mount is
    read-only unless its writable_for lists the running command, e.g. a game that must write its compiled files."""
    args=[]
    for alias,spec in (project.get('live_mounts') or {}).items():
        src=project_root(spec) if isinstance(spec,dict) and spec.get('path') else None
        writable=spec.get('writable_for',[]) if isinstance(spec,dict) else []
        if (not re.fullmatch(r'[a-z0-9_]{1,32}',alias) or src is None or not src.is_dir()
                or not isinstance(writable,list) or not all(isinstance(c,str) for c in writable)):
            raise ValueError('live_mounts entries need a lowercase alias, an existing folder path and optional writable_for command names')
        args+=['--mount',f'type=bind,src={src},dst=/live/{alias}'+('' if command in writable else ',readonly')]
    return args


PROGRESS=re.compile(rb'LAI_PROGRESS[ \t]+(\d{1,9})[ \t]*/[ \t]*(\d{1,9})[ \t]*([^\r\n]{0,160})')


SIGNALS={137:'SIGKILL: most often the container ran out of memory',139:'SIGSEGV: the process crashed',
         143:'SIGTERM: the process was asked to stop',134:'SIGABRT: the process aborted'}


STOP_GRACE=120  # seconds a timed-out script job gets to stop its command and export /output


def stop_gracefully(container,proc):
    """Ask the container's shell to stop its command and export /output. True once the container has exited."""
    try:
        sp.run(['docker','kill','--signal=TERM',container],capture_output=True,timeout=20)
        proc.wait(timeout=STOP_GRACE)
        return True
    except (sp.TimeoutExpired,OSError):
        return False


def exit_reason(code,args):
    """Say what an exit code above 128 means (killed by signal code-128), with the container's memory limit."""
    memory=next((a.split('=',1)[1] for a in args if isinstance(a,str) and a.startswith('--memory=')),'?')
    return (f'LAI: exit {code} means the process was killed by signal {code-128} '
            f'({SIGNALS.get(code,"see the signal number")}). Container memory limit: {memory}.')


SCRIPT_SCRATCH_MIB=1024  # /tmp of a script job's container: the repo copy plus whatever the job writes inside it
DISK_REPORT=('/tmp $(df -m /tmp | awk \'NR==2{print $4}\') MiB free of $(df -m /tmp | awk \'NR==2{print $2}\'), '
             '/output $(df -m /output | awk \'NR==2{print $4}\') MiB free')


def check(folder,root,files,project,remaining,cancel=None,live=False,keep_failed=False,step=None,progress=None):
    """Run the project's checks. cancel, when given, is called about once a second while a command runs and
    raises to stop it (script jobs pass their task clock so a cancel request ends a long command)."""
    if not project.get('checks'):
        raise ValueError('No approved validation')
    stage = folder/'validation'
    stage.mkdir(exist_ok=True)
    inputs=folder/'inputs'
    total = 0
    for name in files:
        src = root/name
        if not src.is_file():
            continue
        total += src.stat().st_size
        if total > 64*1024**2:
            raise ValueError('Validation snapshot exceeds 64 MiB')
        dest = stage/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(src,dest)
    results = []
    export=project.get('export_png',False)
    caps=assets.limits(project)
    ceiling=(caps['output_mib']+4)<<20
    mounts=[]
    for alias,spec in project.get('code_mounts',{}).items():
        src=project_root(spec)
        if not re.fullmatch(r'[a-zA-Z0-9_-]+',alias) or not src.is_dir():
            raise ValueError('Invalid code mount')
        code=Path(tempfile.mkdtemp(dir=folder,prefix='code-'+alias+'-'))
        size=0
        for file in src.rglob('*'):
            name=file.relative_to(src).as_posix()
            if (file.is_file() and matches(name,spec['files']) and not matches(name,spec.get('exclude',[]))
                    and regular(src,name)):
                size+=file.stat().st_size
                if size>assets.LIMIT:
                    raise ValueError('Code mount exceeds 64 MiB')
                dest=code/name
                dest.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(file,dest)
        mounts.extend(['--mount',f'type=bind,src={code},dst=/code/{alias},readonly'])
    for command in project['checks']:
        if (not isinstance(command,list) or not command or
                not all(isinstance(s,str) and not SECRET.search(s) for s in command)):
            raise RuntimeError('Invalid or sensitive command configuration')
        container = 'lai-'+(folder.parent.name+'-' if folder.name.startswith('python-') else '')+folder.name
        # /tmp holds the copied repo and everything a command writes inside it. Script jobs (long render loops) get
        # a larger one; tmpfs pages count against the container's memory, so the memory limit grows with it.
        scratch=SCRIPT_SCRATCH_MIB if keep_failed else 128
        args = ['docker','run','--rm','--pull=never','--name',container,'--network=none',
                f'--memory={896+scratch}m','--cpus=2','--pids-limit=96','--cap-drop=ALL','--user=65534',
                '--security-opt=no-new-privileges','--read-only','--tmpfs',f'/tmp:size={scratch}m',
                '--mount',f'type=bind,src={stage},dst=/source,readonly','-w','/tmp',
                '--entrypoint','sh',project['image'],'-c',
                'cp -R /source/. . && exec "$@"','check',*command]
        if mounts:
            search=':'.join('/code/'+n for n in project['code_mounts'])
            args[2:2]=[*mounts,'--env','PYTHONPATH='+search]
        if inputs.is_dir():
            args[2:2]=['--mount',f'type=bind,src={inputs},dst=/inputs,readonly']
        if live:
            args[2:2]=live_binds(project,step)
        if export:
            args[args.index(f'--memory={896+scratch}m')]=f"--memory={896+scratch+caps['output_mib']}m"
            args[2:2]=['--tmpfs',f"/output:size={caps['output_mib']+8}m,mode=1777"]
            # keep_failed (script jobs): export /output even when the command fails, so a check tool's report survives.
            # Script jobs run the command in the background so a TERM from LAI (on timeout) stops only the command;
            # the shell then still exports /output.
            args[args.index('-c')+1]=('cp -R /source/. . && { echo "LAI disk: '+DISK_REPORT+'" >&2; '
                                      '"$@" >&2 & pid=$!; trap \'kill -TERM $pid 2>/dev/null; stopped=1\' TERM; '
                                      'wait $pid; code=$?; if [ -n "$stopped" ]; then wait $pid; code=124; fi; '
                                      'tar -C /output -cf - .; exit $code; }' if keep_failed
                                      else 'cp -R /source/. . && "$@" >&2 && tar -C /output -cf - .')
        networked=network_mode(project)
        queued=[]
        try:
            with comfy_network(container,queued=queued) if networked else nullcontext() as net:
                if net:
                    args[args.index('--network=none')]='--network='+net
                    args[2:2]=['--env','COMFYUI_URL=http://comfyui:8188','--env','COMFY_URL=http://comfyui:8188']
                with tempfile.TemporaryFile() as archive, sp.Popen(args,stdout=sp.PIPE,stderr=sp.PIPE if export else sp.STDOUT) as proc:
                    buf = bytearray()
                    def collect():
                        while data:=proc.stdout.read(65536):
                            if archive.tell()<=ceiling:
                                archive.write(data)
                    def drain(stream,dest,limit):
                        tail=b''
                        # read1 returns what is available, so progress lines are seen as they are printed.
                        while data := stream.read1(65536):
                            dest.extend(data)
                            del dest[:max(0,len(dest)-limit)]  # keep the end: that is where results and errors are
                            if progress:
                                lines=(tail+data).split(b'\n')
                                tail=lines.pop()[-400:]
                                for line in lines:
                                    if m:=PROGRESS.search(line):
                                        done,total=int(m[1]),int(m[2])
                                        if total:
                                            progress(min(done,total),total,m[3].decode(errors='replace').strip())
                    reader = threading.Thread(target=drain,args=(proc.stderr if export else proc.stdout,buf,8192))
                    reader.start()
                    if export:
                        collector=threading.Thread(target=collect)
                        collector.start()
                    timed_out=False
                    try:
                        limit=min(project.get('command_timeout',90),remaining())
                        if cancel is None:
                            code = proc.wait(timeout=limit)
                        else:
                            until=time.monotonic()+limit
                            while (code:=proc.poll()) is None:
                                cancel()
                                if time.monotonic()>until:
                                    # A script job keeps what it finished: stop its command, let the container
                                    # export /output, and report the timeout as a failed step.
                                    if keep_failed and export and stop_gracefully(container,proc):
                                        code,timed_out=proc.returncode,True
                                        break
                                    raise sp.TimeoutExpired(args,limit)
                                time.sleep(1)
                    except BaseException:
                        proc.kill()
                        sp.run(['docker','rm','-f',container],capture_output=True,timeout=10)
                        # A cancelled or stopped command still says where it was: keep the end of its output.
                        reader.join(timeout=5)
                        try:
                            (folder/'stopped_output.txt').write_text(clean(buf.decode(errors='replace'))[-4000:],encoding='utf8')
                        except OSError:
                            pass
                        raise
                    reader.join()
                    if export:
                        collector.join()
                    # Keep the end of the output: that is where a traceback or the last progress line is.
                    text=clean(buf.decode(errors='replace'))[-2000:]
                    if timed_out:
                        text+=(f'\nLAI: timed out after {round(limit)} s (this step\'s limit: script_timeout, or '
                               'script_timeouts for this command); the command was stopped and the PNGs it had written '
                               'to /output were kept.')
                    elif code and code>128:
                        text+='\n'+exit_reason(code,args)
                    entry=dict(command=command,exit=code,output=text[-2400:])
                    if timed_out:
                        entry['timed_out']=round(limit)
                    if export and (not code or (keep_failed and archive.tell())):
                        if archive.tell()>ceiling:
                            raise RuntimeError('Output budget exceeded')
                        archive.seek(0)
                        directory=Path(tempfile.mkdtemp(dir=folder,prefix='render-'))
                        skipped=[]
                        entry['images']=[p.relative_to(folder).as_posix() for p in assets.unpack_images(archive,directory,project,skipped)]
                        if skipped:
                            # Keep the renders; say what was left out, at the end where summaries look.
                            entry['skipped']=skipped[:50]
                            lost=[n for n in skipped if n.split(' (')[0].lower().endswith('.png')]
                            if lost:
                                entry['lost_png']=len(lost)
                            entry['output']=(entry['output']+'\nExport warning: left out '+str(len(skipped))+
                                             ' entries that are not exportable .png files (write logs and JSON to '
                                             'RUNNER_WORK, or result.json): '+', '.join((lost or skipped)[:10]))[-2000:]
                        manifest=directory/'render.json'
                        if manifest.is_file():
                            entry['plan']=manifest.relative_to(folder).as_posix()
                        if (directory/'result.json').is_file():
                            entry['result']=(directory/'result.json').relative_to(folder).as_posix()
                if networked:
                    entry['prompts']=queued  # filled in by the proxy teardown when the with block exits
                results.append(entry)
                if code:
                    break
        except FileNotFoundError:
            raise RuntimeError('Docker required') from None
    return results
