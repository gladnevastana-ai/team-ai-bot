"""Regression tests for bounded extraction and evidence attribution. No live API calls."""
import json, os, tempfile, unittest, zipfile
from pathlib import Path
from unittest.mock import patch
import httpx
from openpyxl import load_workbook
from tbm_deep import by_phone, facts, catalog_blocks, useful_excerpt, public_url, enrich_sources, contact_search
from tbm_analytics import (UNKNOWN, REVIEW, key_name, named_mentions, extract_row, recover_names,
                           make_report, merge_contacts, record, research_analytics_workbook,
                           validate_research_plan, build_research_report)
from tbm_static import static_issues

TASK='Найди перевозчиков Минска от 5 тонн и создай Excel'
async def progress(*args):pass

def src(title,content,url='https://example.by/offer'):
    return dict(title=title,content=content,url=url)

def table(plan):return next(s['rows'][1:] for s in plan['sheets'] if s['name']=='Сравнительная таблица')

def model_row(s, **kw):
    return dict(id=1,name=s['title'],capacity='',tariff='',phone='',conditions='',quote=s['content'],**kw) if not kw else dict(dict(id=1,name=s['title'],capacity='',tariff='',phone='',conditions='',quote=s['content']),**kw)

class Deep277(unittest.IsolatedAsyncioTestCase):
    def test_phone_shape(self):
        for value in ('+375 33 666-77-22','+375 (29) 675-90-55','+375297699435','8 029 123-45-67'):
            # National format is 80 + nine-digit number, not an arbitrary sequence.
            self.assertTrue(by_phone(value),value)
        for value in ('0736 5762 8980','+375 29 123-45-678','+375 29 123','+375 29) 123-45-67','+7 999 123-45-67'):
            self.assertFalse(by_phone(value),value)
    def test_ruble_token_and_per_km(self):
        s='Грузовик до 5 тонн. от 45 р/час от 1,4 р/км. Код Т22 размер листа. Телефон 0736 5762 8980.'
        self.assertEqual(facts(s)[:3],['Грузовик до 5 тонн','от 1,4 р/км',''])
        self.assertEqual(facts('Т22 размер листа. Цена 5,40 руб.',True)[1],'5,40 руб.')
    def test_price_ambiguity(self):
        self.assertEqual(facts('Тариф 1,4 BYN/км. Тариф 2,1 BYN/км.')[1],'')
    def test_primary_related_section(self):
        s=src('ООО «Альфа»','ООО «Альфа». Грузоподъёмность 5 тонн.\n### Похожие компании\nООО «Бета» телефон +375 29 123-45-67.')
        self.assertEqual(facts(s['content'])[2],'')
        r=extract_row(model_row(s,phone='+375 29 123-45-67'),{1:s},5,None)
        self.assertEqual(r[3],UNKNOWN)
        self.assertTrue(all(x[3]==UNKNOWN for x in recover_names([s],[],5,None)))
    def test_catalogue_blocks(self):
        s=src('Каталог поставщиков','Альфа ООО Республика Беларусь, Минск. Гофрокартон Т22.\nБета ООО Республика Беларусь, Минск. Гофроящики Т25. +375 29 123-45-67.')
        self.assertEqual(len(catalog_blocks(s['content'])),2)
        r={key_name(x[0]):x for x in recover_names([s],[],None,None,True)}
        self.assertEqual(r['альфа'][3],UNKNOWN);self.assertEqual(r['бета'][3],"'+375 29 123-45-67")
        self.assertIn('Т22',r['альфа'][1]);self.assertIn('Т25',r['бета'][1])
    def test_model_multi_entity_quote(self):
        s=src('Каталог перевозчиков','ООО «Альфа». ООО «Бета». Грузоподъёмность 10 тонн. +375 29 123-45-67.')
        r=extract_row(model_row(s,name='ООО «Альфа»',phone='+375 29 123-45-67',capacity='Грузоподъёмность 10 тонн'),{1:s},5,None)
        self.assertEqual((r[1],r[3],r[5]),(UNKNOWN,UNKNOWN,REVIEW))
    def test_brand_and_alias(self):
        s=src('Грузоперевозки до 5 тонн | Gruzoperevoz','Компания Gruzoperevoz.by, перевозки до 5 тонн.', 'https://gruzoperevoz.by/offer')
        self.assertEqual(len(named_mentions(s)),1)
        self.assertEqual(key_name('ООО «ЭНЗО ПЛЮС»'),key_name('ООО «ЭнзоПлюс»'))
        self.assertEqual(key_name('УП «ЭДОН – 92»'),key_name('УП «ЭДОН - 92»'))
    def test_cross_source_contact_and_conflict(self):
        a=src('ООО «Альфа»','ООО «Альфа». Грузоподъёмность 5 тонн.')
        b=src('ООО «Альфа»','ООО «Альфа». +375 29 123-45-67','https://example.by/contacts')
        c=src('ООО «Альфа»','ООО «Альфа». +375 29 111-22-33','https://example.by/contacts2')
        base=record(a['title'],['Грузоподъёмность 5 тонн','','',''],REVIEW,1,a,'ИИ + проверка выдержки')
        br=record(b['title'],['','', '+375 29 123-45-67',''],REVIEW,2,b,'ИИ + проверка выдержки')
        cr=record(c['title'],['','', '+375 29 111-22-33',''],REVIEW,3,c,'ИИ + проверка выдержки')
        x=base.copy();self.assertEqual(merge_contacts([x],[br]),1);self.assertIn('№2',x[10]);self.assertEqual(x[5],REVIEW)
        x=base.copy();self.assertEqual(merge_contacts([x],[br,cr]),0);self.assertEqual(x[3],UNKNOWN)
        br[7]='https://other.by/contacts';self.assertEqual(merge_contacts([x],[br]),0)
    def test_literal_excerpt(self):
        page='a'*3000+'Грузоподъёмность 5 тонн. Тариф 1,4 BYN/км. +375 29 123-45-67.'+'b'*1000
        value=useful_excerpt(page,False,1050)
        self.assertIn(value,page);self.assertLessEqual(len(value),1050);self.assertIn('Грузоподъёмность',value)
    def test_public_url(self):
        for v in ('http://127.0.0.1/a','http://[::1]/','http://foo.local','https://user:pass@example.by','file:///etc/passwd','https://x.by/\n'):
            self.assertFalse(public_url(v),v)
        self.assertTrue(public_url('https://example.by/contacts'))
    async def test_extract_api_bounds_and_failures(self):
        ss=[src(f'ООО «Тест{i}»','Описание',f'https://example{i}.by/offer') for i in range(15)];calls=[]
        async def handler(req):
            body=json.loads(await req.aread());calls.append(body)
            if body['urls'][0]=='https://example5.by/offer':return httpx.Response(429,json={'error':'limit'})
            return httpx.Response(200,json={'results':[{'url':u,'raw_content':'Данные страницы'} for u in body['urls']]+[{'url':'https://other.by','raw_content':'unexpected'}]})
        real=httpx.AsyncClient
        with patch.dict(os.environ,{'TAVILY_API_KEY':'fake','TBM_DEEP_EXTRACT':'true'}),patch('tbm_deep.httpx.AsyncClient',side_effect=lambda *a,**kw:real(transport=httpx.MockTransport(handler))):
            out=await enrich_sources(ss)
        self.assertEqual(len(out),15);self.assertEqual(len(calls),2);self.assertEqual(sum('page_content' in x for x in out),5)
        self.assertTrue(all(len(x['urls'])<=5 and x['extract_depth']=='basic' for x in calls));self.assertEqual(out[0]['content'],'Описание')
    async def test_contact_search_bounds(self):
        ss=[src('Альфа','Описание')];calls=[]
        async def handler(req):
            body=json.loads(await req.aread());calls.append(body);host=body['include_domains'][0]
            return httpx.Response(200,json={'results':[{'url':f'https://{host}/contacts','title':'Альфа','content':'Телефон'},{'url':'https://unrelated.by/','title':'Другое','content':'Телефон'}]})
        real=httpx.AsyncClient
        with patch.dict(os.environ,{'TAVILY_API_KEY':'fake','TBM_DEEP_CONTACT_SEARCH':'true'}),patch('tbm_deep.httpx.AsyncClient',side_effect=lambda *a,**kw:real(transport=httpx.MockTransport(handler))):
            out=await contact_search(ss,[('Альфа','https://example.by/offer'),('Бета','https://example2.by/offer'),('Гамма','https://example3.by/offer')])
        self.assertEqual(len(calls),2);self.assertEqual(len(out),3);self.assertEqual(out[0],ss[0]);self.assertNotIn('https://unrelated.by/',[x['url'] for x in out])
    async def test_original_excerpt_preserved(self):
        s=src('ООО «Альфа»','Исходная выдержка');s['page_content']='ООО «Альфа». Грузоподъёмность 5 тонн. +375 29 123-45-67.'
        async def search(*args):return [s]
        async def ask(*args):self.fail('No model expected')
        p=await research_analytics_workbook(TASK,ask,progress,search,ai_enabled=False)
        sr=next(x['rows'] for x in p['sheets'] if x['name']=='Источники');self.assertEqual(sr[1][5],'Исходная выдержка');self.assertIn('Грузоподъёмность',sr[1][3]);self.assertEqual(table(p)[0][5],REVIEW)
        with tempfile.TemporaryDirectory() as d:build_research_report(p,Path(d)/'result.xlsx')
    def test_actual_project_static_if_available(self):
        p=Path('/mnt/data/TBM_project (3).zip')
        if not p.exists():self.skipTest('Original user project unavailable')
        with zipfile.ZipFile(p) as z:plan={'files':[{'path':n,'content':z.read(n).decode()} for n in z.namelist() if not n.endswith('/')]}
        issues=static_issues(plan,'Создай программу Python для расчёта транспортных расходов')
        self.assertEqual(sum('=-1' in x for x in issues),6)
    def test_replay_actual_sources_if_available(self):
        for n in (4,5):
            p=Path(f'/mnt/data/TBM_research ({n}).xlsx')
            if not p.exists():self.skipTest('Original user workbook unavailable')
            w=load_workbook(p,read_only=True)
            try:ss=[src(r[1],r[3],r[2]) for r in list(w['Источники'].values)[1:]]
            finally:w.close()
            plan=make_report(TASK if n==4 else 'Поставщики гофрокартона Минской области',ss,[],0,0,set(),0,False,n==5)
            validate_research_plan(plan);rows=table(plan)
            self.assertEqual(plan['meta']['sources'],60 if n==4 else 52);self.assertEqual(plan['meta']['matches'],0)
            self.assertGreaterEqual(sum(r[1]!=UNKNOWN for r in rows),4 if n==4 else 12)
            if n==4:
                self.assertTrue(any('1,4 р/км' in r[2] for r in rows));self.assertFalse(any('0736 5762 8980' in r[3] for r in rows))
            else:self.assertTrue(any('Промэкоресурс' in r[0] and '5,40 руб.' in r[2] for r in rows))
            with tempfile.TemporaryDirectory() as d:build_research_report(plan,Path(d)/'result.xlsx')
