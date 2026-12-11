import asyncio,json,os,time,unittest,tempfile
from pathlib import Path
from unittest.mock import patch
from tbm_verify281 import screen,review_records,priority
from tbm_analytics import record,MATCH,REVIEW,REJECT,UNKNOWN,research_analytics_workbook,build_research_report
from tbm_router28 import Budget,routes,complete
from test_router28 import FakeClient,state
from tbm_agents import parse_object
from test_analytics276 import source,row,progress
class Verify281(unittest.IsolatedAsyncioTestCase):
    def make(self,name='Альфа',title='Минск',price='1 BYN/км',status=MATCH):
        s={'title':title,'content':name+' грузоподъёмность 10 тонн','url':'https://example.by'}
        return record(name,['10 тонн',price,'',''],status,1,s,'ИИ + проверка выдержки'),s
    def test_service_not_company(self):
        r,s=self.make('Мерседес Атего 918');screen('Минск',r,s,False);self.assertEqual(r[5],REJECT)
    def test_foreign(self):
        r,s=self.make(title='Кобрин');screen('Минск',r,s,False);self.assertEqual(r[5],REVIEW)
    def test_reject_stays_reject(self):
        r,s=self.make(title='Кобрин',status=REJECT);screen('Минск',r,s,False);self.assertEqual(r[5],REJECT)
    def test_unit(self):
        r,s=self.make(price='100 руб./шт.');screen('Минск',r,s,False);self.assertEqual((r[2],r[5]),(UNKNOWN,REVIEW))
    async def test_no_promotion(self):
        r,s=self.make(status=REVIEW)
        async def ask(*a):return '{"checks":[{"id":1,"verdict":"relevant","quote":""}]}'
        stats=await review_records('Минск',[r],ask,time.monotonic()+3);self.assertEqual(r[5],REVIEW);self.assertEqual(stats['checked'],1)
    async def test_model_downgrade(self):
        r,s=self.make()
        async def ask(*a):return '{"checks":[{"id":1,"verdict":"irrelevant","quote":"fake"},{"id":1,"verdict":"irrelevant","quote":"fake"}]}'
        stats=await review_records('Минск',[r],ask,time.monotonic()+3);self.assertEqual(r[5],REVIEW);self.assertEqual(stats['flagged'],1);self.assertNotIn('fake',r[10])
    async def test_failure_retains(self):
        r,s=self.make()
        async def ask(*a):raise TimeoutError()
        stats=await review_records('Минск',[r],ask,time.monotonic()+3);self.assertEqual(stats['errors'],1);self.assertEqual(r[5],MATCH);self.assertIn('Не проверено',r[10])
    async def test_daily_cap(self):
        b=Budget();r=routes()[0]
        with patch.dict(os.environ,{'TBM_DAILY_TBM_TOOL_QUALITY':'1'}):
            await b.acquire([r],100,time.monotonic()+1)
            with self.assertRaises(TimeoutError):await b.acquire([r],100,time.monotonic()+1)
    async def test_review_route(self):
        import tbm_router28 as router
        seen=[]
        with patch.object(router,'BUDGET',Budget()),patch.dict(os.environ,{'GROQ_KEY':'x','CLOUDFLARE_ACCOUNT_ID':'a'*32,'CLOUDFLARE_API_TOKEN':'x','TBM_CF_FREE_CONFIRMED':'true'},clear=True):
            await complete(lambda:FakeClient(['{"checks":[]}'],seen),'task','review',True,parse_object,'verify',state())
        self.assertEqual(seen[0]['model'],'tbm-tool-quality')
    async def test_workbook_end_to_end(self):
        ss=[source(i) for i in range(1,5)]
        async def search(*a):return ss
        async def extract(t,*a):return json.dumps({'rows':[row(x['id'],x) for x in json.loads(t)['sources']]},ensure_ascii=False)
        async def verify(t,*a):return json.dumps({'checks':[{'id':x['id'],'verdict':'uncertain','quote':''} for x in json.loads(t)['candidates']]})
        p=await research_analytics_workbook('перевозчики от 5 тонн',extract,progress,search,verify=verify)
        self.assertEqual(p['meta']['review'],4);self.assertEqual(p['meta']['matches'],0)
        with tempfile.TemporaryDirectory() as d:build_research_report(p,Path(d)/'test.xlsx')
