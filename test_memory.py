import json
from time import time as today
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dashboard
import engine
import gateway
import lai
import store
import memory
import retrieval


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.root))
        self.spec=dict(path=str(self.root),files=['*.py'])
        self.enterContext(patch.dict(engine.CFG,projects={'one':self.spec,'two':self.spec},memory_days=2))

    def test_scoped_recall_and_removal(self):
        uid=lai.remember('one','Keep validation isolated')
        self.assertEqual(lai.recall('two')['results'],[])
        self.assertEqual(memory.forget(self.root,'two',uid),0)
        with patch.object(retrieval,'similarity',return_value=None):
            self.assertEqual(lai.recall('one','validation')['results'][0]['id'],uid)
        with patch.object(retrieval,'similarity',return_value=[.7]):
            self.assertEqual(lai.recall('one','checks')['method'],'hybrid')
        self.assertEqual(dashboard.action('forget',dict(project='one',id=uid)),1)
        self.assertFalse(lai.recall('one')['results'])
        for bad in ['','token=secret','x'*1601]:
            with self.assertRaises(ValueError):
                lai.remember('one',bad)
        with self.assertRaises(ValueError):
            lai.recall('other')

    def test_checkpoint_retention(self):
        t=dict(project='one',id='a'*32,role='developer',goal='Fix arithmetic',status='running')
        memory.checkpoint(self.root,t)
        t.update(status='passed',modified=['calc.py'],summary='Validated')
        memory.checkpoint(self.root,t)
        records=lai.recall('one')['results']
        self.assertEqual(len(records),1)
        self.assertIn('calc.py',records[0]['text'])
        self.assertIn('Validated',records[0]['text'])
        memory.checkpoint(self.root,dict(t,id='b'*32,provider=True))
        self.assertEqual(len(lai.recall('one')['results']),1)
        with patch('memory.time.time',return_value=today()+3*86400):
            self.assertFalse(lai.recall('one')['results'])

    def test_project_files(self):
        for name,value in [('good.py','hello'),('secret.py','password=x'),('ignored.md','hello')]:
            (self.root/name).write_text(value)
        with patch('memory.git',side_effect=[str(self.root),'good.py\0secret.py\0ignored.md\0']),\
                patch.object(retrieval,'similarity',return_value=None):
            rows=lai.recall('one','hello',files=True)['results']
        self.assertEqual([r['path'] for r in rows],['good.py'])
        self.assertFalse(lai.recall('one')['results'])

    def test_compaction(self):
        prior=[dict(role=r,content=str(i)*250) for i in range(10) for r in ('user','assistant')]
        with patch('runner.history',return_value=prior):
            messages,budget=lai.conversation('continue','parent',2048)
        self.assertLess(len(messages),len(prior))
        self.assertEqual(messages[-3:-1],prior[-2:])
        self.assertEqual(messages[-1]['content'],'continue')
        self.assertGreaterEqual(budget,128)

    def test_file_beyond_old_chunk_limit(self):
        (self.root/'first.py').write_text('a '*200000)
        (self.root/'last.py').write_text('needle')
        with patch('memory.git',side_effect=[str(self.root),'first.py\0last.py\0']),\
                patch.object(retrieval,'similarity',return_value=None):
            result=lai.recall('one','needle',files=True)
        self.assertGreater(result['scan']['chunks'],512)
        self.assertEqual(result['scan']['ranked'],256)
        self.assertEqual(result['results'][0]['path'],'last.py')

    def test_accounting(self):
        body=dict(messages=[dict(role=r,content='private') for r in ['system','user','assistant','tool','user']],
                  tools=[dict(name='foo')],max_tokens=512)
        u=gateway.context_usage(body,1234)
        self.assertEqual(sum(u['estimated'].values()),1234)
        self.assertTrue(all(u['estimated'].values()))
        self.assertNotIn('private',json.dumps(u))
