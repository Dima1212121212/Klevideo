import json, tempfile, unittest, urllib.error
from pathlib import Path
from unittest.mock import patch
from models import VideoBrief, Reference, duration_bounds
from state import Journal, choose_reference, video_decision, contained
from adapters import ComfyAdapter, StageBlocked, MagoAdapter
from cli import resolve,execute,save
from imagegen_adapter import ImageGenAdapter

class Contracts(unittest.TestCase):
    def test_duration(self):
        self.assertEqual(duration_bounds('1:30'),(90,90))
        self.assertEqual(duration_bounds('60–90s'),(60,90))
        for bad in ['1:99','0s','90-60s','infinite']:
            with self.assertRaises(ValueError): duration_bounds(bad)
    def test_voice_and_conflicts(self):
        for kwargs in [{'idea':''},{'idea':'x','voice':'other'}, {'idea':'x','voice':'klenov','language':'en'}, {'idea':'x','aspect':'9:16'}]:
            with self.assertRaises(ValueError): VideoBrief(**kwargs)
        self.assertEqual(VideoBrief(idea='Две\n\nстроки').idea,'Две\n\nстроки')
    def test_reference_escalation(self):
        ref=Reference(id='r',role='subject',reason='test')
        self.assertEqual(choose_reference(ref,[]),'local')
        self.assertEqual(choose_reference(ref,[7]),'local')
        self.assertTrue(choose_reference(ref,[7,7]).startswith('imagegen:'))
        self.assertEqual(choose_reference(ref.model_copy(update={'exact_text':'25 км'}),[]),'imagegen:exact_text')
        self.assertEqual(choose_reference(ref.model_copy(update={'complex_geometry':True}),[]),'local')
        self.assertEqual(video_decision([7]),'retry')
        self.assertEqual(video_decision([7,7]),'needs_review_no_third_take')
    def test_path(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError): contained(d,'../escape')

class Recovery(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.j=Journal(Path(self.tmp.name)/'state.sqlite'); self.a=ComfyAdapter(self.j)
    def tearDown(self): self.j.db.close(); self.tmp.cleanup()
    def test_known_id_never_submits_twice(self):
        with patch('adapters.request',return_value={'prompt_id':'p'}) as call:
            self.assertEqual(self.a.submit('s',1,{}),'p')
            self.assertEqual(self.a.submit('s',1,{}),'p'); self.assertEqual(call.call_count,1)
    def test_crash_after_submit_before_id(self):
        row=self.j.intent('s',1,'comfy',{})
        history={'p':{'prompt':[0,'p',{}, {'local_video_token':row['token']} ]}}
        with patch('adapters.request',side_effect=[history,{'queue_running':[],'queue_pending':[]}]) as call:
            self.assertEqual(self.a.submit('s',1,{}),'p')
            self.assertEqual(call.call_count,2)
    def test_unknown_never_blind_repeats(self):
        self.j.intent('s',1,'comfy',{})
        with patch('adapters.request',side_effect=[{}, {'queue_running':[],'queue_pending':[]}]) as call:
            with self.assertRaises(StageBlocked): self.a.submit('s',1,{})
            self.assertEqual(call.call_count,2)
    def test_503_and_timeout_record_unknown(self):
        for n,error in enumerate([TimeoutError('test'),urllib.error.HTTPError('http://localhost',503,'test',{},None)]):
            with patch('adapters.request',side_effect=error):
                with self.assertRaises(StageBlocked): self.a.submit(str(n),1,{})
            self.assertEqual(self.j.get(str(n),1,'comfy')['state'],'unknown')
    def test_changed_input_requires_version(self):
        self.j.intent('s',1,'comfy',{'x':1})
        with self.assertRaises(ValueError): self.j.intent('s',1,'comfy',{'x':2})

class Planning(unittest.TestCase):
    def test_mixed_auto_and_cached_resolution(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            b=VideoBrief(idea='Многострочный\n\nрусский бриф.',duration='15s',voice='klenov',language='ru')
            automatic={'style':'научная визуализация','audience':'студенты','aspect':'16:9','purpose':'объяснить'}
            with patch('cli.qwen',return_value={k:{'value':v,'reason':'test'} for k,v in automatic.items()}) as call:
                resolved=resolve(root,b,{'duration':'flag'},'http://127.0.0.1:11435')
                self.assertEqual(resolved.duration,'15s');self.assertEqual(resolved.voice,'klenov')
                self.assertEqual(resolve(root,b,{},'http://127.0.0.1:11435'),resolved)
                self.assertEqual(call.call_count,1)
            values=json.loads((root/'resolved_settings.json').read_text(encoding='utf-8'))
            self.assertEqual(values['fields']['duration']['source'],'flag')
            self.assertEqual(values['fields']['style']['source'],'qwen_auto')
    def test_all_auto_voice_is_validated(self):
        with tempfile.TemporaryDirectory() as d:
            response={k:{'value':v,'reason':'test'} for k,v in dict(duration='15s',style='test',voice='unavailable',audience='test',language='ru',aspect='16:9',purpose='test').items()}
            with patch('cli.qwen',return_value=response):
                with self.assertRaises(ValueError):resolve(Path(d),VideoBrief(idea='test'),{},'http://127.0.0.1:11435')
            self.assertFalse((Path(d)/'resolved_settings.json').exists())

class ImageGenBudget(unittest.TestCase):
    def test_budget_and_unavailable_never_fallback_or_repeat(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);journal=Journal(root/'journal.sqlite')
            with patch('imagegen_adapter.subprocess.run',side_effect=FileNotFoundError('unavailable')) as call:
                with self.assertRaises(StageBlocked):ImageGenAdapter(root,journal,0).request('r','test')
                call.assert_not_called()
                with self.assertRaises(StageBlocked):ImageGenAdapter(root,journal,1).request('r','test')
                self.assertEqual(call.call_count,1)
                with self.assertRaises(StageBlocked):ImageGenAdapter(root,journal,1).request('r','test')
                self.assertEqual(call.call_count,1)
                with self.assertRaises(StageBlocked):ImageGenAdapter(root,journal,1).request('other','test')
                self.assertEqual(call.call_count,1)
            journal.db.close()

class MagoReceipt(unittest.TestCase):
    def test_bound_project_cannot_be_reused_for_another_script(self):
        from state import digest
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);root=base/'run';root.mkdir();payload={'shots':['one']}
            receipt={'project_id':'pilot','live_database_modified_directly':False,'controller_script_hash':digest(payload)}
            (base/'mago_binding.json').write_text(json.dumps(receipt),encoding='utf-8')
            adapter=MagoAdapter(root)
            self.assertEqual(adapter.checkpoint('create_project','run',payload)['project_id'],'pilot')
            with self.assertRaises(StageBlocked):adapter.checkpoint('create_project','other',{'shots':['different']})

if __name__=='__main__': unittest.main(verbosity=2)
