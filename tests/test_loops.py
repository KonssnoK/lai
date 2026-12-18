"""Uncapped jobs: loop detection, partial work kept on failure, retry resumes from it, progress while running."""
import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import agent
import common
import lai
import runner
import store

FIX='def add(a, b):\n    return a + b\n'


class LoopTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),permissions=dict(edit='allow',docker='allow'),
                             role_steps={'developer':0},max_tokens=0,timeout=0)):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()

    def run_task(self,uid,replies):
        """Run through runner.run so failures are recorded the way the worker records them."""
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='running',start=__import__('time').time())
        self.prompts=[]
        def infer(messages,limit,*a,**k):
            self.prompts.append(json.dumps(messages))
            return json.dumps(next(replies)),dict(total_tokens=10,prompt_tokens=8,completion_tokens=2),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            runner.run(task)
        return lai.read(lai.folder(uid)/'task.json')

    def test_repeated_read_nudges_then_escalates_and_keeps_partial_work(self):
        uid=lai.submit('demo','fix')
        replies=iter([dict(action='write',path='calc.py',text=FIX)]+[dict(action='read',path='calc.py')]*6)
        task=self.run_task(uid,replies)
        self.assertEqual(task['status'],'escalated')
        self.assertIn('Loop',task['escalation'])
        self.assertIn('read calc.py',task['loop_warning'])
        self.assertTrue(any('Loop warning' in p for p in self.prompts))
        self.assertEqual(task['partial'],['calc.py'])
        self.assertIn('return a + b',(lai.folder(uid)/'partial.patch').read_text())
        self.assertEqual(task['progress']['changed'],['calc.py'])
        # Retry continues from the partial patch on the same base, and is told so.
        again=lai.retry(uid)
        retried=lai.read(lai.folder(again)/'task.json')
        self.assertEqual(retried['resume_from'],uid)
        done=self.run_task(again,iter([dict(action='finish',summary='done')]*2))
        self.assertEqual(done['status'],'passed')
        self.assertIn('Resumed from an earlier attempt',self.prompts[0])
        self.assertIn('return a + b',(lai.folder(again)/'change.patch').read_text())
        self.assertEqual(done['base'],task['base'])

    def test_context_full_retries_once_with_room_and_the_feed_says_so(self):
        uid=lai.submit('demo','fix',context=16384)
        task=lai.read(lai.folder(uid)/'task.json')
        task.update(status='running',start=__import__('time').time())
        full=RuntimeError('Context window full: the prompt needs about 19970 of 16384 tokens. Raise context.')
        with patch.dict(lai.CFG,max_context=65536,context_pool=65536),patch.object(runner,'execute',side_effect=full):
            runner.run(task)
        task=lai.read(lai.folder(uid)/'task.json')
        self.assertEqual(task['status'],'escalated')
        again=lai.read(lai.folder(task['retried_as'])/'task.json')
        self.assertEqual((again['context'],again['auto_retry_of']),(32768,uid))
        # The automatic retry is not retried again.
        again.update(status='running',start=__import__('time').time())
        with patch.dict(lai.CFG,max_context=65536,context_pool=65536),patch.object(runner,'execute',side_effect=full):
            runner.run(again)
        self.assertNotIn('retried_as',lai.read(lai.folder(again['id'])/'task.json'))
        feed=lai.project_events('demo',0)
        line=next(h for h in feed['headlines'] if h.startswith('ESCALATED '+uid[:8]))
        self.assertIn('Context window full',line)
        self.assertIn('retried automatically as '+task['retried_as'][:8],line)

    def test_command_usage_comes_from_the_script_docstring(self):
        project=dict(lai.CFG['projects']['demo'])
        root=Path(project['path'])
        (root/'tools').mkdir(exist_ok=True)
        (root/'tools'/'launch.py').write_text('"""Usage: launch.py <folder>/<round>; runs <folder>/runner.py."""\nimport sys\n')
        project.update(commands={'runner':['python','tools/launch.py'],'bare':['python','-c','pass']},agent_scripts=['runner','bare'])
        usage=agent.command_usage(project)
        self.assertIn('- runner: python tools/launch.py <args>\n  Usage: launch.py <folder>/<round>; runs <folder>/runner.py.',usage)
        self.assertIn('- bare: python -c pass <args>',usage)

    def test_a_step_that_only_queued_jobs_says_the_goal_goes_on(self):
        job=lai.run_script('demo','filler') if 'filler' in lai.CFG['projects']['demo'].get('commands',{}) else lai.submit('demo','job')
        follow=lai.submit('demo','fix')
        step=lai.submit('demo','fix')
        task=lai.read(lai.folder(step)/'task.json')
        task.update(status='passed',summary='fix queued',queued_scripts=[job],follow_up=follow)
        lai.save(task)
        failed=lai.read(lai.folder(job)/'task.json')
        failed.update(status='escalated',escalation='Script round_runner exited 1')
        lai.save(failed)
        goal=lai.result(step)['goal']
        self.assertEqual((goal['status'],goal['last_task'],goal['failed_jobs']),('continuing',follow,[job[:8]]))
        self.assertIn('the goal is not finished',goal['note'])
        line=next(h for h in lai.project_events('demo',0)['headlines'] if step[:8] in h)
        self.assertTrue(line.startswith(f'STEP PASSED, GOAL CONTINUING {step[:8]}'),line)
        done=lai.read(lai.folder(follow)/'task.json')
        done.update(status='escalated',escalation='Loop')
        lai.save(done)
        self.assertEqual(lai.result(step)['goal']['status'],'escalated')

    def test_idle_steps_and_no_step_cap(self):
        # Distinct reads with nothing written yet: a write-now warning at 6 steps, the loop at 12.
        uid=lai.submit('demo','fix')
        task=self.run_task(uid,iter(dict(action='read',path='calc.py',offset=i) for i in range(40)))
        self.assertIn('nothing written yet',task['escalation'])
        self.assertEqual(task['steps'],12)
        self.assertTrue(any('Write the file now with what you have' in p for p in self.prompts))
        # After a first write the allowance is 12 idle steps: warning at 12, loop at 24 more.
        uid=lai.submit('demo','fix')
        task=self.run_task(uid,iter([dict(action='write',path='calc.py',text=FIX)]+
                                    [dict(action='read',path='calc.py',offset=i) for i in range(40)]))
        self.assertIn('without a write, run or check',task['escalation'])
        self.assertEqual(task['steps'],25)
        # Progress without loops passes the old 12-step default.
        uid=lai.submit('demo','fix')
        replies=iter([*(dict(action='read',path='calc.py',offset=i % 9) for i in range(20)),
                      dict(action='write',path='calc.py',text=FIX),dict(action='finish',summary='done')])
        with patch.object(agent,'IDLE_STEPS',100),patch.object(agent,'WRITE_FIRST',100),patch.object(agent,'REPEAT_READS',100):
            task=self.run_task(uid,replies)
        self.assertEqual((task['status'],task['steps']),('passed',22))

    def test_repeated_failure_is_a_loop(self):
        with patch.dict(lai.CFG['projects']['demo'],commands={'t':['python','-c','1/0']}):
            uid=lai.submit('demo','fix')
            task=lai.read(lai.folder(uid)/'task.json')
            task.update(status='running',start=0)
            replies=iter([dict(action='run',name='t')]*6)
            def infer(messages,limit,*a,**k):
                return json.dumps(next(replies)),dict(total_tokens=1),{}
            with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=1,output='ZeroDivisionError')]):
                runner.run(task)
        self.assertIn('failed the same way 3 times',task['escalation'])

    def test_uncapped_clock_still_cancels(self):
        remaining=common.task_clock({},self.d,0)
        self.assertEqual(remaining(),common.UNCAPPED_SLICE)
        (self.d/'cancel').touch()
        with self.assertRaises(InterruptedError):
            remaining()


class BriefLimitTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p=patch.object(store,'S',Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)

    def test_brief_scales_with_context(self):
        brief='b'*12000
        uid=lai.submit('demo','fix','developer',context=16384,shared=brief)  # 12k chars fit 16k tokens
        self.assertEqual(len(lai.read(lai.folder(uid)/'task.json')['shared']),12000)
        with self.assertRaisesRegex(ValueError,'Raise context'):
            lai.submit('demo','fix','developer',context=8192,shared=brief)
        with self.assertRaisesRegex(ValueError,'up to 32000'):
            lai.submit('demo','fix','developer',context=65536,shared='b'*32001)


class EditVisibilityTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),permissions=dict(edit='allow',docker='allow'))):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()

    def test_goal_naming_an_uncommitted_file_is_refused(self):
        (self.d/'demo'/'new_tool.py').write_text('x=1\n')
        with self.assertRaisesRegex(ValueError,r'new_tool.py \(not committed at HEAD\)'):
            lai.submit('demo','Fix new_tool.py so x is 2.')
        lai.submit('demo','Create made_up.py from scratch.')  # files to be created are fine
        with self.assertRaisesRegex(ValueError,'Goal too long: 32001'):
            lai.submit('demo','x'*32001,context=65536)
        with self.assertRaisesRegex(ValueError,'credential'):
            lai.submit('demo','use password=hunter2')

    def test_uncommitted_file_in_a_live_mount_is_read_live(self):
        notes=self.d/'demo'/'notes'
        notes.mkdir()
        (notes/'APPROVED.md').write_text('approved: hero_a\n')
        (notes/'secret.md').write_text('x\n')
        with patch.dict(lai.CFG['projects']['demo'],live_mounts={'tree':{'path':str(self.d/'demo')}},access={'read':['*']}):
            uid=lai.submit('demo','Use notes/APPROVED.md and /live/tree/calc.py to fix add in calc.py.')
            task=lai.read(lai.folder(uid)/'task.json')
            self.assertEqual(task['live_names'],{'notes/APPROVED.md':'/live/tree/notes/APPROVED.md'})
            self.assertEqual(set(task['access']['granted']['read']),{'/live/tree/notes/APPROVED.md','/live/tree/calc.py'})
            with self.assertRaisesRegex(ValueError,r'secret.md \(not committed'):
                lai.submit('demo','Read notes/secret.md.')  # the deny list still applies to the live tree
            prompts=[]
            replies=iter([dict(action='read',path='notes/APPROVED.md'),dict(action='write',path='calc.py',text=FIX),
                          dict(action='finish',summary='done'),dict(action='finish',summary='done')])
            def infer(messages,*a,**k):
                prompts.append([dict(m) for m in messages])
                return json.dumps(next(replies)),dict(total_tokens=1),{}
            with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
                agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn('Contents of notes/APPROVED.md (live, read-only):\napproved: hero_a',prompts[0][1]['content'])
        self.assertIn('approved: hero_a',prompts[1][-1]['content'])

    def test_named_file_is_preloaded_and_missing_file_is_explained(self):
        uid=lai.submit('demo','Fix add in calc.py.')
        task=lai.read(lai.folder(uid)/'task.json')
        prompts=[]
        replies=iter([dict(action='read',path='nope.py'),dict(action='write',path='calc.py',text=FIX),
                      dict(action='finish',summary='done'),dict(action='finish',summary='done')])
        def infer(messages,*a,**k):
            prompts.append([dict(m) for m in messages])
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn('Contents of calc.py:\ndef add',prompts[0][1]['content'])
        self.assertIn('nope.py is not in this task',prompts[1][-1]['content'])
        self.assertEqual(task['status'],'passed')


