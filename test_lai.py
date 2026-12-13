from unittest import TestCase
from unittest.mock import patch
import tempfile
from pathlib import Path
import json
import agent
import engine
import lai


class Tests(TestCase):
    def test_project_paths(self):
        root = engine.ROOT
        self.assertEqual(engine.project_root({'path':'../a project'}),root.parent/'a project')
        with patch.dict('os.environ',{'LAI_TEST_ROOT':str(root.parent)}):
            self.assertEqual(engine.project_root({'path':'${LAI_TEST_ROOT}/other'}),root.parent/'other')
        self.assertEqual(engine.project_root({'path':str(root)}),root)

    def test_paths(self):
        for name in ('../etc','/tmp/x','D:/x','x/../a','.git/config','test/.env','key.pem','x\\y'):
            self.assertFalse(agent.safe(Path.cwd(),name))
        self.assertNotIn('secretvalue',agent.clean('password=secretvalue'))
        with self.assertRaises(ValueError):
            lai.folder('../etc')

    def test_profiles(self):
        with patch.object(engine,'comfy',return_value=1),patch.object(engine,'hardware',return_value={'gpu_free_mb':0}):
            for mode in ('creative','auto','mixed'):
                self.assertEqual(engine.allocation('small',mode),'cpu')
            with self.assertRaises(RuntimeError):
                engine.allocation('small','development')

    def test_reject(self):
        with self.assertRaises(ValueError):
            lai.submit('demo','api_key=example')
        with self.assertRaises(ValueError):
            lai.submit('private','test')

    def test_gate(self):
        with tempfile.TemporaryDirectory() as d,patch.object(lai,'S',Path(d)),patch.dict(lai.CFG['projects']['demo'],path=str(Path(d)/'demo')):
            lai.demo()
            uid=lai.submit('demo','fix')
            task=lai.read(lai.folder(uid)/'task.json')
            replies=iter([dict(action='write',path='calc.py',text='pass')]+[dict(action='finish',summary='done')]*3)
            with patch.object(agent,'infer',side_effect=lambda *a:(json.dumps(next(replies)),dict(total_tokens=5),{})),patch.object(agent,'check',return_value=[dict(exit=1)]):
                with self.assertRaisesRegex(RuntimeError,'Validation failed'):
                    agent.execute(task,lai.folder(uid),lai.save)
            self.assertNotEqual(task['status'],'passed')
            self.assertFalse((lai.folder(uid)/'change.patch').exists())
            lai.cancel(uid)
            self.assertTrue((lai.folder(uid)/'cancel').exists())
