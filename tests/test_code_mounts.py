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
