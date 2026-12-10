"""Regression tests for the actual 2.7.6 analytical report path (no live API calls)."""
import asyncio, copy, json, os, tempfile, unittest, zipfile
from pathlib import Path
from unittest.mock import patch
from openpyxl import load_workbook
from tbm_analytics import (MATCH,REVIEW,REJECT,UNKNOWN,REQUIRED_SHEETS,anchored,cell,key_name,parse_price,safe_url,named_mentions,extract_row,recover_names,record,make_report,research_analytics_workbook,validate_research_plan,build_research_report,is_analytics_research)
from tbm_retry import tool_completion,begin_job,end_job,JOB_STATE,FAST,PRIMARY
from test_quota275 import FakeHTTP,client_for
from tbm_agents import parse_object

TASK='Найди перевозчиков Минска от 5 тонн до 2 BYN/км и создай Excel'

def source(i,name=None,cap='10 тонн',price='1,5 BYN/км',phone='+375 29 123-45-67'):
    name=name or f'ООО «Тест-{i}»'
    return {'title':name,'url':f'https://example{i}.org/offer','content':f'{name}. Грузоподъёмность {cap}. Тариф {price}. Телефон {phone}.'}

def row(i,s,**overrides):
    p={'id':i,'name':s['title'],'capacity':'Грузоподъёмность 10 тонн','tariff':'1,5 BYN/км','phone':'+375 29 123-45-67','conditions':'','quote':s['content']}
    p.update(overrides);return p

def sheet(plan,name):return next(x['rows'] for x in plan['sheets'] if x['name']==name)
async def progress(*args):pass

