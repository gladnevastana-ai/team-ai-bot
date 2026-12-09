import json, unittest
from unittest.mock import patch
import httpx
# Only the HTTP transport is under test; the local runner lacks the OpenAI SDK.
try:
    from openai import AsyncOpenAI
except ImportError:
    import sys, types
    stub=types.ModuleType('openai');stub.AsyncOpenAI=object
    with patch.dict(sys.modules,{'openai':stub}):
        import tbm_fast
else:
    import tbm_fast
class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_memory_and_route(self):
        seen=[]
        async def handler(req):
            body=json.loads(await req.aread());seen.append(body)
            self.assertEqual(int(req.headers['content-length']),len(await req.aread()))
            return httpx.Response(200,json={'ok':True})
        t=tbm_fast.TimingTransport();await t.inner.aclose();t.inner=httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=t) as c:
            with patch('tbm_memory.context_notes',return_value='Предпочитает русский'):
                r=await c.post('http://127.0.0.1:4000/v1/chat/completions',json={'model':'gpt-4o','messages':[{'role':'user','content':'Проанализируй Excel'}]})
                self.assertEqual(r.status_code,200)
        self.assertEqual(seen[0]['model'],'tbm-quality');self.assertIn('Предпочитает русский',seen[0]['messages'][0]['content'])
    async def test_no_note(self):
        seen=[]
        async def handler(req):seen.append(json.loads(await req.aread()));return httpx.Response(200)
        t=tbm_fast.TimingTransport();await t.inner.aclose();t.inner=httpx.MockTransport(handler)
        body={'model':'gpt-4o','messages':[{'role':'user','content':'Привет'}]}
        async with httpx.AsyncClient(transport=t) as c:
            with patch('tbm_memory.context_notes',return_value=''):await c.post('http://127.0.0.1:4000/v1/chat/completions',json=body)
        self.assertEqual(seen,[body])
