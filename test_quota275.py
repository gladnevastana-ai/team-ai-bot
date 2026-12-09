"""Regression tests with provider responses simulated; no real API calls."""
import json, os, unittest, zipfile, tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from tbm_retry import tool_completion, PRIMARY, FAST, RESERVE, retry_delay, begin_job, end_job
from tbm_agents import parse_object, reviewed_project
from tbm_quality import research_workbook
from tbm_tools import research_wide

async def progress(*args): pass
class FakeHTTP(Exception):
    def __init__(self,status,message,headers=None):
        super().__init__(message);self.status_code=status;self.response=SimpleNamespace(headers=headers or {})

def client_for(outcomes,calls):
    class Client:
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
        @property
        def chat(self):return SimpleNamespace(completions=self)
        async def create(self,**params):
            calls.append(params)
            item=next(outcomes)
            if isinstance(item,Exception):raise item
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=item),finish_reason='stop')])
    return Client

class Quota275(unittest.IsolatedAsyncioTestCase):
    async def test_real_short_wait_same_route(self):
        err=FakeHTTP(429,'Rate limit reached: Limit 8000, Used 6548, Requested 2023. Please try again in 4.282499999s.')
        self.assertAlmostEqual(retry_delay(err),4.282499999)
        calls=[];sleeps=[]
        async def sleep(t):sleeps.append(t)
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'fake'}),patch('tbm_retry.asyncio.sleep',sleep):
            result=await tool_completion(client_for(iter([err,'ok']),calls),'task','system',False,parse_object)
        self.assertEqual(result,'ok');self.assertEqual([x['model'] for x in calls],[PRIMARY,PRIMARY]);self.assertAlmostEqual(sleeps[0],4.882499999)
    async def test_long_quota_alternate_model_and_following_call(self):
        calls=[];err=FakeHTTP(429,'Please try again in 60s.')
        token=begin_job()
        try:
            client=client_for(iter([err,'ok','next']),calls)
            with patch.dict(os.environ,{'OPENROUTER_API_KEY':'fake'}):
                self.assertEqual(await tool_completion(client,'task','system',False,parse_object),'ok')
                self.assertEqual(await tool_completion(client,'task','system',False,parse_object),'next')
        finally:end_job(token)
        self.assertEqual([x['model'] for x in calls],[PRIMARY,FAST,FAST])
    async def test_json_schema_rejection_retry_local_validation(self):
        calls=[];err=FakeHTTP(400,'json_validate_failed')
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'fake'}):
            result=await tool_completion(client_for(iter([err,'{"rows":[]}']),calls),'task','extract',True,parse_object,profile='extract')
        self.assertEqual(json.loads(result),{'rows':[]});self.assertEqual([x['model'] for x in calls],[FAST,FAST]);self.assertTrue(calls[0]['response_format']['json_schema']['strict']);self.assertNotIn('response_format',calls[1])
    async def test_invalid_plain_json_not_accepted(self):
        calls=[];err=FakeHTTP(400,'json_validate_failed')
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':''}):
            with self.assertRaises(ValueError):
                await tool_completion(client_for(iter([err,'not json']),calls),'task','extract',True,parse_object,profile='extract')
        self.assertEqual(len(calls),2)
    async def test_project_survives_short_quota_during_repair(self):
        calls=[];sleeps=[]
        async def sleep(t):sleeps.append(t)
        def j(x):return json.dumps(x)
        bad={'files':[{'path':'main.py','content':'print(290)'},{'path':'README.md','content':'readme'}]}
        fixed={'files':[{'path':'main.py','content':'print(74)'}]}
        seq=iter([j(bad),j({'ok':False,'issues':['wrong number']}),FakeHTTP(429,'Please try again in 4.282499999s.'),j(fixed),j({'ok':True,'issues':[]})])
        client=client_for(seq,calls)
        async def ask(t,s,structured=False):return await tool_completion(client,t,s,structured,parse_object)
        token=begin_job()
        try:
            with patch.dict(os.environ,{'OPENROUTER_API_KEY':'fake'}),patch('tbm_retry.asyncio.sleep',sleep):
                with zipfile.ZipFile(await reviewed_project('task',ask,progress)) as z:
                    self.assertEqual(z.read('main.py'),b'print(74)');self.assertEqual(z.read('README.md'),b'readme')
        finally:end_job(token)
        self.assertEqual([x['model'] for x in calls],[PRIMARY]*5);self.assertEqual(calls[1]['max_tokens'],900);self.assertTrue(calls[0]['response_format']['json_schema']['strict'])
    async def test_search_expansion(self):
        import httpx
        calls=[]
        async def handler(req):
            payload=json.loads(await req.aread());calls.append(payload);i=len(calls)
            return httpx.Response(200,json={'results':[{'url':f'https://site{i}-{j}.example/a','title':f'Test {i}-{j}','content':'грузоподъёмность 10 тонн'} for j in range(10)]})
        real=httpx.AsyncClient
        with patch.dict(os.environ,{'TAVILY_API_KEY':'fake'}),patch('tbm_tools.httpx.AsyncClient',side_effect=lambda *a,**kw:real(transport=httpx.MockTransport(handler))):
            results=await research_wide('Найди перевозчиков Минска от 5 тонн и создай Excel')
        self.assertEqual(len(results),80);self.assertEqual(len(calls),8);self.assertTrue(all(c['search_depth']=='basic' and c['max_results']==10 and not c['auto_parameters'] for c in calls));self.assertTrue(all(c.get('exclude_domains') for c in calls[4:]));self.assertFalse(any(c.get('exclude_domains') for c in calls[:4]))
    async def test_twenty_four_candidates_in_workbook(self):
        from office_engine import build
        from openpyxl import load_workbook
        source=[{'title':f'Test Company {i}','url':f'https://test{i}.example/a','content':f'Test Company {i}; грузоподъёмность 10 тонн; тариф 1,5 BYN/км.'} for i in range(24)]
        async def research(*a):return source
        async def ask(t,*a):
            batch=json.loads(t)['sources'];return json.dumps({'rows':[{'id':x['id'],'name':x['title'],'capacity':'грузоподъёмность 10 тонн','tariff':'1,5 BYN/км','phone':'','conditions':'','quote':x['content']} for x in batch]},ensure_ascii=False)
        plan,n,fail=await research_workbook('Найди перевозчиков от 5 тонн до 2 BYN/км',ask,progress,research,wide=True)
        self.assertEqual((n,fail,plan['meta']['matches']),(24,0,24));self.assertEqual(plan['meta']['sources'],24)
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'result.xlsx';build('.xlsx',plan,path)
            w=load_workbook(path,read_only=True);self.assertEqual(w['Совпадение по выдержке'].max_row,25);self.assertEqual(w['Источники'].max_row,25);w.close()
    async def test_no_fake_companies_when_extraction_fails(self):
        sources=[{'title':f'Page {i}','url':f'https://site{i}.example/a','content':'контакты +375 33 300-90-44, грузоподъёмность до 5 тонн, от 45 р/час'} for i in range(80)]
        async def research(*a):return sources
        async def ask(*a):raise TimeoutError()
        plan,n,fail=await research_workbook('Найди перевозчиков от 5 тонн',ask,progress,research,wide=True)
        self.assertEqual((n,plan['meta']['matches'],plan['meta']['fallback_count']),(0,0,60));self.assertEqual(len(plan['sheets'][1]['rows']),61);self.assertEqual(len(plan['sheets'][3]['rows']),61);self.assertEqual(fail,20)
    async def test_replay_actual_sources_no_loss(self):
        import xml.etree.ElementTree as ET
        path=Path('/mnt/data/TBM_research (1).xlsx')
        if not path.exists():self.skipTest('Original workbook unavailable')
        ns={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        with zipfile.ZipFile(path) as z:root=ET.fromstring(z.read('xl/worksheets/sheet4.xml'))
        data=[[''.join(c.itertext()) for c in r] for r in root.findall('.//m:row',ns)][1:]
        sources=[dict(title=r[1],url=r[2],content=r[3]) for r in data]
        async def research(*a):return sources
        async def ask(*a):raise TimeoutError()
        plan,n,fail=await research_workbook('Найди перевозчиков от 5 тонн',ask,progress,research,wide=True)
        self.assertEqual(len(sources),11);self.assertEqual(plan['meta']['sources'],11);self.assertEqual(plan['meta']['fallback_count'],11);self.assertEqual(n,0);self.assertEqual(plan['meta']['matches'],0)
        self.assertTrue(any('375' in row[3] for row in plan['sheets'][1]['rows'][1:]))
    def test_isolated_fast_route(self):
        import yaml
        cfg=yaml.safe_load(Path('litellm_config.yaml').read_text());routes={x['model_name']:x for x in cfg['model_list']}
        self.assertEqual(routes[FAST]['litellm_params']['model'],'groq/openai/gpt-oss-20b');self.assertEqual(routes[PRIMARY]['model_info']['cooldown_time'],0);self.assertEqual(routes[FAST]['model_info']['cooldown_time'],0)
        self.assertNotIn(FAST,{k for f in cfg['router_settings']['fallbacks'] for k in f})
