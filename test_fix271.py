import json, unittest, zipfile
from types import SimpleNamespace
from unittest.mock import patch
from tbm_agents import reviewed_project, autonomous, parse_object
from tbm_retry import tool_completion, readable_text

async def progress(*args):pass
class FixTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_repair_then_success(self):
        responses=iter([json.dumps({'files':[{'path':'main.py','content':'print(290)'}]}),json.dumps({'ok':False,'issues':['wrong number']}),'broken json',json.dumps({'files':[{'path':'main.py','content':'print(74)'}]}),json.dumps({'ok':True,'issues':[]})])
        async def ask(*args):return next(responses)
        with zipfile.ZipFile(await reviewed_project('task',ask,progress)) as z:self.assertEqual(z.read('main.py'),b'print(74)')
    async def test_invalid_verdict_not_accepted(self):
        async def ask(t,s,*args):return '{"ok":true}' if 'проверяющий' in s else '{"files":[{"path":"main.py","content":"pass"}]}'
        with self.assertRaises(ValueError):await reviewed_project('task',ask,progress)
    async def test_research_batches(self):
        sources=[{'title':str(i),'url':f'https://example.com/{i}','content':'X'*1800} for i in range(12)]
        calls=[]
        async def ask(t,s,*args):
            calls.append(t)
            if 'Планировщик' in s:return json.dumps({'steps':[{'role':'research','task':'search'},{'role':'analysis','task':'compare'}],'output':'xlsx'})
            return 'факт'
        async def fake_research(*args):return sources
        with patch('tbm_agents.research',fake_research):out,_,ev=await autonomous('task',ask,progress)
        self.assertEqual(out,'xlsx');self.assertEqual(ev,sources);self.assertEqual(len(calls),7);self.assertLess(max(map(len,calls)),5000)
    async def test_truncated_response_retry(self):
        class Client:
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            @property
            def chat(self):return SimpleNamespace(completions=self)
            async def create(self,**kw):return next(responses)
        def resp(text,reason):return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text),finish_reason=reason)])
        responses=iter([resp('{"files":','length'),resp('{"ok":true}','stop')])
        async def no_sleep(*args):pass
        with patch('tbm_retry.asyncio.sleep',no_sleep):self.assertEqual(json.loads(await tool_completion(Client,'task','system',True,parse_object)),{'ok':True})
    def test_table(self):
        self.assertEqual(readable_text('| A | B |\n|---|---|\n|1|2|'),'A: 1 • B: 2')
    def test_fenced_json(self):self.assertEqual(parse_object('```json\n{"x":1}\n```'),{'x':1})
