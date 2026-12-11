import asyncio, json, os, time, unittest, zipfile
from unittest.mock import patch
from tbm_core285 import build_project, manifest_paths, check_file
from tbm_agents import ProjectIncomplete, parse_object
import tbm_router28 as router
from test_router28 import FakeClient, HTTPError, state

async def progress(*args):pass

def manifest(*paths):return {'manifest':[{'path':p,'purpose':'function'} for p in paths]}
def file(path,content):return {'files':[{'path':path,'content':content}]}
class Core(unittest.IsolatedAsyncioTestCase):
    def test_bad_manifest(self):
        for p in ('../bad.py','LICENSE','CON.py','main.py'):
            with self.subTest(p=p),self.assertRaises(ValueError):manifest_paths(manifest('main.py','README.md',p),'Python тесты')
    def test_missing_tests(self):
        with self.assertRaises(ValueError):manifest_paths(manifest('main.py','README.md'),'Python тесты')
    def test_unexpected_path(self):
        with self.assertRaises(ValueError):check_file(file('other.py','pass'),'main.py')
    async def test_complete(self):
        calls=[]
        async def ask(t,s,structured,profile):
            calls.append(profile);obj=json.loads(t)
            if 'Спланируй' in s:return json.dumps(manifest('main.py','tests/test_main.py','README.md'))
            if profile=='code_review':return '{"ok":true,"issues":[]}'
            path=obj['file']['path'];return json.dumps(file(path,{'main.py':'def add(a,b):\n    return a+b','tests/test_main.py':'from main import add\ndef test_add():\n    assert add(1,2)==3','README.md':'Run tests with pytest.'}[path]))
        with zipfile.ZipFile(await build_project('Python тесты',ask,progress)) as z:self.assertEqual(set(z.namelist()),{'main.py','tests/test_main.py','README.md'})
        self.assertEqual(calls.count('code_review'),4)
    async def test_failure_retains_manifest(self):
        async def ask(t,s,structured,profile):
            if 'Спланируй' in s:return json.dumps(manifest('main.py','tests/test_main.py','README.md'))
            if json.loads(t)['file']['path']=='main.py':return json.dumps(file('main.py','pass'))
            raise TimeoutError()
        with self.assertRaises(ProjectIncomplete) as cm:await build_project('Python тесты',ask,progress)
        with zipfile.ZipFile(cm.exception.data) as z:
            self.assertIn('tests/test_main.py',z.read('TBM_DRAFT_WARNING.txt').decode());self.assertNotIn('README.md',z.namelist())
    async def test_repair_and_review(self):
        fixed=False
        async def ask(t,s,structured,profile):
            nonlocal fixed
            obj=json.loads(t)
            if 'Спланируй' in s:return json.dumps(manifest('main.py','README.md'))
            if profile=='code_repair':fixed=True;return json.dumps(file('main.py','print(2)'))
            if profile=='code_review':return json.dumps({'ok':False,'issues':['main.py: incorrect output']}) if not fixed and obj.get('file',{}).get('path')=='main.py' else '{"ok":true,"issues":[]}'
            return json.dumps(file(obj['file']['path'],'print(1)' if obj['file']['path']=='main.py' else 'Run main.py'))
        with zipfile.ZipFile(await build_project('Python',ask,progress)) as z:self.assertEqual(z.read('main.py'),b'print(2)')
    async def test_cancel(self):
        async def ask(*args,**kwargs):raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):await build_project('Python',ask,progress)
