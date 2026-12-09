import json, unittest, zipfile
from tbm_agents import reviewed_project
from tbm_quality import research_workbook
async def progress(*args): pass
class Validation274(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_path_full_replacement(self):
        vals=[{'files':[{'path':'../bad.py','content':'pass'}]}, {'files':[{'path':'main.py','content':'pass'}]}, {'ok':True,'issues':[]}]
        calls=[]
        async def ask(t,s,*a):
            calls.append((t,s));return json.dumps(vals.pop(0))
        with zipfile.ZipFile(await reviewed_project('test',ask,progress)) as z:self.assertEqual(z.namelist(),['main.py'])
        self.assertIn('Файл №1',calls[1][0]);self.assertIn('ВЕСЬ проект',calls[1][1])
    async def test_split_evidence(self):
        sources=[{'title':'TOPca.by','url':'https://example.org','content':'Грузоподъёмностью 5 т.\n\nТариф 60 руб/ч.'}]
        async def research(*a):return sources
        async def ask(*a):return json.dumps({'rows':[{'id':1,'name':'TOPca.by','capacity':'Грузоподъемностью 5 т','tariff':'60 руб/ч','phone':'123456789','quote':'не дословная цитата'}]},ensure_ascii=False)
        plan,n,fail=await research_workbook('от 5 тонн',ask,progress,research)
        self.assertEqual((n,fail),(1,0));row=plan['sheets'][0]['rows'][1];self.assertEqual(row[3],'Не указано');self.assertEqual(row[-1],sources[0]['content'])
    async def test_empty_extraction_keeps_candidates(self):
        sources=[{'title':'Example','url':'https://example.org','content':'Грузоподъёмностью 5 т.'}]
        async def research(*a):return sources
        async def ask(*a):return '{"rows":[]}'
        plan,n,fail=await research_workbook('от 5 тонн',ask,progress,research)
        self.assertEqual((n,fail),(0,0));self.assertEqual(plan['meta']['fallback_count'],1);self.assertEqual(len(plan['sheets'][1]['rows']),2)
    async def test_real_sources_replay(self):
        import pathlib, xml.etree.ElementTree as ET
        path=pathlib.Path('/mnt/data/TBM_research.xlsx')
        if not path.exists(): self.skipTest('Original workbook unavailable')
        ns={'m':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        with zipfile.ZipFile(path) as z:
            root=ET.fromstring(z.read('xl/worksheets/sheet4.xml'))
        data=[[''.join(c.itertext()) for c in r] for r in root.findall('.//m:row',ns)][1:]
        sources=[dict(title=r[1],url=r[2],content=r[3]) for r in data]
        async def research(*a):return sources
        async def ask(t,*a):
            batch=json.loads(t)['sources']
            return json.dumps({'rows':[{'id':x['id'],'name':x['title'],'capacity':'','quote':'bad quote'} for x in batch]},ensure_ascii=False)
        plan,n,fail=await research_workbook('Найди перевозчиков от 5 тонн',ask,progress,research)
        self.assertEqual(len(sources),8);self.assertEqual((n,fail),(8,0));self.assertEqual(len(plan['sheets'][1]['rows']),9)
