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


class EventFeedTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p=patch.object(store,'S',Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_cursor_replays_everything_and_never_skips(self):
        a,b,c=(lai.submit('demo',g) for g in ('one','two','three'))
        finish(a,'passed')
        finish(b,'escalated')
        feed=lai.events('demo',0)
        self.assertEqual([r['id'] for r in feed['finished']],[a,b])
        self.assertEqual([q['id'] for q in feed['queued']],[c])
        cursor=feed['cursor']
        self.assertEqual(lai.events('demo',cursor)['finished'],[])  # nothing new, no wait
        finish(c,'passed',delay=.3)
        later=lai.project_events('demo',cursor,timeout=5,poll=.05)  # blocks until c finishes
        self.assertEqual([r['id'] for r in later['finished']],[c])
        self.assertEqual(lai.events('demo',0)['cursor'],later['cursor'])  # a restart replays from any stored cursor

    def test_wait_project_waits_for_all(self):
        a,b=lai.submit('demo','one'),lai.submit('demo','two')
        finish(a,'passed',delay=.1)
        finish(b,'escalated',delay=.4)
        code,out=lai.wait_project('demo',timeout=5,poll=.05)
        self.assertEqual((code,sorted(r['id'] for r in out)),(1,sorted([a,b])))


class CancelReasonTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p=patch.object(store,'S',Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_result_says_who_cancelled(self):
        import runner
        for asker,expected in ((lambda uid:lai.cancel(uid),'Cancelled by an MCP client at '),
                               (lambda uid:lai.request_cancel(uid,'the operator, from the dashboard (Cancel task)'),'Cancelled by the operator, from the dashboard (Cancel task) at ')):
            uid=lai.submit('demo','x')
            self.assertEqual(asker(uid),'requested')
            t=lai.read(lai.folder(uid)/'task.json')
            runner.fail(t,InterruptedError())
            lai.save(t)
            self.assertTrue(lai.result(uid)['cancel_reason'].startswith(expected),lai.result(uid)['cancel_reason'])
