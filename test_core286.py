"""Regression scenarios for 2.8.6. No live APIs and no generated-code execution."""
import asyncio, json, os, time, unittest, zipfile
from types import SimpleNamespace
from unittest.mock import patch
from tbm_core286 import build_project, raw_file
from tbm_agents import ProjectIncomplete, parse_object
from tbm_analytics import research_analytics_workbook, validate_research_plan
import tbm_router28 as router
from test_router28 import FakeClient, state
from test_analytics276 import source, row, TASK
from test_core285 import manifest, progress

FILES={'main.py':'def add(a,b):\n    return a+b\n',
       'tests/test_main.py':'from main import add\ndef test_add():\n    assert add(1,2)==3\n',
       'README.md':'Run main.py. Python 3.12. Run the tests after installation.\n'}

class RawFiles(unittest.TestCase):
    def test_quotes_backslashes_unicode_are_not_json_encoded(self):
        code='def f():\n    return "Привет \\\\ путь"\n'
        self.assertEqual(raw_file(code,'main.py')['content'],code)
    def test_one_outer_fence(self):
        self.assertEqual(raw_file('```python\nprint(1)\n```','main.py')['content'],'print(1)')
    def test_readme_fences_preserved(self):
        md='# Инструкция\n```sh\npython main.py\n```\n'
        self.assertEqual(raw_file(md,'README.md')['content'],md)
    def test_old_multiple_files_envelope_rejected(self):
        # Same wrong response shape as the production Groq json_validate_failed trace.
        text=json.dumps({'files':[{'path':'calculator.py','content':'pass'}, {'path':'main.py','content':'pass'}]})
        with self.assertRaises(ValueError):raw_file(text,'calculator.py')
    def test_invalid_fence_and_syntax(self):
        for raw in ('```python\npass','```python\npass\n```\n```python\npass\n```','def f(:\n    pass'):
            with self.subTest(raw=raw),self.assertRaises((ValueError,SyntaxError)):raw_file(raw,'main.py')
    def test_unsafe_path_and_nul(self):
        for raw,path in [('pass','../main.py'),('pass','CON.py'),('x\x00','main.py')]:
            with self.subTest(path=path),self.assertRaises(ValueError):raw_file(raw,path)
    def test_json_and_toml_contents(self):
        self.assertEqual(raw_file('{"key":"value"}','config.json')['content'],'{"key":"value"}')
        self.assertEqual(raw_file('[project]\nname="example"','pyproject.toml')['path'],'pyproject.toml')
        with self.assertRaises(ValueError):raw_file('[project','pyproject.toml')

class Generation(unittest.IsolatedAsyncioTestCase):
    async def test_real_router_raw_generation(self):
        replies=[json.dumps(manifest(*FILES)),*FILES.values(),*(['{"ok":true,"issues":[]}']*4)]
        seen=[];st=state()
        async def ask(t,s,structured,profile):
            return await router.complete(lambda:FakeClient(replies,seen),t,s,structured,parse_object,profile,st)
        with patch.dict(os.environ,{'GROQ_KEY':'fake'},clear=True),patch.object(router,'BUDGET',router.Budget()):
            data=await build_project('Python с тестами',ask,progress)
        self.assertEqual(len(replies),0)
        self.assertIn('response_format',seen[0]);self.assertTrue(all('response_format' not in x for x in seen[1:4]))
        self.assertTrue(all('response_format' in x for x in seen[4:]))
        with zipfile.ZipFile(data) as z:
            self.assertEqual(set(z.namelist()),set(FILES))
            for path,value in FILES.items():self.assertEqual(z.read(path).decode(),value)
    async def test_deferred_file_does_not_abort_others(self):
        order=[];fail=True
        async def ask(t,s,structured,profile):
            nonlocal fail
            payload=json.loads(t)
            if 'Спланируй' in s:return json.dumps(manifest(*FILES))
            if profile=='code_review':return '{"ok":true,"issues":[]}'
            self.assertFalse(structured);path=payload['target_path'];order.append(path)
            if path=='main.py' and fail:
                fail=False;return '{"files":[{"path":"main.py","content":"pass"}]}'
            if path=='main.py':self.assertEqual(payload['previous_failure'],'unexpected_project_envelope')
            return FILES[path]
        data=await build_project('Python с тестами',ask,progress)
        self.assertEqual(order,['main.py','tests/test_main.py','README.md','main.py'])
        with zipfile.ZipFile(data) as z:self.assertEqual(set(z.namelist()),set(FILES))
    async def test_permanent_failure_preserves_successes_and_draft(self):
        order=[]
        async def ask(t,s,structured,profile):
            if 'Спланируй' in s:return json.dumps(manifest(*FILES))
            if profile=='code_review':self.fail('incomplete project must not be approved')
            path=json.loads(t)['target_path'];order.append(path)
            if path=='tests/test_main.py':raise TimeoutError()
            return FILES[path]
        with self.assertRaises(ProjectIncomplete) as cm:await build_project('Python с тестами',ask,progress)
        self.assertIn('README.md',order)
        with zipfile.ZipFile(cm.exception.data) as z:
            self.assertEqual(set(z.namelist()),{'main.py','README.md','TBM_DRAFT_WARNING.txt'})
            self.assertIn('tests/test_main.py',z.read('TBM_DRAFT_WARNING.txt').decode())
    async def test_static_repair_before_model_review(self):
        phases=[]
        async def ask(t,s,structured,profile):
            obj=json.loads(t)
            if 'Спланируй' in s:return json.dumps(manifest(*FILES))
            phases.append(profile)
            if profile=='code_review':return '{"ok":true,"issues":[]}'
            p=obj['target_path']
            if profile=='code_repair':self.assertEqual(p,'tests/test_main.py');self.assertFalse(structured);return FILES[p]
            return 'pass' if p=='tests/test_main.py' else FILES[p]
        with zipfile.ZipFile(await build_project('Python с тестами',ask,progress)) as z:
            self.assertEqual(z.read('tests/test_main.py').decode(),FILES['tests/test_main.py'])
        self.assertLess(phases.index('code_repair'),phases.index('code_review'))
    async def test_model_repair_and_cached_unchanged_review(self):
        fixed=False;reviewed=[]
        async def ask(t,s,structured,profile):
            nonlocal fixed
            obj=json.loads(t)
            if 'Спланируй' in s:return json.dumps(manifest(*FILES))
            if profile=='code_review':
                p=obj.get('file',{}).get('path','all');reviewed.append(p)
                if p=='main.py' and not fixed:return '{"ok":false,"issues":["main.py: incorrect output"]}'
                return '{"ok":true,"issues":[]}'
            p=obj['target_path']
            if profile=='code_repair':fixed=True;self.assertFalse(structured);return FILES[p]
            return 'def add(a,b):\n    return a-b' if p=='main.py' else FILES[p]
        # Stub deterministic findings here to isolate the review cache behavior.
        with patch('tbm_core286.static_issues',return_value=[]):
            with zipfile.ZipFile(await build_project('Python с тестами',ask,progress)) as z:self.assertEqual(z.read('main.py').decode(),FILES['main.py'])
        self.assertEqual(reviewed.count('main.py'),2);self.assertEqual(reviewed.count('README.md'),1);self.assertEqual(reviewed.count('all'),1)
    async def test_cancellation_propagates(self):
        async def ask(t,s,structured,profile):
            if 'Спланируй' in s:return json.dumps(manifest(*FILES))
            raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):await build_project('Python с тестами',ask,progress)

