import tempfile
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import cleanup
import store
from common import git


class CleanupTests(TestCase):
    def setUp(self):
        self.state=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store,'S',self.state))
        self.repo=self.state/'repo'
        self.repo.mkdir()
        git(self.repo,'init','-b','main')
        (self.repo/'a.py').write_text('a = 1\n')
        git(self.repo,'add','a.py')
        git(self.repo,'-c','user.name=t','-c','user.email=t@localhost','commit','-m','init')
        self.now=time.time()

    def task(self,status,age_days,edit=False,patch_file=False):
        uid=f'{len(list(self.state.iterdir())):032x}'
        folder=self.state/uid
        folder.mkdir()
        store.write(folder/'task.json',dict(id=uid,status=status,created=self.now-age_days*86400-5,
                                            ended=self.now-age_days*86400))
        (folder/'trace.jsonl').write_text('{}\n')
        (folder/'validation').mkdir()
        (folder/'validation'/'a.py').write_text('a = 1\n')
        git(self.repo,'worktree','add','--detach',str(folder/'tree'),'HEAD')
        if edit:
            (folder/'tree'/'a.py').write_text('a = 2\n')
            (folder/'tree'/'new.py').write_text('b = 3\n')
        if patch_file:
            (folder/'change.patch').write_text('kept')
        return folder

    def kinds(self,actions,folder):
        return sorted(a.kind for a in actions if a.task_id==folder.name)

    def test_policy_and_preview(self):
        fresh=self.task('passed',0.5)
        old_pass=self.task('passed',2)
        failed=self.task('escalated',3)
        ancient=self.task('cancelled',40)
        running=self.task('running',40)
        actions=cleanup.plan(self.state,now=self.now)
        self.assertEqual(self.kinds(actions,fresh),['validation'])
        self.assertEqual(self.kinds(actions,old_pass),['validation','worktree'])
        self.assertEqual(self.kinds(actions,failed),['validation'])
        self.assertEqual(self.kinds(actions,ancient),['log','validation','worktree'])
        self.assertEqual(self.kinds(actions,running),[])
        with patch('builtins.print'):
            self.assertEqual(cleanup.main([]),0)
        self.assertTrue((old_pass/'tree').exists())

    def test_apply_keeps_records_and_recovers_edits(self):
        clean=self.task('passed',2,patch_file=True)
        edited=self.task('escalated',10,edit=True)
        with patch('builtins.print'):
            self.assertEqual(cleanup.main(['--apply']),0)
        for folder in (clean,edited):
            self.assertFalse((folder/'tree').exists())
            self.assertFalse((folder/'validation').exists())
            self.assertTrue((folder/'task.json').exists())
        self.assertEqual((clean/'change.patch').read_text(),'kept')
        self.assertFalse((clean/'recovered.patch').exists())
        recovered=(edited/'recovered.patch').read_text()
        self.assertIn('+a = 2',recovered)
        self.assertIn('+b = 3',recovered)
        self.assertNotIn('tree',git(self.repo,'worktree','list'))

    def test_deleted_record_leftovers(self):
        folder=self.task('passed',0)
        (folder/'task.json').unlink()
        actions=cleanup.plan(self.state,now=self.now+8*86400)
        self.assertIn('worktree',self.kinds(actions,folder))


class ReleaseTests(TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name)
        self.state=root/'state'
        self.state.mkdir()
        self.repo=root/'repo'
        self.repo.mkdir()
        git(self.repo,'init','-b','main')
        (self.repo/'.gitignore').write_text('/out/\n')
        (self.repo/'a.txt').write_text('one\n')
        git(self.repo,'add','.')
        git(self.repo,'-c','user.name=LAI','-c','user.email=lai@localhost','commit','-m','base')

    def tree(self,uid):
        folder=self.state/uid
        folder.mkdir()
        git(self.repo,'worktree','add','--detach',str(folder/'tree'),'HEAD')
        return folder

    def test_release_keeps_ignored_writes_and_removes_the_tree(self):
        folder=self.tree('a'*32)
        (folder/'tree'/'out').mkdir()
        (folder/'tree'/'out'/'round.py').write_text('X=1\n')
        cleanup.release(dict(status='escalated',progress=dict(changed=['out/round.py'])),folder)
        self.assertFalse((folder/'tree').exists())
        self.assertIn('+X=1',(folder/'recovered.patch').read_text('utf8'))
        self.assertEqual(len(git(self.repo,'worktree','list').splitlines()),1)

    def test_release_with_a_saved_patch_writes_nothing_more(self):
        folder=self.tree('b'*32)
        (folder/'change.patch').write_text('saved')
        (folder/'tree'/'a.txt').write_text('two\n')
        cleanup.release(dict(status='passed',modified=['a.txt']),folder)
        self.assertFalse((folder/'tree').exists())
        self.assertFalse((folder/'recovered.patch').exists())
