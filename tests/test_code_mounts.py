"""Code mounts: snapshot exactly the listed files, data included, and put them on PYTHONPATH."""
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import sandbox


class FakeProc:
    def __init__(self,args,**_):
        FakeProc.args=args
        mounts=[a for a in args if a.startswith('type=bind') and '/code/' in a]
        FakeProc.snapshots={m.split('dst=')[1].split(',')[0]:sorted(p.relative_to(Path(m.split('src=')[1].split(',')[0])).as_posix()
                            for p in Path(m.split('src=')[1].split(',')[0]).rglob('*') if p.is_file()) for m in mounts}
        self.stdout=self.stderr=open(__file__,'rb')
        self.stdout.read()

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.stdout.close()

    def wait(self,timeout=None):
        return 0


class CodeMountTests(TestCase):
    def test_snapshot_includes_listed_data_files_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp=Path(tmp)
            tools,styles=tmp/'rules/tools',tmp/'rules/styles'
            (styles/'experimental').mkdir(parents=True)
            tools.mkdir()
            for name in ('comfy.py','gen.py','secret_helper.py'):
                (tools/name).write_text('x=1\n')
            (styles/'base.json').write_text('{}')
            (styles/'experimental/mk2.json').write_text('{}')
            (styles/'notes.md').write_text('no')
            project={'checks':[['python','-c','pass']],'image':'img','network':{'comfyui':True},
                     'code_mounts':{'rules':{'path':str(tools),'files':['*.py'],'exclude':['secret_helper.py']},
                                    'styles':{'path':str(styles),'files':['*.json']}}}
            folder=tmp/'task'
            folder.mkdir()
            with patch.object(sandbox.sp,'Popen',FakeProc), patch.object(sandbox,'comfy_network') as net:
                net.return_value.__enter__.return_value='lai-task-net'
                results=sandbox.check(folder,tmp,[],project,lambda:60)
        self.assertEqual(results[0]['exit'],0)
        self.assertEqual(FakeProc.snapshots,{'/code/rules':['comfy.py','gen.py'],'/code/styles':['base.json','experimental/mk2.json']})
        args=FakeProc.args
        self.assertIn('PYTHONPATH=/code/rules:/code/styles',args)
        self.assertIn('COMFY_URL=http://comfyui:8188',args)
        self.assertIn('--network=lai-task-net',args)


class LiveMountTests(TestCase):
    def run_check(self,project,live):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)/'task'
            folder.mkdir()
            with patch.object(sandbox.sp,'Popen',FakeProc):
                sandbox.check(folder,Path(tmp),[],project,lambda:60,live=live)
        return [a for a in FakeProc.args if '/live/' in a]

    def test_bound_read_only_for_script_jobs_only(self):
        with tempfile.TemporaryDirectory() as art:
            project={'checks':[['python','-c','pass']],'image':'img','live_mounts':{'art':{'path':art}}}
            self.assertEqual(self.run_check(project,True),[f'type=bind,src={Path(art).resolve()},dst=/live/art,readonly'])
            self.assertEqual(self.run_check(project,False),[])
            for bad in ({'Bad':{'path':art}},{'art':{'path':art+'/missing'}},{'art':'x'}):
                with self.assertRaises(ValueError):
                    sandbox.live_binds({'live_mounts':bad})


class WritableLiveMountTests(TestCase):
    def test_writable_only_for_listed_commands(self):
        with tempfile.TemporaryDirectory() as game:
            project={'live_mounts':{'game':{'path':game,'writable_for':['smoke']}}}
            src=Path(game).resolve()
            self.assertEqual(sandbox.live_binds(project,'smoke'),['--mount',f'type=bind,src={src},dst=/live/game'])
            self.assertEqual(sandbox.live_binds(project,'artcheck'),['--mount',f'type=bind,src={src},dst=/live/game,readonly'])
            with self.assertRaises(ValueError):
                sandbox.live_binds({'live_mounts':{'game':{'path':game,'writable_for':'smoke'}}})


class AgentCodeMountTests(TestCase):
    def test_agent_reads_searches_and_lists_code_mount_files(self):
        import json
        import agent
        import lai
        import store
        with tempfile.TemporaryDirectory() as d:
            tools=Path(d)/'tools'
            tools.mkdir()
            (tools/'lora_test_sheet.py').write_text('"""Usage: --lora PATH --seeds 1,2"""\n')
            (tools/'secret_helper.py').write_text('TOKEN_PLACE=1\n')
            mounts={'rules':{'path':str(tools),'files':['*.py'],'exclude':['secret_helper.py']}}
            with patch.object(store,'S',Path(d)),patch.dict(lai.CFG['projects']['demo'],path=str(Path(d)/'demo'),
                                                                    code_mounts=mounts,permissions=dict(edit='allow',docker='allow')):
                lai.demo()
                uid=lai.submit('demo','Run lora_test_sheet.py')
                task=lai.read(lai.folder(uid)/'task.json')
                replies=iter([dict(action='search',text='lora_test_sheet'),dict(action='read',path='/code/rules/lora_test_sheet.py'),
                              dict(action='list',path='/code'),dict(action='read',path='/code/rules/secret_helper.py'),
                              dict(action='finish',summary='read it')])
                prompts=[]
                def infer(messages,*_):
                    prompts.append(messages[1]['content'])
                    return json.dumps(next(replies)),dict(total_tokens=5),{}
                with patch.object(agent,'infer',side_effect=infer),patch.object(
                        agent,'check',return_value=[dict(exit=0,output='ok')]):
                    try:
                        agent.execute(task,lai.folder(uid),lai.save)
                    except (RuntimeError,StopIteration):
                        pass  # a finish with no change is refused; only the four replies above matter
                results=[r['result'] for r in map(json.loads,(lai.folder(uid)/'trace.jsonl').read_text('utf8').splitlines())
                         if 'result' in r]
        self.assertIn('Start of /code/rules/lora_test_sheet.py',prompts[0])
        self.assertIn('Usage: --lora PATH',prompts[0])
        self.assertNotIn('secret_helper',prompts[0].split('Start of')[-1])
        self.assertIn('/code/rules/lora_test_sheet.py: file',results[0])
        self.assertIn('Usage: --lora PATH',results[1])
        self.assertEqual(results[2],'/code/rules/lora_test_sheet.py')
        self.assertIn('is not a code-mount file',results[3])
