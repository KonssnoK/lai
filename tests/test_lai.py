from unittest import TestCase
from unittest.mock import patch
import tempfile
from pathlib import Path
import json
import agent
import engine
import lai
import store
import creative
import cloud_usage
import bench_report
from bench import paired


class Tests(TestCase):
    def setUp(self):
        # infer() holds while LAI is paused: never read the machine's real pause.json. Tests that need their own state
        # folder still patch store.S again inside.
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        override=patch.object(store,'S',Path(tmp.name))
        override.start()
        self.addCleanup(override.stop)

    def test_stream_counts_and_final_usage(self):
        events=[
            dict(choices=[dict(delta=dict(reasoning_content='private'))],
                 timings=dict(prompt_n=5,cache_n=3,predicted_n=1)),
            dict(choices=[dict(delta=dict(content='OK'))]),
            dict(choices=[dict(delta={},finish_reason='stop')]),
            dict(choices=[],usage=dict(total_tokens=11,completion_tokens=3),
                 timings=dict(prompt_n=5,cache_n=3,predicted_n=3))]
        task=dict(tokens=12,generated_tokens=4)
        snapshots=[]
        with tempfile.TemporaryDirectory() as d,patch.object(engine.HTTP,'stream') as stream:
            response=stream.return_value.__enter__.return_value
            response.iter_lines.return_value=['data: '+json.dumps(e) for e in events]+['data: [DONE]']
            text,usage,timing=engine.infer([],32,30,'low',agent.token_progress(task,Path(d),snapshots.append),plain=True)
            self.assertEqual(text,'OK')
            self.assertEqual(snapshots[0].pop('live')['predicted_n'],1)
            self.assertEqual(snapshots[0],dict(tokens=21,generated_tokens=5))
            self.assertEqual(task['tokens'],12)
            self.assertEqual(usage['total_tokens'],11)
            self.assertEqual(timing['finish_reason'],'stop')
            response.iter_lines.return_value=['data: '+json.dumps(events[0])]
            with self.assertRaisesRegex(RuntimeError,'Incomplete'):
                engine.infer([],32,30,progress=lambda _:None)

    def test_throughput(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'server.log'
            p.write_text('| prompt eval time = 20 ms / 4 tokens\n'
                         '| eval time = 100 ms / 6 tokens\n| eval time = 200 ms / 6 tokens\n')
            self.assertEqual(bench_report.rates(p),dict(prompt_tps=200,generation_tps=40))
            record=dict(seconds=4,tokens=120,output_tokens=20)
            (Path(d)/'pair').mkdir()
            lai.write(Path(d)/'pair'/'paired.json',dict(baseline=record,hybrid=record))
            data=cloud_usage.aggregate(Path(d))
            self.assertEqual(data['baseline_throughput']['validated_per_minute'],15)
            self.assertEqual(data['hybrid_throughput']['output_tokens_per_second'],5)

    def test_live_prompt_decode_and_expiry(self):
        prefill=engine.prompt_timing(dict(total=24000,cache=1000,processed=1600,time_ms=4000))
        self.assertEqual(prefill['prompt_per_second'],150)
        self.assertEqual(prefill['prompt_n'],600)
        rows=[dict(status='running',live=dict(prefill,at=90)),
              dict(status='running',live=dict(at=99,prompt_per_second=320,predicted_n=10,predicted_per_second=12)),
              dict(status='passed',live=dict(prefill,at=90)),
              dict(status='running',approval={'kind':'edit'},live=dict(prefill,at=90))]
        self.assertEqual(lai.live_rates(rows,100),dict(active=2,prompt_per_second=150,predicted_per_second=12))
        self.assertIsNone(lai.live_rates(rows,150)['predicted_per_second'])
        self.assertIsNone(lai.live_rates(rows,150)['prompt_per_second'])

    def test_cloud_acceptance(self):
        self.assertTrue(paired.valid('def add(a,b): return a + b'))
        self.assertFalse(paired.valid(paired.SOURCE))
        self.assertFalse(paired.valid('def add(a,b): return a + b\nprint(0)'))

    def test_context_queue(self):
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)),patch.dict(engine.CFG,queue_limit=2):
            uid=lai.submit('demo','inspect',role='reviewer')
            self.assertEqual(lai.result(uid)['context'],8192)
            uid=lai.submit('demo','fix',context=32768)
            self.assertEqual(lai.result(uid)['context'],32768)
            with self.assertRaisesRegex(ValueError,'Queue full'):
                lai.submit('demo','overflow')
            for value in (0,-1,engine.CFG['max_context']+1):
                with self.assertRaisesRegex(ValueError,'Context'):
                    lai.submit('demo','invalid',context=value)

    def test_approved_workflows_only(self):
        for role,workflow in [('creative','external'),('developer','diagnostic')]:
            with self.assertRaisesRegex(ValueError,'Workflow'):
                lai.submit('demo','render',role=role,workflow=workflow)
        with self.assertRaises(RuntimeError):
            creative.png_size(b'\x89PNG\r\n\x1a\ntruncated')

    def test_paired_telemetry(self):
        line=json.dumps({'type':'turn.completed','usage':dict(input_tokens=12,cached_input_tokens=4,output_tokens=8)})
        self.assertEqual(cloud_usage.totals([line,line]),dict(tokens=40,cached=8,turns=2))
        with self.assertRaises(ValueError):
            cloud_usage.totals([line,'{"type":"turn.failed"}'])
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)):
            self.assertIsNone(cloud_usage.aggregate(store.S))
            uid=lai.submit('demo','fix')
            task=lai.read(lai.folder(uid)/'task.json')
            task.update(tokens=99,status='passed',validation=[dict(exit=0)])
            lai.save(task)
            a,b=Path(d)/'a',Path(d)/'b'
            a.write_text(line)
            b.write_text(line+'\n'+line)
            cloud_usage.record(uid,a,b)
            self.assertEqual(lai.metrics()['paired_usage']['saved_tokens'],-20)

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

    def test_command_and_targeted_edit(self):
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)),patch.dict(
                lai.CFG['projects']['demo'],path=str(Path(d)/'demo'),permissions=dict(edit='allow',docker='allow')):
            lai.demo()
            uid=lai.submit('demo','fix')
            task=lai.read(lai.folder(uid)/'task.json')
            replies=iter([dict(action='run',name='unknown'),
                          dict(action='run',name='inspect',args=['unexpected']),
                          dict(action='replace',path='calc.py',old='a - b',new='a + b'),
                          dict(action='finish',summary='Fixed addition')])
            with patch.object(agent,'infer',side_effect=lambda *a:(json.dumps(next(replies)),dict(total_tokens=5),{})),patch.object(
                    agent,'check',return_value=[dict(exit=0,output='ok')]) as check:
                agent.execute(task,lai.folder(uid),lai.save)
            self.assertEqual(check.call_count,2)
            self.assertEqual(check.call_args_list[0].args[3]['checks'],[['python','-m','unittest','-v']])
            self.assertEqual(task['status'],'passed')
            self.assertIn('return a + b',lai.detail(uid,'patch'))
            self.assertIn('return a - b',(store.S/'demo/calc.py').read_text())

    def test_compaction_after_replace(self):
        """A replace edit must not break later history compaction."""
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)),patch.dict(
                lai.CFG['projects']['demo'],path=str(Path(d)/'demo'),permissions=dict(edit='allow',docker='allow')):
            lai.demo()
            uid=lai.submit('demo','fix',context=4096)
            task=lai.read(lai.folder(uid)/'task.json')
            pad='x'*1500
            replies=iter([dict(action='replace',path='calc.py',old='a - b',text='a + b',note=pad),
                          dict(action='read',path='calc.py',note=pad),
                          dict(action='finish',summary='Fixed addition')])
            with patch.object(agent,'infer',side_effect=lambda *a:(json.dumps(next(replies)),dict(total_tokens=5),{})),patch.object(
                    agent,'check',return_value=[dict(exit=0,output='ok')]):
                agent.execute(task,lai.folder(uid),lai.save)
            self.assertEqual(task['status'],'passed')
            self.assertTrue(task['compacted'])
            self.assertIn('return a + b',lai.detail(uid,'patch'))

    def test_retry_model(self):
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)):
            uid=lai.submit('demo','fix',model='small',context=8192)
            task=lai.read(lai.folder(uid)/'task.json')
            task['status']='escalated'
            lai.save(task)
            repeat=lai.result(lai.retry(uid,'q38'))
            self.assertEqual((repeat['model'],repeat['context']),('q38',8192))

    def test_retry_raises_context_after_context_full(self):
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)),patch.dict(lai.CFG,max_context=65536,context_pool=65536):
            uid=lai.submit('demo','fix',context=16384)
            task=lai.read(lai.folder(uid)/'task.json')
            task.update(status='escalated',escalation='RuntimeError Context window full: the prompt needs about 19970 of 16384 '
                        'tokens. Raise context, attach less or read smaller slices.')
            lai.save(task)
            self.assertEqual(lai.result(lai.retry(uid))['context'],32768)
            self.assertEqual(lai.result(lai.retry(uid,context=24576))['context'],24576)
            task['escalation']=task['escalation'].replace('19970','70000')
            lai.save(task)
            with self.assertRaisesRegex(ValueError,'maximum is 65536'):
                lai.retry(uid)

    def test_gate(self):
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)),patch.dict(lai.CFG['projects']['demo'],path=str(Path(d)/'demo'),permissions=dict(edit='allow',docker='allow')):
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


