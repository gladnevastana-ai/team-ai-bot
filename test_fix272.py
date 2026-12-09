import json,unittest,zipfile,os
from types import SimpleNamespace
from unittest.mock import patch
from tbm_agents import autonomous,reviewed_project,parse_object,PARTIAL_PREFIX
from tbm_retry import tool_completion
async def progress(*args):pass
class Reliability(unittest.IsolatedAsyncioTestCase):
    async def test_reserve_after_empty(self):
        calls=[]
        class Client:
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            @property
            def chat(self):return SimpleNamespace(completions=self)
            async def create(self,**kw):
                calls.append(kw)
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='' if len(calls)==1 else 'готово'),finish_reason='length' if len(calls)==1 else 'stop')])
        async def no_sleep(*args):pass
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'fake'}),patch('tbm_retry.asyncio.sleep',no_sleep):
            self.assertEqual(await tool_completion(Client,'task','system',False,parse_object),'готово')
        self.assertEqual(calls[1]['model'],'openrouter-reserve');self.assertGreater(calls[1]['max_tokens'],calls[0]['max_tokens'])
    async def test_partial_sources(self):
        sources=[{'title':'A','url':'https://example.org','content':'source'}]
        async def research(*args):return sources
        async def ask(t,s,*args):
            if 'Планировщик' in s:return json.dumps({'steps':[{'role':'research','task':'search'},{'role':'analysis','task':'compare'}],'output':'xlsx'})
            if 'Извлеки' in s:return 'fact'
            raise ValueError('empty')
        with patch('tbm_agents.research',research):out,result,ev=await autonomous('task',ask,progress)
        self.assertEqual(out,'xlsx');self.assertTrue(result.startswith(PARTIAL_PREFIX));self.assertEqual(ev,sources)
    async def test_patch_preserves_files(self):
        vals=[{'files':[{'path':'main.py','content':'print(290)'},{'path':'README.md','content':'readme'}]},{'ok':False,'issues':['wrong number']},{'files':[{'path':'main.py','content':'print(74)'}]},{'ok':True,'issues':[]}]
        async def ask(*args):return json.dumps(vals.pop(0))
        with zipfile.ZipFile(await reviewed_project('task',ask,progress)) as z:
            self.assertEqual(z.read('main.py'),b'print(74)');self.assertEqual(z.read('README.md'),b'readme')
