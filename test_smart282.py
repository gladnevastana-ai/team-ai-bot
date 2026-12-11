"""2.8.2 regression tests: no network or generated-code execution."""
import asyncio, json, os, sqlite3, tempfile, time, unittest, zipfile
from pathlib import Path
from contextlib import closing
from unittest.mock import patch, AsyncMock
import httpx
from tbm_agents import parse_object
from tbm_provider282 import object_reply, envelope, pollinations, gemini_models, choose_gemini, ProviderReplyError, failed_generation
from tbm_quota282 import DailyStore
import tbm_router28 as router
from tbm_router28 import Budget, Route, cf_units
from tbm_analytics import (MATCH,REVIEW,REJECT,UNKNOWN,record,key_name,recover_names,make_report,
                           research_analytics_workbook,build_research_report,validate_research_plan)
from tbm_verify281 import screen,review_records,compact_review,identity_key,needs_manual_priority
from tbm_static import static_issues
from test_router28 import FakeClient,HTTPError,state
from test_analytics276 import source,row,progress,sheet

class Provider282(unittest.IsolatedAsyncioTestCase):
    def test_nested_encoded_json(self):
        raw=json.dumps({'checks':[{'id':1,'verdict':'relevant','quote':'x'},json.dumps({'id':2,'verdict':'uncertain','quote':'y'})]})
        obj=object_reply('```json\n'+raw+'\n```',parse_object,'review','verify')
        self.assertEqual(obj['checks'][1]['id'],2)
        self.assertEqual(object_reply(json.dumps(raw),parse_object,'review','verify'),obj)
    def test_bad_rows_not_fabricated(self):
        with self.assertRaises(ValueError):object_reply('{"rows":[{"id":true,"name":"x"}]}',parse_object,'extract','analytics')
        obj=object_reply('{"rows":[{"id":1,"name":"x"},42]}',parse_object,'extract','analytics')
        self.assertEqual(obj['rows'][1],42) # downstream rejects/counts the malformed item
        with self.assertRaises(ValueError):object_reply('Here is JSON {"rows":[]}',parse_object,'extract','analytics')
    def test_http_different_from_model_content(self):
        with self.assertRaises(ProviderReplyError) as cm:envelope(b'<html>error</html>',200,'text/html')
        self.assertEqual((cm.exception.status_code,cm.exception.phase),(200,'http_body_not_json'))
        with self.assertRaises(ProviderReplyError) as cm:envelope(b'{}',429,'application/json',{'retry-after':'3'})
        self.assertEqual(cm.exception.response.headers['retry-after'],'3')
        with self.assertRaises(ProviderReplyError):envelope(b'{"error":"quota"}',200,'application/json')
    async def test_pollinations_http_api(self):
        seen=[]
        async def handler(req):
            seen.append(req);self.assertEqual(req.url.path,'/v1/chat/completions');self.assertEqual(req.headers['authorization'],'Bearer fake')
            self.assertFalse(json.loads(await req.aread())['stream'])
            return httpx.Response(200,json={'choices':[{'message':{'content':'{"ok":true}'},'finish_reason':'stop'}],'usage':{'total_tokens':24}})
        response=await pollinations({'model':'openai/gpt-oss-20b','messages':[]},'fake',3,transport=httpx.MockTransport(handler))
        self.assertEqual(response.choices[0].message.content,'{"ok":true}');self.assertEqual(response.usage.total_tokens,24);self.assertEqual(len(seen),1)
    async def test_pollinations_non_json_and_no_redirect(self):
        async def handler(req):return httpx.Response(302,headers={'Location':'https://example.net/'})
        with self.assertRaises(ProviderReplyError) as cm:await pollinations({},'fake',3,transport=httpx.MockTransport(handler))
        self.assertEqual(cm.exception.status_code,302)
    async def test_schema_error_recovery(self):
        err=HTTPError(400)
        generation=json.dumps({'checks':[json.dumps({'id':1,'verdict':'relevant','quote':'x'})]})
        err.body={'error':{'message':'GroqException - '+json.dumps({'error':{'code':'json_validate_failed','failed_generation':generation}})}}
        self.assertEqual(failed_generation(err),generation)
        seen=[];st=state();b=Budget()
        with patch.object(router,'BUDGET',b),patch.dict(os.environ,{'GROQ_KEY':'fake'},clear=True):
            out=await router.complete(lambda:FakeClient([err],seen),'task','Верни {"checks":[]}',True,parse_object,'verify',st)
        self.assertEqual(json.loads(out)['checks'][0]['id'],1);self.assertEqual(len(seen),1);self.assertEqual(b.stats['tbm-tool-quality']['fail'],1)
    async def test_pollinations_model_json_cooldown(self):
        poll=Route('pollinations-text','openai/gpt-oss-20b','POLLINATIONS_API_KEY','https://gen.pollinations.ai/v1')
        other=Route('openrouter-reserve','openrouter/free','OPENROUTER_API_KEY');b=Budget();seen=[]
        mock_response=envelope(b'{"choices":[{"message":{"content":"not JSON"},"finish_reason":"stop"}]}',200,'application/json')
        with patch.object(router,'BUDGET',b),patch.object(router,'routes',return_value=[poll,other]),patch.object(router,'pollinations',AsyncMock(return_value=mock_response)) as mocked,patch.dict(os.environ,{'POLLINATIONS_API_KEY':'fake'},clear=True):
            for _ in range(2):self.assertEqual(await router.complete(lambda:FakeClient(['{"rows":[]}'],seen),'task','extract',True,parse_object,'analytics',state()),'{"rows": []}')
            self.assertEqual(mocked.await_count,1)
        self.assertGreater(b.cooldown[poll.alias],time.monotonic());self.assertIn('model_json',b.last_error[poll.alias]);self.assertEqual(len(seen),2)
    async def test_probe_rejects_non_json(self):
        b=Budget();r=router.routes()[0]
        with patch.object(router,'BUDGET',b),patch.object(router,'routes',return_value=[r]):
            out=await router.probe(lambda:FakeClient(['OK'],[]))
        self.assertNotIn('JSON OK',out);self.assertEqual(b.stats[r.alias]['fail'],1)
    async def test_gemini_discovery_paginated(self):
        seen=[]
        async def handler(req):
            seen.append(req);self.assertEqual(req.headers['x-goog-api-key'],'secret');self.assertNotIn('secret',str(req.url))
            if req.url.params.get('pageToken'):return httpx.Response(200,json={'models':[{'name':'models/gemini-b','supportedGenerationMethods':['generateContent']}]})
            return httpx.Response(200,json={'models':[{'name':'models/gemini-a','supportedGenerationMethods':['generateContent']},{'name':'models/gemini-image','supportedGenerationMethods':['embedContent']}],'nextPageToken':'next'})
        self.assertEqual(await gemini_models('secret',transport=httpx.MockTransport(handler)),['gemini-a','gemini-b']);self.assertEqual(len(seen),2)
    async def test_gemini_allowlist_only(self):
        with patch('tbm_provider282._GEMINI_CACHE',{}),patch('tbm_provider282.gemini_models',AsyncMock(return_value=['gemini-a','gemini-b'])):
            self.assertEqual(await choose_gemini('x','old',['gemini-c','gemini-b']),'gemini-b')
            self.assertIsNone(await choose_gemini('x','old',['gemini-c']))