class SettingsTests(TestCase):
    def test_invalid_dashboard_settings_keep_last_values(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'state').mkdir()
            before=dict(engine.tuning())
            bad=dict(before,default_model='removed-model')
            lai.write(root/'state'/'dashboard-settings.json',bad)
            with patch.object(store,'ROOT',root),patch.object(store,'S',root/'state'), \
                    patch.object(store,'refresh_catalog',return_value=False), \
                    patch('sys.stderr') as err:
                lai.refresh_settings()
                lai.refresh_settings()
                (root/'state'/'dashboard-settings.json').write_text('{broken','utf8')
                lai.refresh_settings()
            self.assertEqual(engine.tuning(),before)
            # Each distinct problem is reported once, not on every scheduler pass.
            self.assertEqual(sum('Ignoring' in str(c) for c in err.write.call_args_list),2)

    def test_catalog_reload_includes_roles(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(engine.CFG),patch.object(engine,'_revision',None):
            root=Path(d)
            (root/'config.json').write_bytes((engine.ROOT/'config.json').read_bytes())
            lai.write(root/'local.json',dict(roles={'translator':'Translate files.'},writers=['translator'],reserve_mb=1024))
            with patch.object(engine,'ROOT',root):
                self.assertTrue(engine.refresh_catalog())
            self.assertIn('translator',engine.CFG['roles'])
            self.assertIn('developer',engine.CFG['roles'])
            self.assertEqual((engine.CFG['writers'],engine.CFG['reserve_mb']),(['translator'],1024))
            lai.write(root/'local.json',dict(role_context={'reviewer':10**7}))
            with patch.object(engine,'ROOT',root),patch.object(engine,'_revision',None):
                self.assertFalse(engine.refresh_catalog())
            self.assertEqual(engine.CFG['reserve_mb'],1024)

    def test_clear_errors(self):
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)):
            with self.assertRaisesRegex(ValueError,'Unknown task'):
                lai.retry('0'*32)
            uid=lai.submit('demo','fix')
            with self.assertRaisesRegex(ValueError,'log or patch'):
                lai.detail(uid,'task')
            with self.assertRaisesRegex(ValueError,'No patch'):
                lai.detail(uid,'patch')
            with self.assertRaisesRegex(ValueError,'non-negative'):
                lai.detail(uid,'log',-1)
            root=Path(d)
            (root/'models').mkdir()
            (root/'models'/'tiny.gguf').write_bytes(b'gguf')
            with patch.object(engine,'ROOT',root),patch.dict(engine.CFG['models'],tiny=dict(file='tiny.gguf',gpu_mb=1)), \
                    patch.object(engine,'hardware',return_value=dict(ram_free_mb=10**6)), \
                    self.assertRaisesRegex(RuntimeError,'llama-server.exe missing'):
                engine.Engine().load('tiny','cpu')