class ReplyCapTests(EditVisibilityTests):
    def test_cut_off_reply_is_explained_and_cap_is_large(self):
        uid=lai.submit('demo','Fix add in calc.py.')
        task=lai.read(lai.folder(uid)/'task.json')
        seen=[]
        replies=iter([('{"action":"write","path":"calc.py","text":"def add(a, b',{'finish_reason':'length'}),
                      (json.dumps(dict(action='write',path='calc.py',text=FIX)),{}),
                      (json.dumps(dict(action='finish',summary='done')),{}),(json.dumps(dict(action='finish',summary='done')),{})])
        def infer(messages,limit,*a,**k):
            seen.append((limit,messages[-1]['content'] if isinstance(messages[-1]['content'],str) else ''))
            raw,timing=next(replies)
            return raw,dict(total_tokens=1),timing
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertEqual(task['status'],'passed')
        self.assertGreater(seen[0][0],2048)
        self.assertIn('cut off',seen[1][1])

    def test_committed_file_outside_patterns_is_named(self):
        import subprocess
        repo=self.d/'demo'
        (repo/'notes').mkdir()
        (repo/'notes'/'plan.txt').write_text('plan')
        subprocess.run(['git','-C',str(repo),'add','notes/plan.txt'],check=True,capture_output=True)
        subprocess.run(['git','-C',str(repo),'-c','user.name=t','-c','user.email=t@localhost','commit','-qm','notes'],check=True,capture_output=True)
        with patch.dict(lai.CFG['projects']['demo'],files=['*.py']):
            with self.assertRaisesRegex(ValueError,r'notes/plan.txt \(outside the project file patterns\)'):
                lai.submit('demo','Follow notes/plan.txt.')