class Quota282(unittest.IsolatedAsyncioTestCase):
    def db(self,d):
        p=Path(d)/'app.db'
        with closing(sqlite3.connect(p)) as c,c:c.execute('CREATE TABLE users(id INTEGER)')
        return p
    async def test_persistent_daily_cap(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'TBM_DAILY_TBM_TOOL_QUALITY':'1'}):
            path=self.db(d);r=router.routes()[0];b=Budget(DailyStore(path))
            _,ticket=await b.acquire([r],100,time.monotonic()+1);await b.outcome(r,True,reservation=ticket,actual=45)
            b2=Budget(DailyStore(path));b2.rollover()
            self.assertEqual(b2.daily[r.alias],1);self.assertEqual(b2.today_stats[r.alias]['tokens'],45)
            with self.assertRaises(TimeoutError):await b2.acquire([r],100,time.monotonic()+1)
    async def test_cloudflare_neurons_reserve_reconcile(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'TBM_CF_DAILY_NEURONS':'100','TBM_DAILY_CLOUDFLARE_TEXT':'0'}):
            r=Route('cloudflare-text','model','KEY');store=DailyStore(self.db(d));b=Budget(store)
            _,ticket=await b.acquire([r],1000,time.monotonic()+1)
            self.assertEqual(b.units[r.alias],51)
            with self.assertRaises(TimeoutError):await b.acquire([r],1000,time.monotonic()+1)
            await b.outcome(r,True,reservation=ticket,actual=100)
            b2=Budget(store);b2.rollover();self.assertEqual(b2.units[r.alias],6)
            await b2.acquire([r],1000,time.monotonic()+1);self.assertEqual(b2.units[r.alias],57)
    async def test_failed_or_cancelled_reservation_retained(self):
        with tempfile.TemporaryDirectory() as d:
            r=Route('cloudflare-text','model','KEY');store=DailyStore(self.db(d));b=Budget(store)
            _,ticket=await b.acquire([r],1000,time.monotonic()+1)
            await b.outcome(r,False,reservation=ticket)
            b2=Budget(store);b2.rollover();self.assertEqual(b2.units[r.alias],51)
            _,ticket2=await b2.acquire([r],1000,time.monotonic()+1)
            await b2.outcome(r,False,reservation=ticket2,rejected=True);self.assertEqual(b2.units[r.alias],51)
    async def test_missing_database_no_creation(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'missing.db';b=Budget(DailyStore(p))
            with self.assertRaises(RuntimeError):await b.acquire([router.routes()[0]],100,time.monotonic()+1)
            self.assertFalse(p.exists())
    def test_daily_storage_utc_separation(self):
        with tempfile.TemporaryDirectory() as d:
            store=DailyStore(self.db(d));self.assertEqual(store.reserve('2026-12-10','x',1),(1,0));self.assertIsNone(store.reserve('2026-12-10','x',1));self.assertEqual(store.reserve('2026-12-11','x',1),(1,0))
    def test_units_formula(self):self.assertEqual(cf_units(1_000_000),50488)

class Research282(unittest.IsolatedAsyncioTestCase):
    def mk(self,name,content=None,title=None,status=REVIEW):
        s={'title':title or name,'content':content or name+'. Минск. Грузоподъёмность 10 тонн.','url':'https://example.by'}
        return record(name,['Грузоподъёмность 10 тонн','','',''],status,1,s,'ИИ + проверка выдержки'),s
    def test_headings_and_roles(self):
        for name in ('Санкт-Петербург','Ганцевичи','Купить гофрокартон','Поставщики','Автомобильные перевозки'):
            r,s=self.mk(name);screen('Найди перевозчиков Минска',r,s,False);self.assertEqual(r[5],REJECT,name)
        r,s=self.mk('ООО «Платформа»','ООО «Платформа». Транспортная биржа. Минск.',status=MATCH);screen('Перевозчики Минска',r,s,False);self.assertEqual(r[5],REVIEW);self.assertTrue(needs_manual_priority(r))
        r,s=self.mk('Дзержинский мясокомбинат','Дзержинский мясокомбинат, покупатель гофрокартона, Минская область.');screen('Поставщики гофрокартона Минской области',r,s,True);self.assertTrue(needs_manual_priority(r))
    def test_alias_and_unp(self):
        self.assertEqual(key_name('Картонажная фабрика «Кариз»'),key_name('Кариз'))
        self.assertEqual(key_name('Грузовое такси 7780.by'),key_name('7780.by'))
        self.assertEqual(key_name('ВЕЛПАК-Кобрин ИООО'),key_name('ВЕЛПАК-Кобрин'))
        r,s=self.mk('ООО «Альфа»','ООО «Альфа». Минск. УНП 123456789. Грузоподъёмность 10 тонн.')
        self.assertEqual(identity_key(r,s),('unp','123456789'))
        r,s=self.mk('ООО «Альфа»','ООО «Альфа». УНП 123456789. ООО «Бета». УНП 987654321.')
        self.assertEqual(identity_key(r,s)[0],'name')
    def test_multiple_pairs_literal(self):
        s={'title':'ООО «Альфа»','url':'https://example.by','content':'ООО «Альфа», Минск\nГрузоподъёмность 5 тонн, тариф 1,4 BYN/км\nГрузоподъёмность 10 тонн, тариф 2,1 BYN/км'}
        records=recover_names([s],[],5,None)
        vals={(r[1],r[2]) for r in records if r[1]!=UNKNOWN and r[2]!=UNKNOWN}
        self.assertTrue(any('5 тонн' in a and '1,4' in b for a,b in vals));self.assertTrue(any('10 тонн' in a and '2,1' in b for a,b in vals));self.assertTrue(all(r[5]==REVIEW for r in records))
    async def test_all_candidates_reviewed_no_24_cap(self):
        rows=[self.mk('ООО «Тест-'+str(i)+'»')[0] for i in range(37)];calls=[]
        async def ask(t,*args):
            group=json.loads(t)['candidates'];calls.append(group)
            return json.dumps({'checks':[{'id':x['id'],'verdict':'relevant','quote':x['name']} for x in group]})
        stats=await review_records('Минск',rows,ask,time.monotonic()+5)
        self.assertEqual((stats['checked'],stats['unreviewed'],stats['anchored']),(37,0,37));self.assertEqual(len(calls),7)
    async def test_unsupported_quote_no_priority(self):
        r,s=self.mk('ООО «Альфа»',status=MATCH)
        async def ask(*a):return '{"checks":[{"id":1,"verdict":"relevant","quote":"выдумано"}]}'
        stats=await review_records('Минск',[r],ask,time.monotonic()+3)
        self.assertEqual(r[5],REVIEW);self.assertTrue(needs_manual_priority(r));self.assertEqual(stats['anchored'],0)
        plan=make_report('Минск',[s],[],0,0,set(),0,False,False,([r],[]),stats);validate_research_plan(plan)
        self.assertEqual(plan['meta']['priority_count'],0)
    async def test_deadline_unreviewed_not_recommended(self):
        r,s=self.mk('ООО «Альфа»',status=MATCH)
        async def ask(*a):self.fail('No call after deadline')
        stats=await review_records('Минск',[r],ask,time.monotonic()-1)
        self.assertEqual(stats['unreviewed'],1);self.assertTrue(needs_manual_priority(r))
        plan=make_report('Минск',[s],[],0,0,set(),0,False,False,([r],[]),stats);validate_research_plan(plan)
        self.assertEqual(plan['meta']['priority_count'],0)
    def test_compact_evidence_literal(self):
        r,s=self.mk('ООО «Альфа»','a'*600+' ООО «Альфа». Минск. Грузоподъёмность 10 тонн. '+'b'*600)
        compact=compact_review(r,480);self.assertLessEqual(len(compact),480);self.assertIn('Альфа',compact)
        self.assertTrue(all(x in r[8] for x in compact.split('\n[…]\n')))
    async def test_targeted_enrichment_and_xlsx(self):
        s=source(1,name='ООО «Альфа»',phone='');s['content']+=' Минск.'
        extra={'title':s['title'],'url':'https://example1.org/contacts','content':s['title']+'. Минск. Телефон +375 29 123-45-67.'}
        called=[]
        async def search(*a):return [s]
        async def enrich(original,candidates):called.extend(candidates);return original+[extra]
        async def extract(t,*a):
            return json.dumps({'rows':[row(x['id'],x) for x in json.loads(t)['sources']]},ensure_ascii=False)
        async def verify(t,*a):return json.dumps({'checks':[{'id':x['id'],'verdict':'relevant','quote':x['name']} for x in json.loads(t)['candidates']]})
        p=await research_analytics_workbook('Перевозчики Минска от 5 тонн',extract,progress,search,verify=verify,enrich_candidates=enrich)
        self.assertTrue(called);self.assertEqual(p['meta']['sources'],2);self.assertEqual(p['meta']['offers'],1);self.assertEqual(p['meta']['contacts'],1)
        with tempfile.TemporaryDirectory() as d:build_research_report(p,Path(d)/'report.xlsx')
    def test_actual_calculator_static(self):
        p=Path('/mnt/data/TBM_project (6).zip')
        if not p.exists():self.skipTest('Original project not present')
        with zipfile.ZipFile(p) as z:plan={'files':[{'path':n,'content':z.read(n).decode()} for n in z.namelist() if not n.endswith('/')]}
        issues=static_issues(plan,'Создай программу Python для расчёта транспортных расходов в BYN')
        self.assertTrue(any('прямое изменение' in x for x in issues));self.assertTrue(any('quantize' in x for x in issues))

if __name__=='__main__':unittest.main()