class DispatchTests(TestCase):
    def test_unknown_denied_and_malformed_actions(self):
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)),patch.dict(
                lai.CFG['projects']['demo'],path=str(Path(d)/'demo'),permissions=dict(edit='allow',docker='allow')):
            lai.demo()
            uid=lai.submit('demo','fix')
            task=lai.read(lai.folder(uid)/'task.json')
            replies=iter(['{"action":"shell"}','{"action":"attach","path":"calc.py"}','not json',
                          '{"action":"replace","path":"calc.py","text":"x"}','{"action":"list"}',
                          json.dumps(dict(action='write',path='calc.py',text='def add(a, b):\n    return a + b\n')),
                          '{"action":"finish","summary":"done"}'])
            with patch.object(agent,'infer',side_effect=lambda *a:(next(replies),dict(total_tokens=5),{})),patch.object(
                    agent,'check',return_value=[dict(exit=0,output='ok')]):
                agent.execute(task,lai.folder(uid),lai.save)
            results=[json.loads(line)['result'] for line in (lai.folder(uid)/'trace.jsonl').read_text().splitlines()
                     if 'result' in json.loads(line)]
            self.assertTrue(results[0].startswith('Action denied'))
            self.assertTrue(results[1].startswith('Action denied'))
            self.assertTrue(results[2].startswith('Invalid action'))
            self.assertIn("Check field 'old'",results[3])
            self.assertIn('calc.py',results[4].splitlines())
            self.assertEqual(task['status'],'passed')