class RefusedWriteTests(EditVisibilityTests):
    def test_refused_writes_are_explained_and_do_not_count_as_progress(self):
        with patch.dict(lai.CFG['projects']['demo'],editable=['lai_*.py']):
            with self.assertRaisesRegex(ValueError,r'tools/extra.py \(new file, but not editable'):
                lai.submit('demo','Create tools/extra.py.')
            uid=lai.submit('demo','Fix add.')
            task=lai.read(lai.folder(uid)/'task.json')
            seen=[]
            def infer(messages,*a,**k):
                seen.append(messages[-1]['content'])
                return json.dumps(dict(action='write',path='calc.py',text=FIX)),dict(total_tokens=1),{}
            with patch.object(agent,'infer',infer),self.assertRaisesRegex(RuntimeError,'Loop'):
                agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn('calc.py is not editable in this task. Editable paths match: lai_*.py',seen[1])
        # The same refused write twice gets the refusal quoted back; a third ends the task.
        self.assertIn('refused again with: "Not written: calc.py is not editable',seen[2])
        self.assertEqual(task['steps'],3)


class AgentScriptTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),image='img',
                             permissions=dict(edit='allow',docker='allow'),commands={'render':['python','r.py']},
                             agent_scripts=['render'])):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()

    def test_job_gets_every_written_file_and_follow_up_keeps_a_text_model(self):
        vision=next(k for k,m in lai.CFG['models'].items() if m.get('mmproj'))
        with patch.dict(lai.CFG['projects']['demo'],editable=['*.py','round/*'],files=['*.py','round/*']):
            uid=lai.submit('demo','Copy calc.py and test_calc.py to round/, fix add, render it.',access={'write':['round/*']})
            task=lai.read(lai.folder(uid)/'task.json')
            replies=iter([dict(action='copy',path=['calc.py','test_calc.py'],to='round/'),
                          dict(action='replace',path='round/calc.py',edits=[dict(old='a - b',text='a + b')]),
                          dict(action='queue_script',name='render',files=['round/calc.py']),
                          dict(action='finish',summary='queued',follow_up_model=vision),
                          dict(action='finish',summary='queued',follow_up_model=vision)])
            def infer(messages,*a,**k):
                return json.dumps(next(replies)),dict(total_tokens=1),{}
            with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
                agent.execute(task,lai.folder(uid),lai.save)
        job=lai.read(lai.folder(task['queued_scripts'][0])/'task.json')
        self.assertEqual(set(job['files']),{'round/calc.py','round/test_calc.py'})  # the unchanged copy goes too
        follow=lai.read(lai.folder(task['follow_up'])/'task.json')
        self.assertEqual(follow['model'],task['model'])  # not the vision model named by mistake

    def test_a_goal_that_says_queue_script_cannot_finish_without_queueing(self):
        uid=lai.submit('demo','Fix add in calc.py, then queue_script render.')
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter([dict(action='write',path='calc.py',text=FIX),
                      dict(action='finish',summary='9 outputs: a.png, b.png'),
                      dict(action='queue_script',name='render',files=['calc.py']),
                      dict(action='finish',summary='queued'),dict(action='finish',summary='queued')])
        prompts=[]
        def infer(messages,*a,**k):
            prompts.append(messages[-1]['content'])
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn('Not finished: the goal asks you to queue_script',prompts[2])
        self.assertEqual(task['status'],'passed')
        self.assertEqual(len(task['queued_scripts']),1)

    def test_finishing_again_and_again_without_the_queue_escalates(self):
        uid=lai.submit('demo','Fix add in calc.py, then queue_script render.')
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter([dict(action='write',path='calc.py',text=FIX)]+[dict(action='finish',summary='done')]*4)
        def infer(messages,*a,**k):
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            with self.assertRaisesRegex(RuntimeError,'without queueing'):
                agent.execute(task,lai.folder(uid),lai.save)

    def test_then_finish_is_dropped_and_a_bad_step_is_named(self):
        uid=lai.submit('demo','Fix add in calc.py, then queue_script render.')
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter([dict(action='write',path='calc.py',text=FIX),
                      dict(action='queue_script',name='render',files=['calc.py'],then=['polish']),
                      dict(action='queue_script',name='render',files=['calc.py'],then='finish'),
                      dict(action='finish',summary='queued'),dict(action='finish',summary='queued')])
        prompts=[]
        def infer(messages,*a,**k):
            prompts.append(messages[-1]['content'])
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn("then holds 'polish', which is not a step",prompts[2])
        job=lai.read(lai.folder(task['queued_scripts'][0])/'task.json')
        self.assertFalse(job.get('then'))

    def test_queue_script_refuses_python_that_does_not_parse(self):
        uid=lai.submit('demo','Fix add in calc.py, then render it.')
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter([dict(action='write',path='calc.py',text="def add(a, b):\n    return 'a + b\n"),
                      dict(action='queue_script',name='render',files=['calc.py']),
                      dict(action='write',path='calc.py',text=FIX),
                      dict(action='queue_script',name='render',files=['calc.py']),
                      dict(action='finish',summary='queued'),dict(action='finish',summary='queued')])
        prompts=[]
        def infer(messages,*a,**k):
            prompts.append(messages[-1]['content'])
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn('Not queued: calc.py line 2: unterminated string literal',prompts[2])
        self.assertEqual(len(task['queued_scripts']),1)  # only the fixed version was queued

    def test_agent_queues_a_job_and_a_follow_up_continues_with_its_results(self):
        uid=lai.submit('demo','Fix add in calc.py, then render it.')
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter([dict(action='write',path='calc.py',text=FIX),
                      dict(action='queue_script',name='nope'),
                      dict(action='queue_script',name='render',files=['secret.txt']),
                      dict(action='queue_script',name='render',args=['--fast'],files=['calc.py'],then=['vision'],
                           vision={'questions':[{'q':'Is it red?'}]}),
                      dict(action='finish',summary='queued the render'),dict(action='finish',summary='queued the render')])
        prompts=[]
        def infer(messages,*a,**k):
            prompts.append([dict(m) for m in messages])
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn('queue_script',prompts[0][0]['content'])
        self.assertIn("name 'nope' is not a command agent tasks may queue. Allowed: render",prompts[2][-1]['content'])
        self.assertIn('secret.txt is not a file',prompts[3][-1]['content'])
        self.assertEqual(task['status'],'passed')
        job=lai.read(lai.folder(task['queued_scripts'][0])/'task.json')
        self.assertEqual((job['script'],job['args'],job['spawned_by']),('render',['--fast'],uid))
        self.assertIn('def add',job['files']['calc.py'])
        self.assertEqual(set(job['files']),{'calc.py'})
        follow=lai.read(lai.folder(task['follow_up'])/'task.json')
        self.assertEqual((follow['after'],follow['continuation'],follow['resume_from'],follow['status']),
                         ([job['id']],1,uid,'queued'))
        job.update(status='passed',summary='8 renders',script_result={'render':{'ok':True}},image_names={'output-0.png':'a.png'})
        lai.save(job)
        note=agent.continuation_note(follow)
        self.assertIn('Continuation 1',note)
        self.assertIn('a.png',note)
        self.assertIn('"ok": true',note)
        self.assertIn('The jobs passed',note)
        job.update(status='escalated',escalation='Script render exited 1',
                   summary='Traceback (most recent call last):\n'+'  File x\n'*80+'AssertionError: seeds must be 8')
        lai.save(job)
        note=agent.continuation_note(follow)
        self.assertIn('AssertionError: seeds must be 8',note)  # the cause, at the end of the output
        self.assertIn('A job failed',note)
        self.assertIn("To requeue it: queue_script name='render'",note)
        self.assertIn('"files": ["calc.py"]',note)
        # The follow-up that fixes it gets a few reads, then is told to fix and requeue.
        replies=iter([*[dict(action='read',path='calc.py',lines=f'{n}-{n}') for n in range(1,6)],
                      dict(action='finish',summary='cannot fix'),dict(action='finish',summary='cannot fix')])
        prompts=[]
        def infer2(messages,*a,**k):
            prompts.append(messages[-1]['content'])
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer2),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            try:
                agent.execute(follow,lai.folder(follow['id']),lai.save)
            except Exception:
                pass
        self.assertIn('a fix after a failed job gets 4 reads',prompts[5])


class FileToolTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),permissions=dict(edit='allow',docker='allow'),
                             editable=['calc*.py'],files=['*.py'])):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()

    def test_copy_then_replace_several_and_read_by_lines(self):
        uid=lai.submit('demo','Copy calc.py to calc2.py and make add2 return the sum.')
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter([dict(action='read',path='calc.py',lines='2-2'),
                      dict(action='copy',path='calc.py',to='calc2.py'),
                      dict(action='replace',path='calc2.py',edits=[dict(old='def add',text='def add2'),dict(old='nope',text='x')]),
                      dict(action='replace',path='calc2.py',edits=[dict(old='def add',text='def add2'),dict(old='a - b',text='a + b')]),
                      dict(action='finish',summary='copied and fixed'),dict(action='finish',summary='copied and fixed')])
        prompts=[]
        def infer(messages,*a,**k):
            prompts.append(messages[-1]['content'])
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn('2:     return a - b',prompts[1])
        self.assertIn('copied to calc2.py',prompts[2])
        self.assertIn('edit 2 old text occurs 0 times',prompts[3])
        self.assertEqual(task['status'],'passed')
        self.assertIn('+def add2(a, b):\n+    return a + b',(lai.folder(uid)/'change.patch').read_text('utf8'))

    def test_a_copy_is_edited_not_rewritten(self):
        uid=lai.submit('demo','Copy calc.py to calc2.py and fix add.')
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter([dict(action='copy',path='calc.py',to='calc2.py'),
                      dict(action='write',path='calc2.py',text='print("Jobs completed.")\n'),
                      dict(action='write',path='calc2.py',text='def add(a, b):\n    return a - b\n\ndef add(a, b):\n    return a + b\n'),
                      dict(action='finish',summary='fixed'),dict(action='finish',summary='fixed')])
        prompts=[]
        def infer(messages,*a,**k):
            prompts.append(messages[-1]['content'])
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with (patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]),
              patch.object(agent,'COPIED_ROWS',1)):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn('is a copy of calc.py, and this text keeps only 0 of its 2 lines',prompts[2])
        self.assertTrue(prompts[3].startswith('Written'),prompts[3])  # keeps both lines: an edit
        self.assertEqual(task['copied'],{'calc2.py':'calc.py'})
        self.assertEqual(task['status'],'passed')

    def test_excerpt_by_lines(self):
        text='\n'.join(f'row {i}' for i in range(1,11))
        self.assertEqual(agent.excerpt(text,dict(lines='3-4'),'f'),'3: row 3\n4: row 4\n[10 lines in all]')
        self.assertIn('lines must look like',agent.excerpt(text,dict(lines='x'),'f'))
        self.assertEqual(agent.excerpt(text,dict(lines='9-'),'f'),'9: row 9\n10: row 10')  # open range: to the end
        with patch.object(agent,'LINE_CHARS',20):
            self.assertIn('lines="3-10"',agent.excerpt(text,dict(lines='1-10'),'f'))


