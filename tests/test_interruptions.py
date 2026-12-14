"""A record read mid-replace is retried, and a lost model connection requeues the job once with its partial work."""
import json
import tempfile
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import httpx

import agent
import lai
import runner
import store

FIX='def add(a, b):\n    return a + b\n'


class InterruptionTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),permissions=dict(edit='allow',docker='allow'))):
            p.start()
            self.addCleanup(p.stop)

    def test_reads_retry_a_file_being_replaced(self):
        path=self.d/'x.json'
        path.write_text('{"a": 1}')
        real=Path.read_text
        calls=[]
        def flaky(self,*a,**k):
            calls.append(1)
            if len(calls)<3:
                raise PermissionError(13,'Permission denied')
            return real(self,*a,**k)
        with patch.object(Path,'read_text',flaky):
            self.assertEqual(store.read(path),{'a':1})
        self.assertEqual(len(calls),3)

    def test_task_scan_survives_a_locked_record(self):
        uid=lai.submit('demo','fix')
        self.assertEqual([t['id'] for t in store.tasks()],[uid])
        lai.save(dict(lai.read(lai.folder(uid)/'task.json'),summary='changed'))
        with patch.object(store,'_read_text',side_effect=PermissionError(13,'Permission denied')):
            rows=store.tasks()
        self.assertEqual([t['id'] for t in rows],[uid])  # previous text, not a crash

    def test_lost_connection_requeues_once_from_partial_work(self):
        lai.demo()
        uid=lai.submit('demo','fix')
        replies=iter([dict(action='write',path='calc.py',text=FIX)])
        def infer(messages,*a,**k):
            try:
                return json.dumps(next(replies)),dict(total_tokens=1),{}
            except StopIteration:
                raise httpx.ReadError('server gone') from None
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='running',start=time.time())
        with patch.object(agent,'infer',infer):
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertTrue(task['interrupted'])
        self.assertIn('model server connection was lost',task['escalation'])
        again=lai.read(lai.folder(task['retried_as'])/'task.json')
        self.assertEqual((again['status'],again['auto_retry_of'],again['resume_from']),('queued',uid,uid))
        # The automatic retry is not retried again.
        again.update(status='running',start=time.time())
        with patch.object(agent,'infer',side_effect=httpx.ReadError('again')):
            runner.run(again)
        self.assertNotIn('retried_as',lai.read(lai.folder(again['id'])/'task.json'))