class TaskCacheTests(TestCase):
    def test_scan_reflects_writes_and_returns_copies(self):
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)):
            uid=lai.submit('demo','fix')
            first,=lai.tasks()
            first['status']='mutated'
            self.assertEqual(lai.tasks()[0]['status'],'queued')
            record=lai.read(lai.folder(uid)/'task.json')
            record['status']='running'
            lai.save(record)
            self.assertEqual(lai.tasks()[0]['status'],'running')
            (lai.folder(uid)/'task.json').unlink()
            self.assertEqual(lai.tasks(),[])
            self.assertFalse(any(d in path for path in store._text_cache))


class RoleTests(TestCase):
    def test_aliases_and_project_steps(self):
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)), \
                patch.dict(lai.CFG['projects']['demo'],role_steps={'automation':40,'reviewer':64},role_context={'analyst':4096}):
            uid=lai.submit('demo','automate',role='automation')
            task=lai.read(lai.folder(uid)/'task.json')
            self.assertEqual((task['role'],task['role_hint']),('developer','automation'))
            self.assertEqual(engine.role_spec('automation',lai.CFG['projects']['demo'])['steps'],40)
            self.assertEqual(engine.role_spec('developer',lai.CFG['projects']['demo'])['steps'],32)
            self.assertEqual(engine.role_spec('research',lai.CFG['projects']['demo'])['steps'],64)
            self.assertEqual(lai.read(lai.folder(lai.submit('demo','look',role='analyst'))/'task.json')['context'],4096)
            with self.assertRaisesRegex(ValueError,'Unknown role'):
                lai.submit('demo','x',role='wizard')
            with self.assertRaisesRegex(ValueError,'not approved'):
                lai.submit('demo','x',role='reviewer',workflow='diagnostic')
        options=lai.options()
        self.assertEqual(options['roles'],['developer','reviewer','creative'])
        self.assertEqual(options['role_aliases']['tester'],'developer')
        self.assertEqual(options['role_edits'],dict(developer=True,reviewer=False,creative=False))

    def test_older_config_keys(self):
        with patch.dict(engine.CFG,roles=dict(engine.CFG['roles'],translator='Translate files.'),writers=['translator'],
                        role_context={'translator':4096},role_steps={'translator':5}):
            spec=engine.role_spec('translator')
            self.assertEqual((spec['prompt'],spec['edits'],spec['context'],spec['steps']),('Translate files.',True,4096,5))
            self.assertFalse(engine.role_spec('reviewer')['edits'])
            self.assertTrue(engine.valid_role('Translate files.'))
            self.assertFalse(engine.valid_role(dict(prompt='x',edits='yes')))