class ArtRoundTests(TestCase):
    def test_recipe_only_for_art_rounds(self):
        self.assertTrue(agent.ART_ROUND.search('Run an art round for hero smile'))
        self.assertTrue(agent.ART_ROUND.search('Art-round: port r11'))
        self.assertFalse(agent.ART_ROUND.search('Fix the start round art'))
        self.assertIn('ONE copy action',agent.ART_RECIPE)


class LiveCopyTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        self.tree=self.d/'tree'
        (self.tree/'route').mkdir(parents=True)
        (self.tree/'route'/'r11.py').write_text("import sys\nsys.path.insert(0, r'D:\\src\\tools')\nSEEDS=[1]\n")
        (self.tree/'route'/'lib.py').write_text('def f():\n    return 1\n')
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),permissions=dict(edit='allow',docker='allow'),
                             editable=['*.py','round/*'],files=['*.py','round/*'],live_mounts={'tree':{'path':str(self.tree)}},
                             access={'read':['*']})):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()

    def test_folder_grant_copy_list_and_repeat_read(self):
        uid=lai.submit('demo','Port /live/tree/route into round/ and make SEEDS [2].',access={'read':['/live/tree/route'],'write':['round/*']})
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter([dict(action='read',path='/live/tree/route/r11.py'),
                      dict(action='read',path='/live/tree/route/r11.py'),
                      dict(action='copy',path=['/live/tree/route/r11.py','/live/tree/route/lib.py'],to='round/'),
                      dict(action='replace',path='round/r11.py',edits=[dict(old='SEEDS=[1]',text='SEEDS=[2]')]),
                      dict(action='finish',summary='ported'),dict(action='finish',summary='ported')])
        prompts=[]
        def infer(messages,*a,**k):
            prompts.append(messages[-1]['content'])
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn('SEEDS=[1]',prompts[1])  # a file under a granted folder is readable
        self.assertIn('Already read',prompts[2])
        self.assertIn('copied to round/r11.py, round/lib.py',prompts[3])
        self.assertIn("2: sys.path.insert(0, r'D:\\src\\tools')",prompts[3])
        self.assertEqual(task['status'],'passed')
        patch_text=(lai.folder(uid)/'change.patch').read_text('utf8')
        self.assertIn('+SEEDS=[2]',patch_text)
        self.assertIn('b/round/lib.py',patch_text)

    def test_outside_the_grant_is_refused_with_advice(self):
        import access
        task=dict(access=dict(granted=dict(read=['/live/tree/route'])))
        self.assertTrue(access.live_readable(lai.CFG['projects']['demo'],task,'/live/tree/route/lib.py').is_file())
        with self.assertRaisesRegex(ValueError,'cannot be added while the task runs'):
            access.live_readable(lai.CFG['projects']['demo'],task,'/live/tree/routes.py')


