"""lai.cmd wait: block until tasks end, with exit codes for the outcome."""
import tempfile
import threading
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import lai
import store


def finish(uid,status,delay=0.0,**extra):
    def go():
        time.sleep(delay)
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status=status,**extra)
        lai.save(task)
    if delay:
        threading.Thread(target=go).start()
    else:
        go()


class WaitTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher=patch.object(store,'S',Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_waits_for_all_and_reports_failure(self):
        a,b=lai.submit('demo','one'),lai.submit('demo','two')
        finish(a,'passed',artifacts=['out.png'])
        finish(b,'escalated',delay=.3)
        code,out=lai.wait_tasks([a,b],poll=.05,timeout=5)
        self.assertEqual(code,1)
        self.assertEqual({r['id']:r['status'] for r in out},{a:'passed',b:'escalated'})
        self.assertEqual(next(r for r in out if r['id']==a)['artifacts'],['out.png'])

    def test_any_returns_first(self):
        a,b=lai.submit('demo','one'),lai.submit('demo','two')
        finish(b,'passed',delay=.2)
        code,out=lai.wait_tasks([a,b],any_finished=True,poll=.05,timeout=5)
        self.assertEqual((code,[r['id'] for r in out]),(0,[b]))

    def test_timeout_and_approval(self):
        a=lai.submit('demo','one')
        code,out=lai.wait_tasks([a],poll=.05,timeout=.2)
        self.assertEqual((code,out[0]['status']),(2,'queued'))
        finish(a,'running',approval={'kind':'edit','expires':time.time()+60})
        self.assertEqual(lai.wait_tasks([a],poll=.05,timeout=5)[0],3)
        self.assertEqual(lai.wait_tasks([a],approvals=False,poll=.05,timeout=.2)[0],2)

    def test_unknown_task(self):
        with self.assertRaises(ValueError):
            lai.wait_tasks(['nope'])