class TokenAccountingTests(TestCase):
    def test_account_separates_cached_work(self):
        from common import account
        t=dict(tokens=0)
        account(t,dict(total_tokens=1000,prompt_tokens=950,completion_tokens=50,prompt_tokens_details=dict(cached_tokens=900)))
        account(t,dict(total_tokens=100,prompt_tokens=90,completion_tokens=10),dict(cache_n=80))
        self.assertEqual((t['tokens'],t['cached_tokens'],t['new_tokens'],t['generated_tokens']),(1100,980,120,60))
        summary=lai.summarize(dict(t,id='a'*32,validation=[],seconds=10))
        self.assertEqual((summary['generated_per_second'],summary['new_tokens_per_second']),(6,12))
        self.assertNotIn('tokens_per_second',summary)

    def run_steps(self,replies,usage,**cfg):
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)),patch.dict(
                lai.CFG['projects']['demo'],path=str(Path(d)/'demo'),permissions=dict(edit='allow',docker='allow')), \
                patch.dict(lai.CFG,**cfg):
            lai.demo()
            uid=lai.submit('demo','fix',context=8192)
            task=lai.read(lai.folder(uid)/'task.json')
            sent=[]
            def infer(messages,limit,*a):
                sent.append(limit)
                return json.dumps(next(replies)),dict(usage),{}
            with patch.object(agent,'infer',infer),patch.object(agent,'check',return_value=[dict(exit=0,output='ok')]):
                try:
                    agent.execute(task,lai.folder(uid),lai.save)
                except RuntimeError as error:
                    return task,str(error),sent
            return task,None,sent

    def test_cached_prompts_do_not_exhaust_the_budget(self):
        # Ten steps that each resend a 3000-token prompt, almost all of it cached.
        usage=dict(total_tokens=3050,prompt_tokens=3000,completion_tokens=50,prompt_tokens_details=dict(cached_tokens=2950))
        replies=iter([dict(action='read',path='calc.py',offset=i) for i in range(9)]+[dict(action='write',path='calc.py',text='def add(a, b):\n    return a + b\n'),
                      dict(action='finish',summary='done')])
        task,error,_=self.run_steps(replies,usage,max_tokens=6000,max_steps=20,role_steps={})
        self.assertIsNone(error)
        self.assertEqual(task['status'],'passed')
        self.assertGreater(task['tokens'],6000)
        self.assertLess(task['new_tokens'],6000)

    def test_budget_and_window_errors_are_distinct(self):
        usage=dict(total_tokens=3050,prompt_tokens=3000,completion_tokens=50)
        _,error,_=self.run_steps(iter([dict(action='read',path='calc.py')]*20),usage,max_tokens=7000)
        self.assertIn('Token budget reached',error)
        pad='x'*9000
        _,error,_=self.run_steps(iter([dict(action='read',path='calc.py',note=pad)]*20),dict(total_tokens=5),max_tokens=10**6)
        self.assertIn('Context window full',error)

    def test_estimate_calibrates_from_server_count(self):
        session=object.__new__(agent.Session)
        session.messages=[dict(role='user',content='x'*2968)]
        session.vision=False
        session.ratio=1.0
        self.assertEqual(session.estimate(),3000)
        session.calibrate(dict(prompt_tokens=1000))
        self.assertAlmostEqual(session.ratio,1.15/3,3)
        self.assertAlmostEqual(session.estimate(),1150,0)
        session.calibrate(dict(prompt_tokens=10))
        self.assertEqual(session.ratio,.25)
        session.messages.append(dict(role='user',content=[{'type':'text','text':'img'}]))
        session.calibrate(dict(prompt_tokens=3000))
        self.assertEqual(session.ratio,.25)
        self.assertEqual(session.estimate(),3000*.25+2200)

    def test_submit_warns_about_large_text_inputs(self):
        with tempfile.TemporaryDirectory() as d,patch.object(store,'S',Path(d)):
            notes=Path(d)/'notes'
            notes.mkdir()
            (notes/'small.md').write_text('ok')
            (notes/'big.md').write_text('word '*20000)
            with patch.dict(lai.CFG['projects']['demo'],mounts={'notes':{'path':str(notes),'files':['*.md']}}):
                self.assertNotIn('warnings',lai.result(lai.submit('demo','read',inputs=['@notes/small.md'],context=8192)))
                warning,=lai.result(lai.submit('demo','read',inputs=['@notes/big.md'],context=8192))['warnings']
            self.assertIn('over 40%',warning)