class QuotaQueue(unittest.IsolatedAsyncioTestCase):
    async def test_wait_longer_than_old_29_seconds_without_real_sleep(self):
        b=router.Budget();now=[115.0];seen=[]
        for route in router.routes()[:2]:b.history[route.alias].append([100.0,7900,0])
        async def sleep(seconds):now[0]+=seconds
        clock=SimpleNamespace(monotonic=lambda:now[0])
        async_proxy=SimpleNamespace(sleep=sleep,wait_for=asyncio.wait_for)
        with patch.dict(os.environ,{'GROQ_KEY':'fake'},clear=True),patch.object(router,'BUDGET',b),patch.object(router,'time',clock),patch.object(router,'asyncio',async_proxy):
            result=await router.complete(lambda:FakeClient(['{"rows":[]}'],seen),'task','extract',True,parse_object,'analytics',state())
        self.assertEqual(json.loads(result),{'rows':[]});self.assertGreater(now[0]-115,44);self.assertEqual(len(seen),1)
    async def test_no_quota_does_not_send_request(self):
        b=router.Budget();st=state();seen=[]
        for route in router.routes()[:2]:b.cooldown[route.alias]=time.monotonic()+300
        with patch.dict(os.environ,{'GROQ_KEY':'fake'},clear=True),patch.object(router,'BUDGET',b):
            with self.assertRaises(router.QuotaUnavailable):await router.complete(lambda:FakeClient([],seen),'task','extract',True,parse_object,'analytics',st)
        self.assertEqual(st['attempts'],0);self.assertEqual(seen,[])
    async def test_hard_quota_denial_preserves_all_66_sources_without_storm(self):
        calls=[]
        async def search(*args):return [source(i) for i in range(1,67)]
        async def ask(t,*args):calls.append(json.loads(t)['sources']);raise router.QuotaUnavailable()
        with patch.dict(os.environ,{'TBM_ROUTER_V2':'true'},clear=True):
            plan=await research_analytics_workbook(TASK,ask,progress,search)
        self.assertEqual(plan['meta']['sources'],66);self.assertEqual(plan['meta']['failures'],0)
        self.assertEqual(len(calls),3);self.assertTrue(plan['meta']['quota_stop']);self.assertGreater(plan['meta']['unattempted_sources'],50)
        self.assertEqual(plan['meta']['completed_sources'],0);validate_research_plan(plan)
    async def test_temporary_quota_deferral_recovered(self):
        calls=[]
        async def search(*args):return [source(i) for i in range(1,9)]
        async def ask(t,*args):
            group=json.loads(t)['sources'];calls.append(group)
            if len(calls)==1:raise router.QuotaUnavailable()
            return json.dumps({'rows':[row(x['id'],x) for x in group]})
        with patch.dict(os.environ,{'TBM_ROUTER_V2':'true'},clear=True):
            plan=await research_analytics_workbook(TASK,ask,progress,search)
        self.assertEqual(plan['meta']['sources'],8);self.assertEqual(plan['meta']['completed_sources'],8);self.assertEqual(plan['meta']['quota_deferred'],0)
        self.assertEqual(plan['meta']['fallback_count'],0);validate_research_plan(plan)
    async def test_real_router_preserves_review_after_extraction(self):
        b=router.Budget();st=state();st['extraction_routes']={'tbm-tool-quality','tbm-tool-fast'};seen=[]
        with patch.dict(os.environ,{'GROQ_KEY':'fake'},clear=True),patch.object(router,'BUDGET',b):
            result=await router.complete(lambda:FakeClient(['{"checks":[]}'],seen),'task','review',True,parse_object,'verify',st)
        self.assertEqual(json.loads(result),{'checks':[]});self.assertEqual(seen[0]['model'],'tbm-tool-quality')
