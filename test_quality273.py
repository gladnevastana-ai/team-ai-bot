import asyncio, json, os, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from tbm_quality import static_issues, unique_sources, capacity_status, research_workbook
from tbm_retry import tool_completion
from tbm_agents import parse_object
from office_engine import build
from openpyxl import load_workbook

async def progress(*args):pass
class Quality273(unittest.IsolatedAsyncioTestCase):
    def test_capacity(self):
        self.assertEqual(capacity_status('грузоподъемность до 5 тонн',5),'Требует уточнения')
        self.assertEqual(capacity_status('грузоподъемность до 3 тонн',5),'Не соответствует')
        self.assertEqual(capacity_status('грузоподъемность 10 тонн',5),'По тоннажу и известным критериям совпадает')
        self.assertEqual(capacity_status('масса автомобиля 10 тонн',5),'Требует уточнения')
    def test_dedup(self):
        s=[{'url':'https://example.org/a?utm_source=x'},{'url':'https://example.org/a/#part'},{'url':'https://example.org/a?item=2'}]
        self.assertEqual(unique_sources(s),[s[0],s[2]])
    def test_static_math(self):
        plan={'files':[{'path':'cost.py','content':'def cost(km,rate,fixed=0):\n    subtotal=km*rate\n    return subtotal+fixed\n'},{'path':'test_cost.py','content':'def test():\n    assert cost(120,.45,5)==108\n'}]}
        self.assertIn('59.0',static_issues(plan)[0]);plan['files'][1]['content']='def test():\n    assert cost(120,.45,5)==59\n';self.assertFalse(static_issues(plan))
    def test_static_no_exec(self):
        plan={'files':[{'path':'main.py','content':'raise RuntimeError("never execute")\ndef f(x):\n    return x+1\n'},{'path':'test.py','content':'import pytest\nassert f(1)==2'}]}
        self.assertEqual(len(static_issues(plan)),1);self.assertIn('pytest',static_issues(plan)[0])
    async def test_research_direct(self):
        source=[{'title':'A','url':'https://example.org/a','content':'ООО А грузоподъемность 10 тонн тариф 1,5 BYN/км'},{'title':'B','url':'https://example.org/b','content':'ООО Б грузоподъемность до 5 тонн'},{'title':'C','url':'https://example.org/c','content':'ООО В грузоподъемность 2 тонны'}]
        async def research(*args):return source
        calls=[]
        async def ask(t,s,*args):
            calls.append(t)
            return json.dumps({'rows':[{'id':i+1,'name':n,'capacity':cap,'tariff':'1,5 BYN/км' if i==0 else '', 'phone':'fake','quote':x['content']} for i,(x,n,cap) in enumerate(zip(source,['ООО А','ООО Б','ООО В'],['грузоподъемность 10 тонн','грузоподъемность до 5 тонн','грузоподъемность 2 тонны']))]},ensure_ascii=False)
        plan,count,failures=await research_workbook('Найди перевозчиков от 5 тонн до 2 BYN/км',ask,progress,research)
        self.assertEqual((count,failures,len(calls)),(3,0,1)); self.assertEqual([len(s['rows']) for s in plan['sheets'][:3]],[2,2,2]);self.assertEqual(plan['sheets'][0]['rows'][1][3],'Не указано')
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'result.xlsx';build('.xlsx',plan,p);w=load_workbook(p);self.assertEqual(len(w.sheetnames),5);w.close()
    async def test_research_partial(self):
        async def research(*args):return [{'title':'A','url':'https://example.org','content':'source'}]
        async def ask(*args):raise TimeoutError()
        plan,count,failures=await research_workbook('task',ask,progress,research)
        self.assertEqual((count,failures),(0,1));self.assertEqual(len(plan['sheets'][3]['rows']),2)
    async def test_no_nested_fallback(self):
        calls=[]
        class Client:
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            @property
            def chat(self):return SimpleNamespace(completions=self)
            async def create(self,**kw):
                calls.append(kw)
                if len(calls)==1:raise TimeoutError()
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='ok'),finish_reason='stop')])
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'fake'}):self.assertEqual(await tool_completion(Client,'task','system',False,parse_object),'ok')
        self.assertEqual([x['model'] for x in calls],['tbm-tool-quality','openrouter-reserve']);self.assertTrue(all(x['extra_body']['disable_fallbacks'] for x in calls))

    def test_scope_and_strict_capacity(self):
        from tbm_quality import is_carrier_research
        self.assertTrue(is_carrier_research('/auto','Найди грузоперевозчиков Минска с транспортом от 5 тонн, сравни условия и создай Excel со ссылками на источники.'))
        self.assertTrue(is_carrier_research('/researchxlsx','Найди перевозчиков Минска'))
        self.assertFalse(is_carrier_research('/researchxlsx','Найди поставщиков гофрокартона'))
        self.assertFalse(is_carrier_research('/auto','Найди перевозчиков и создай Excel с формулами'))
        self.assertEqual(capacity_status('грузоподъёмность не менее 5 тонн',5),'По тоннажу и известным критериям совпадает')
        self.assertEqual(capacity_status('груз весом 10 тонн',5),'Требует уточнения')
    async def test_job_circuit_breaker(self):
        from tbm_retry import begin_job,end_job,PRIMARY,RESERVE
        calls=[]
        class Client:
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            @property
            def chat(self):return SimpleNamespace(completions=self)
            async def create(self,**kw):
                calls.append(kw['model'])
                if kw['model']==PRIMARY:raise TimeoutError()
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='ok'),finish_reason='stop')])
        token=begin_job()
        try:
            with patch.dict(os.environ,{'OPENROUTER_API_KEY':'fake'}):
                for _ in range(2):self.assertEqual(await tool_completion(Client,'task','system',False,parse_object),'ok')
        finally:end_job(token)
        self.assertEqual(calls,[PRIMARY,RESERVE,RESERVE])
    async def test_direct_search_one_failure(self):
        import httpx
        from tbm_tools import research_direct
        calls=[]
        async def handler(req):
            body=json.loads(await req.aread());calls.append(body)
            if len(calls)==1:return httpx.Response(429,json={'error':'limit'})
            return httpx.Response(200,json={'results':[{'url':'https://example.org/a','title':'Example','content':'Evidence'}]})
        real_client=httpx.AsyncClient
        with patch.dict(os.environ,{'TAVILY_API_KEY':'fake'}),patch('tbm_tools.httpx.AsyncClient',side_effect=lambda *a,**kw:real_client(transport=httpx.MockTransport(handler))):
            result=await research_direct('Найди перевозчиков Минска и создай Excel')
        self.assertEqual(len(result),1);self.assertEqual(len(calls),2);self.assertTrue(all(c['search_depth']=='basic' for c in calls))
    def test_actual_acceptance_project(self):
        import zipfile
        p=Path('/mnt/data/TBM_project (1).zip')
        if not p.exists():self.skipTest('Original acceptance fixture unavailable')
        with zipfile.ZipFile(p) as z:plan={'files':[{'path':n,'content':z.read(n).decode()} for n in z.namelist() if not n.endswith('/')]}
        issues=static_issues(plan,'Создай программу Python для расчёта транспортных расходов')
        self.assertTrue(any('86.0' in x and '108.0' in x for x in issues));self.assertTrue(any('pytest' in x for x in issues));self.assertEqual(sum('отрицательный тариф' in x for x in issues),3)
    async def test_static_repair_before_review(self):
        from tbm_agents import reviewed_project
        import zipfile
        bad={'files':[{'path':'cost.py','content':'def cost(x):\n    return x*2\n'},{'path':'test_cost.py','content':'def test():\n    assert cost(4)==9\n'}]}
        fixed={'files':[{'path':'test_cost.py','content':'def test():\n    assert cost(4)==8\n'}]}
        vals=[bad,fixed,{'ok':True,'issues':[]}];calls=[]
        async def ask(t,s,*a):calls.append((t,s));return json.dumps(vals.pop(0))
        b=await reviewed_project('test',ask,progress)
        with zipfile.ZipFile(b) as z:self.assertIn(b'==8',z.read('test_cost.py'))
        self.assertIn('статический расчёт',calls[1][0]);self.assertFalse(vals)
    def test_route_configuration(self):
        import yaml
        from tbm_retry import PRIMARY,RESERVE
        cfg=yaml.safe_load(Path('litellm_config.yaml').read_text());routes={x['model_name']:x['litellm_params'] for x in cfg['model_list']};fallbacks={k:v for m in cfg['router_settings']['fallbacks'] for k,v in m.items()}
        self.assertEqual(routes[PRIMARY]['model'],'groq/openai/gpt-oss-120b');self.assertEqual(routes[RESERVE]['model'],'openrouter/openrouter/free');self.assertNotIn(PRIMARY,fallbacks);self.assertNotIn(RESERVE,fallbacks);self.assertIn(RESERVE,fallbacks['tbm-quality'])
        self.assertIn('tbm_static.py',Path('Dockerfile').read_text());self.assertIn('tbm_quality.py',Path('Dockerfile').read_text())
