import json, os, unittest
from unittest.mock import patch
from tbm_quality import research_workbook,is_direct_research
from tbm_retry import PRIMARY,tool_completion
from tbm_agents import parse_object
from test_quota275 import FakeHTTP,client_for

async def progress(*args):pass

class Research275(unittest.IsolatedAsyncioTestCase):
    async def test_generic_supplier_report(self):
        task='Найди поставщиков гофрокартона в Минске и создай Excel'
        self.assertTrue(is_direct_research('/auto',task))
        self.assertFalse(is_direct_research('/auto',task+' с формулами'))
        self.assertTrue(is_direct_research('/researchxlsx','Найди поставщиков упаковки'))
        sources=[{'title':'ООО Упаковка','url':'https://example.org/a','content':'Гофрокартон Т-22; 2 BYN/шт.'}]
        async def search(*args):return sources
        async def ask(t,s,*args):
            self.assertIn('характеристика объекта',s)
            self.assertNotIn('грузоподъёмностью ТС',s)
            return json.dumps({'rows':[{'id':1,'name':'ООО Упаковка','capacity':'Гофрокартон Т-22','tariff':'2 BYN/шт.','phone':'','conditions':'','quote':sources[0]['content']}]},ensure_ascii=False)
        plan,n,fail=await research_workbook(task,ask,progress,search,wide=True,generic=True)
        self.assertEqual((n,fail,plan['meta']['matches']),(1,0,0))
        self.assertIn('Характеристики',plan['sheets'][1]['rows'][0][1]);self.assertEqual(plan['sheets'][1]['rows'][1][2],'2 BYN/шт.')
    async def test_duplicate_carriers_keep_evidence(self):
        sources=[{'title':'ООО А','url':f'https://example{i}.org','content':'Грузоподъёмность 10 тонн'} for i in range(2)]
        async def search(*args):return sources
        async def ask(t,*args):return json.dumps({'rows':[{'id':i+1,'name':'ООО А','capacity':'Грузоподъёмность 10 тонн'} for i in range(2)]},ensure_ascii=False)
        plan,n,fail=await research_workbook('Найди перевозчиков от 5 тонн',ask,progress,search,wide=True)
        self.assertEqual((n,fail,plan['meta']['matches'],plan['meta']['unique_candidates'],plan['meta']['duplicates']),(2,0,1,1,1))
        self.assertEqual(plan['sheets'][-1]['name'],'Повторные сведения')
        self.assertEqual(len(plan['sheets'][3]['rows']),3)
    async def test_short_quota_keeps_output_budget(self):
        calls=[]
        async def no_wait(t):pass
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'fake'}),patch('tbm_retry.asyncio.sleep',no_wait):
            result=await tool_completion(client_for(iter([FakeHTTP(429,'quota',{'Retry-After':'4.3'}),'ok']),calls),'test','system',False,parse_object)
        self.assertEqual(result,'ok');self.assertEqual([x['model'] for x in calls],[PRIMARY,PRIMARY]);self.assertEqual(calls[0]['max_tokens'],calls[1]['max_tokens'])
    async def test_conflicting_capacity_moves_to_uncertain(self):
        sources=[{'title':'ООО А','url':f'https://example{i}.org','content':f'Грузоподъёмность {n} тонн'} for i,n in enumerate([10,2])]
        async def search(*args):return sources
        async def ask(t,*args):return json.dumps({'rows':[{'id':i+1,'name':'ООО А','capacity':x['content']} for i,x in enumerate(sources)]},ensure_ascii=False)
        plan,n,fail=await research_workbook('Найди перевозчиков от 5 тонн',ask,progress,search,wide=True)
        self.assertEqual(plan['meta']['matches'],0);self.assertEqual(plan['meta']['unique_candidates'],1);self.assertIn('противоречивые',plan['sheets'][1]['rows'][1][5])