class Routing(unittest.IsolatedAsyncioTestCase):
    env={'GROQ_KEY':'fake','OPENROUTER_API_KEY':'fake','CLOUDFLARE_API_TOKEN':'fake','CLOUDFLARE_ACCOUNT_ID':'a'*32,'TBM_CF_FREE_CONFIRMED':'true','POLLINATIONS_API_KEY':'fake','TBM_POLLINATIONS_CREDITS_ONLY':'true'}
    async def test_both_used_still_review(self):
        st=state();st['extraction_routes']={'tbm-tool-quality','tbm-tool-fast'};seen=[]
        with patch.dict(os.environ,self.env,clear=True),patch.object(router,'BUDGET',router.Budget()),patch.object(router,'AsyncOpenAI',side_effect=AssertionError('external')):
            await router.complete(lambda:FakeClient(['{"checks":[]}'],seen),'task','review',True,parse_object,'verify',st)
        self.assertEqual(seen[0]['model'],'tbm-tool-quality')
    async def test_reserve_headroom(self):
        b=router.Budget();a,c=router.routes()[:2];now=time.monotonic();b.history[a.alias].append([now,5000,0]);selected,ticket=await b.acquire([a,c],2000,now+1,headroom={a.alias:1800});self.assertEqual(selected,c);self.assertEqual(ticket[1],2000)
    async def test_cloudflare_429_backoff(self):
        b=router.Budget();seen=[]
        with patch.dict(os.environ,self.env,clear=True),patch.object(router,'BUDGET',b),patch.object(router,'AsyncOpenAI',return_value=FakeClient([HTTPError(429)],seen)):
            await router.complete(lambda:FakeClient(['{"rows":[]}'],seen),'task','extract',True,parse_object,'analytics',state())
        self.assertGreater(b.cooldown['cloudflare-text']-time.monotonic(),295)
    async def test_review_wait_for_quota(self):
        b=router.Budget();seen=[];now=time.monotonic()
        for r in router.routes()[:2]:b.history[r.alias].append([now-59.9,7900,0])
        with patch.dict(os.environ,self.env,clear=True),patch.object(router,'BUDGET',b):
            await router.complete(lambda:FakeClient(['{"checks":[]}'],seen),'task','review',True,parse_object,'verify',state())
        self.assertEqual(seen[0]['model'],'tbm-tool-quality')

class Integration(unittest.IsolatedAsyncioTestCase):
    async def test_real_router_and_new_agent(self):
        replies=[json.dumps(manifest('main.py','test_main.py','README.md')),json.dumps(file('main.py','def add(a,b):\n    return a+b')),json.dumps(file('test_main.py','from main import add\ndef test_add():\n    assert add(1,2)==3')),json.dumps(file('README.md','Python 3.12. Run the tests after installation.')), *(['{"ok":true,"issues":[]}']*4)]
        seen=[];st=state()
        async def ask(t,s,structured,profile):return await router.complete(lambda:FakeClient(replies,seen),t,s,structured,parse_object,profile,st)
        with patch.dict(os.environ,Routing.env,clear=True),patch.object(router,'BUDGET',router.Budget()):
            data=await build_project('Python тесты',ask,progress)
        self.assertEqual(len(seen),8);self.assertEqual(len(replies),0)
        with zipfile.ZipFile(data) as z:self.assertEqual(set(z.namelist()),{'main.py','test_main.py','README.md'})
    async def test_no_second_model_exclusion_in_real_review(self):
        from tbm_verify281 import review_records
        from tbm_analytics import record,MATCH
        st=state();st['extraction_routes']={'tbm-tool-quality','tbm-tool-fast'};seen=[]
        source={'title':'Минск','url':'https://example.by','content':'Альфа, грузоподъёмность 10 тонн'}
        row=record('Альфа',['10 тонн','','',''],MATCH,1,source,'ИИ + проверка выдержки')
        async def ask(t,s,structured):return await router.complete(lambda:FakeClient(['{"checks":[{"id":1,"verdict":"relevant","quote":"Альфа"}]}'],seen),t,s,structured,parse_object,'verify',st)
        with patch.dict(os.environ,Routing.env,clear=True),patch.object(router,'BUDGET',router.Budget()):
            result=await review_records('Минск',[row],ask,time.monotonic()+3)
        self.assertEqual(result['checked'],1);self.assertEqual(result['anchored'],1);self.assertEqual(result['errors'],0)
    async def test_empty_test_file_cannot_pass(self):
        async def ask(t,s,structured,profile):
            obj=json.loads(t)
            if 'Спланируй' in s:return json.dumps(manifest('main.py','test_main.py','README.md'))
            if profile=='code_review':return '{"ok":true,"issues":[]}'
            p=obj['file']['path'];return json.dumps(file(p,'pass' if p.endswith('.py') else 'Run code.'))
        with self.assertRaises(ProjectIncomplete):await build_project('Python тесты',ask,progress)
    async def test_adaptive_extraction_keeps_sources(self):
        from tbm_analytics import research_analytics_workbook
        from test_analytics276 import source,row
        calls=[]
        async def search(*args):return [source(i) for i in range(1,9)]
        async def ask(t,*args):
            sources=json.loads(t)['sources'];calls.append(len(sources))
            if len(calls)==1:raise TimeoutError()
            return json.dumps({'rows':[row(x['id'],x) for x in sources]})
        with patch.dict(os.environ,{'TBM_ROUTER_V2':'true'}):
            result=await research_analytics_workbook('Перевозчики от 5 тонн',ask,progress,search)
        self.assertEqual(calls[:3],[3,2,3]);self.assertEqual(result['meta']['sources'],8);self.assertEqual(result['meta']['fallback_count'],0)
