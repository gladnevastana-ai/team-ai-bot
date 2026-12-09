import unittest,json,io,zipfile,asyncio
from tbm_agents import formula_values,reviewed_project,autonomous
class AgentsTests(unittest.IsolatedAsyncioTestCase):
    def test_formula(self):
        cells={'B2':(1200,'n'),'C2':(.45,'n'),'D2':('=B2*C2','f'),'D3':('=SUM(D2:D2)','f')}
        self.assertEqual(formula_values(cells),{'D2':540,'D3':540})
    def test_formula_bad(self):
        self.assertEqual(formula_values({'A1':('=A1','f'),'A2':('=1/0','f'),'A3':('=HYPERLINK("x")','f')}),{'A1':None,'A2':None,'A3':None})
    async def test_project_repair(self):
        plans=[{'files':[{'path':'main.py','content':'print(290)'}]},{'ok':False,'issues':['wrong number']},{'files':[{'path':'main.py','content':'print(74)'}]},{'ok':True,'issues':[]}]
        async def ask(*a):return json.dumps(plans.pop(0))
        async def progress(*a):pass
        b=await reviewed_project('test',ask,progress)
        with zipfile.ZipFile(b) as z:self.assertEqual(z.read('main.py'),b'print(74)')
        self.assertFalse(plans)
    async def test_project_reject(self):
        async def ask(t,s,*a):return json.dumps({'ok':False,'issues':['bad']} if 'проверяющий' in s else {'files':[{'path':'main.py','content':'pass'}]})
        async def progress(*a):pass
        with self.assertRaises(ValueError):await reviewed_project('test',ask,progress)
    async def test_auto(self):
        vals=[json.dumps({'steps':[{'role':'analysis','task':'compute'}],'output':'xlsx'}),'analysis','final']
        async def ask(*a):return vals.pop(0)
        async def progress(*a):pass
        self.assertEqual(await autonomous('task',ask,progress),('xlsx','final',[]))
    async def test_bad_plan(self):
        async def ask(*a):return '{"steps":[{"role":"execute","task":"run"}],"output":"text"}'
        async def progress(*a):pass
        with self.assertRaises(ValueError):await autonomous('task',ask,progress)
    def test_real_excel(self):
        from office_engine import extract
        from pathlib import Path
        p=Path('/mnt/data/TBM_result (7).xlsx')
        if not p.exists():self.skipTest('Original acceptance fixture unavailable')
        text=extract(p);self.assertIn('расчёт TBM: 2570',text)