class Analytics276(unittest.IsolatedAsyncioTestCase):
    def test_literal_and_typography(self):
        self.assertEqual(anchored('ООО "Елка"','Компания ООО «Ёлка»'), 'ООО «Ёлка»')
        self.assertEqual(anchored('Альфа','Альфабанк'),'')
        self.assertEqual(anchored('не найдено','другой текст'),'')
    def test_prices_separate_units_and_currency(self):
        for p in ['от 1,5 BYN/км','1–2 BYN/км','2 руб./км','-1 BYN/км','1 BYN','0 BYN/км']:
            self.assertIsNone(parse_price(p),p)
        self.assertEqual(parse_price('1,5 BYN/км'),(1.5,'BYN/км'))
        self.assertEqual(parse_price('5 EUR/шт.'),(5.0,'EUR/шт'))
        self.assertEqual(parse_price('12 BYN/ч'),(12.0,'BYN/час'))
    def test_id_and_hallucination_rejected(self):
        s=source(1); data={1:s}
        self.assertIsNone(extract_row(row(2,s),data,5,2))
        self.assertIsNone(extract_row(row(True,s),data,5,2))
        self.assertIsNone(extract_row(row(1,s,name='Придуманная фирма'),data,5,2))
        r=extract_row(row(1,s,tariff='1 BYN/км',phone='+375 29 111-11-11'),data,5,2)
        self.assertEqual((r[2],r[3],r[5]),(UNKNOWN,UNKNOWN,REVIEW))
    def test_from_price_not_exact(self):
        s=source(1,price='от 1,5 BYN/км');r=extract_row(row(1,s),{1:s},5,2)
        self.assertEqual(r[5],REVIEW);self.assertIsNone(parse_price(r[2]))
    def test_catalogue_no_cross_attribution(self):
        s={'title':'Каталог перевозчиков','url':'https://example.org','content':'ООО «Альфа». Грузоподъёмность 3 тонны. ООО «Бета». Грузоподъёмность 10 тонн. Тариф 1,5 BYN/км.'}
        p=row(1,s,name='ООО «Альфа»',quote='ООО «Бета». Грузоподъёмность 10 тонн. Тариф 1,5 BYN/км.')
        r=extract_row(p,{1:s},5,2);self.assertEqual((r[1],r[2],r[5]),(UNKNOWN,UNKNOWN,REVIEW))
        self.assertEqual(len(recover_names([s],[],5,2)),2)
        self.assertTrue(all(x[1]==UNKNOWN and x[5]==REVIEW for x in recover_names([s],[],5,2)))
    def test_recover_named_not_page_titles(self):
        s={'title':'Каталог перевозчиков Минска','url':'https://example.org','content':'Поиск услуг. Телефон +375 29 123-45-67.'}
        self.assertEqual(named_mentions(s),[])
        self.assertEqual(recover_names([s],[],5,2),[])
    def test_source_links_and_excel_injection(self):
        for u in ['javascript:alert(1)','file:///tmp/x','https://user:pass@example.org','https://example.org/\nhi']:
            self.assertFalse(safe_url(u))
        self.assertEqual(cell('=HYPERLINK("a","b")'),"'=HYPERLINK(\"a\",\"b\")")
        self.assertEqual(cell('a\x01b'),'ab')
    def test_dedup_and_conflict(self):
        ss=[source(1,'ООО «Альфа»'),source(2,'Альфа ООО',cap='3 тонны')]
        rr=[extract_row(row(1,ss[0]),{1:ss[0]},5,2),extract_row(row(2,ss[1],capacity='Грузоподъёмность 3 тонны'),{2:ss[1]},5,2)]
        p=make_report(TASK,ss,rr,0,0,{1,2},0,False,False);validate_research_plan(p)
        self.assertEqual((p['meta']['offers'],p['meta']['matches'],p['meta']['review']),(1,0,1));self.assertIn('Противоречивые',sheet(p,'Сравнительная таблица')[1][10])
    def test_statistics_not_mixed(self):
        ss=[source(1,price='1 BYN/км'),source(2,price='2 BYN/км'),source(3,price='10 EUR/час')]
        rr=[extract_row(row(i,s,tariff=price),{i:s},5,None) for i,s,price in zip(range(1,4),ss,['1 BYN/км','2 BYN/км','10 EUR/час'])]
        p=make_report('перевозчики от 5 тонн',ss,rr,0,0,{1,2,3},0,False,False)
        rows=sheet(p,'Сводный анализ'); group=[r for r in rows if len(r)==7 and r[1]=='BYN/км'];self.assertEqual(group[0][2:],[2,1.0,2.0,1.5,1.5])
        self.assertEqual(len([r for r in rows if len(r)==7 and r[1]=='EUR/час']),1)
    async def test_real_workbook_24_offers(self):
        ss=[source(i) for i in range(1,25)]
        async def search(*args):return ss
        async def ask(t,*args):return json.dumps({'rows':[row(x['id'],x) for x in json.loads(t)['sources']]},ensure_ascii=False)
        p=await research_analytics_workbook(TASK,ask,progress,search)
        self.assertEqual(p['meta']['offers'],24);self.assertEqual(p['meta']['matches'],24)
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/'research.xlsx';build_research_report(p,f);w=load_workbook(f)
            try:
                self.assertEqual(w.sheetnames[:2],['Сводный анализ','Рекомендации']);self.assertEqual(w['Сравнительная таблица'].max_row,25)
                self.assertEqual(w['Сводный анализ']['B2'].value,24);self.assertTrue(w['Сводный анализ']._charts)
                self.assertTrue(w['Источники']['C2'].hyperlink.target.startswith('https://'))
            finally:w.close()
    async def test_retry_missing_sources(self):
        ss=[source(i) for i in range(1,5)]; calls=[]
        async def search(*args):return ss
        async def ask(t,*args):
            b=json.loads(t)['sources'];calls.append(b)
            if len(calls)==1:raise TimeoutError()
            return json.dumps({'rows':[row(x['id'],x) for x in b]},ensure_ascii=False)
        p=await research_analytics_workbook(TASK,ask,progress,search)
        self.assertEqual((p['meta']['offers'],p['meta']['matches'],p['meta']['fallback_count'],p['meta']['failures']),(4,4,0,1));self.assertEqual([len(x) for x in calls],[4,2,2])
    async def test_malformed_and_total_provider_failure(self):
        ss=[source(i) for i in range(1,61)]
        async def search(*args):return ss
        async def ask(*args):return 'not JSON'
        p=await research_analytics_workbook(TASK,ask,progress,search)
        self.assertEqual((p['meta']['offers'],p['meta']['matches'],p['meta']['fallback_count']),(60,0,60))
        with tempfile.TemporaryDirectory() as d:build_research_report(p,Path(d)/'fallback.xlsx')
    async def test_empty_named_candidates_report(self):
        async def search(*args):return [{'title':'Каталог','content':'Нет конкретных названий.','url':'https://example.org'}]
        async def ask(*args):return '{"rows":[]}'
        p=await research_analytics_workbook(TASK,ask,progress,search)
        self.assertEqual(p['meta']['offers'],0);self.assertEqual(p['meta']['sources'],1)
        with tempfile.TemporaryDirectory() as d:build_research_report(p,Path(d)/'empty.xlsx')
    async def test_no_new_model_calls_on_partial(self):
        async def search(*args):return [source(1)]
        async def ask(*args):self.fail('Model called in fallback-only mode')
        p=await research_analytics_workbook(TASK,ask,progress,search,ai_enabled=False)
        self.assertEqual(p['meta']['review'],1);self.assertEqual(p['meta']['matches'],0)
    def test_validator_detects_inconsistent_summary(self):
        p=make_report(TASK,[source(1)],[],0,0,set(),0,False,False)
        q=copy.deepcopy(p);sheet(q,'Сводный анализ')[1][1]=99
        with self.assertRaises(ValueError):validate_research_plan(q)
        q=copy.deepcopy(p);sheet(q,'Сравнительная таблица')[1][7]='https://different.example'
        with self.assertRaises(ValueError):validate_research_plan(q)
    def test_route(self):
        self.assertTrue(is_analytics_research('/auto',TASK+' с диаграммой'))
        self.assertTrue(is_analytics_research('/researchxlsx','Поставщики картона'))
        self.assertFalse(is_analytics_research('/auto','Напиши программу Excel'))
    async def test_quota_cooldown_reopens(self):
        calls=[];token=begin_job()
        try:
            with patch.dict(os.environ,{'OPENROUTER_API_KEY':'fake'}):
                client=client_for(iter([FakeHTTP(429,'Please try again in 60s.'),'{"rows":[]}','{"rows":[]}']),calls)
                await tool_completion(client,'task','extract',True,parse_object,profile='analytics')
                state=JOB_STATE.get();self.assertIn(FAST,state['blocked']);state['analytics_retry_at'][FAST]=0
                await tool_completion(client,'task','extract',True,parse_object,profile='analytics')
            self.assertEqual([c['model'] for c in calls],[FAST,PRIMARY,FAST])
        finally:end_job(token)
    async def test_replay_user_actual_sources_if_available(self):
        # Do not distribute user's source workbooks; test replay when available locally.
        for n in (2,3):
            pth=Path(f'/mnt/data/TBM_research ({n}).xlsx')
            if not pth.exists():self.skipTest('Original workbook not present')
            w=load_workbook(pth,read_only=True)
            try: ss=[dict(title=r[1],url=r[2],content=r[3]) for r in list(w['Источники'].values)[1:]]
            finally:w.close()
            async def search(*args):return ss
            async def ask(*args):raise TimeoutError()
            p=await research_analytics_workbook(TASK if n==2 else 'Поставщики гофрокартона',ask,progress,search,generic=n==3)
            self.assertEqual(p['meta']['sources'],60);self.assertEqual(p['meta']['matches'],0);self.assertGreaterEqual(p['meta']['unique_candidates'],20)
            with tempfile.TemporaryDirectory() as d:build_research_report(p,Path(d)/'replay.xlsx')

if __name__=='__main__':unittest.main()