class ArtReadBudgetTests(LiveCopyTests):
    def test_art_round_copies_before_reading_everything(self):
        for n in range(3):
            (self.tree/'route'/f'm{n}.py').write_text(f'X={n}\n')
        uid=lai.submit('demo','Art round: port /live/tree/route into round/.',access={'read':['/live/tree/route'],'write':['round/*']})
        task=lai.read(lai.folder(uid)/'task.json')
        reads=[dict(action='read',path=f'/live/tree/route/{n}') for n in ('m0.py','m1.py','m2.py','lib.py')]
        replies=iter([*reads,dict(action='copy',path=['/live/tree/route/lib.py'],to='round/'),
                      dict(action='read',path='round/lib.py',lines='1-'),
                      dict(action='finish',summary='ported'),dict(action='finish',summary='ported')])
        prompts=[]
        def infer(messages,*a,**k):
            prompts.append(messages[-1]['content'])
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]), \
                patch.dict(lai.CFG['projects']['demo'],agent_scripts=['render'],commands={'render':['python','r.py']}):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertIn('Art round recipe',prompts[0])
        self.assertIn('X=2',prompts[3])
        self.assertIn('used its 3 reads before the first write',prompts[4])
        self.assertIn('2:     return 1',prompts[6])  # reads after the copy are free
        self.assertEqual(task['status'],'passed')


class IgnoredPathTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),permissions=dict(edit='allow',docker='allow'),
                             editable=['*.py','out/*'],files=['*.py','out/*'])):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()
        repo=self.d/'demo'
        (repo/'.gitignore').write_text('/out/\n')
        common.git(repo,'add','.gitignore')
        common.git(repo,'-c','user.name=LAI','-c','user.email=demo@localhost','commit','-m','ignore out')

    def test_write_into_a_git_ignored_folder_is_kept(self):
        uid=lai.submit('demo','Write out/round.py with X=1.',access={'write':['out/*']})
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter([dict(action='write',path='out/round.py',text='X=1\n'),
                      dict(action='finish',summary='written'),dict(action='finish',summary='written')])
        def infer(messages,*a,**k):
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertEqual(task['status'],'passed',task.get('escalation'))
        self.assertIn('+X=1',(lai.folder(uid)/'change.patch').read_text('utf8'))


class StartFromTests(TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for p in (patch.object(store,'S',self.d),
                  patch.dict(lai.CFG['projects']['demo'],path=str(self.d/'demo'),permissions=dict(edit='allow',docker='allow'),
                             editable=['*.py','round/*'],files=['*.py','round/*'])):
            p.start()
            self.addCleanup(p.stop)
        lai.demo()

    def run_agent(self,uid,replies):
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter(replies)
        prompts=[]
        def infer(messages,*a,**k):
            prompts.append(messages[-1]['content'] if len(prompts) else messages[1]['content'])
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        return task,prompts

    def test_a_round_starts_from_the_previous_rounds_files(self):
        first=lai.submit('demo','Write round/r1.py.',access={'write':['round/*']})
        task,_=self.run_agent(first,[dict(action='write',path='round/r1.py',text='SEEDS=[1]\n'),
                                     dict(action='finish',summary='r1'),dict(action='finish',summary='r1')])
        self.assertEqual(task['status'],'passed')
        lai.save(task)
        second=lai.submit('demo','Copy round/r1.py to round/r2.py with SEEDS [2].',access={'write':['round/*']},start_from=first)
        task,prompts=self.run_agent(second,[dict(action='copy',path='round/r1.py',to='round/r2.py'),
                                            dict(action='replace',path='round/r2.py',edits=[dict(old='[1]',text='[2]')]),
                                            dict(action='finish',summary='r2'),dict(action='finish',summary='r2')])
        self.assertIn(f'starts from the files of task {first[:8]}',prompts[0])
        self.assertEqual(task['status'],'passed',task.get('escalation'))
        patch_text=(lai.folder(second)/'change.patch').read_text('utf8')
        self.assertIn('+SEEDS=[2]',patch_text)
        self.assertIn('b/round/r1.py',patch_text)  # the inherited round stays part of the chain

    def test_start_from_is_validated(self):
        with self.assertRaisesRegex(ValueError,'start_from must be'):
            lai.submit('demo','x',start_from='0'*32)
        with self.assertRaisesRegex(ValueError,'start_from must be'):
            lai.submit('demo','x',start_from='abc')


class ExistingFileTests(IgnoredPathTests):
    def test_patch_that_does_not_apply_to_the_tree_is_a_warning(self):
        (self.d/'demo'/'out').mkdir()
        (self.d/'demo'/'out'/'round.py').write_text('X=0\n')  # applied by hand earlier
        uid=lai.submit('demo','Write the round file with X=1.',access={'write':['out/*']})
        task=lai.read(lai.folder(uid)/'task.json')
        replies=iter([dict(action='write',path='out/round.py',text='X=1\n'),
                      dict(action='finish',summary='written'),dict(action='finish',summary='written')])
        def infer(messages,*a,**k):
            return json.dumps(next(replies)),dict(total_tokens=1),{}
        with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
            agent.execute(task,lai.folder(uid),lai.save)
        self.assertEqual(task['status'],'passed',task.get('escalation'))
        self.assertIn('already exists in working directory',' '.join(task['warnings']))
