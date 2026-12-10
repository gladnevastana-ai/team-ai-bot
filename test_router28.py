import asyncio, json, os, time, unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
import tbm_router28 as r
from tbm_agents import parse_object
from tbm_deep import facts
from tbm_analytics import extract_row

class FakeClient:
    def __init__(self,results,seen):
        self.results=results;self.seen=seen;self.chat=NS(completions=NS(create=self.create))
    async def __aenter__(self):return self
    async def __aexit__(self,*args):pass
    async def create(self,**params):
        self.seen.append(params);x=self.results.pop(0)
        if isinstance(x,Exception):raise x
        return NS(choices=[NS(message=NS(content=x),finish_reason='stop')],usage=NS(prompt_tokens=20,completion_tokens=10,total_tokens=30))
class HTTPError(Exception):
    def __init__(self,status,delay=None):self.status_code=status;self.response=NS(headers={'retry-after':str(delay)} if delay is not None else {})

def state():return {'attempts':0,'prompt_tokens':0,'completion_tokens':0}
class Router28(unittest.IsolatedAsyncioTestCase):
    def test_optin_and_no_paid_model(self):
        with patch.dict(os.environ,{'GROQ_KEY':'x','OPENROUTER_API_KEY':'x','HF_TOKEN':'x','POLLINATIONS_API_KEY':'x','CLOUDFLARE_API_TOKEN':'x','CLOUDFLARE_ACCOUNT_ID':'a'*32},clear=True):
            self.assertEqual([x.alias for x in r.routes()],['tbm-tool-quality','tbm-tool-fast','openrouter-reserve'])
            self.assertEqual(r.routes()[-1].model,'openrouter/free')
            os.environ['TBM_CF_FREE_CONFIRMED']='true';self.assertIn('cloudflare-text',[x.alias for x in r.routes()])
    def test_optional_keys(self):
        with patch.dict(os.environ,{'HF_TOKEN':'x','TBM_HF_CREDITS_ONLY':'true','TBM_HF_MODEL':'org/model','POLLINATIONS_API_KEY':'x','TBM_POLLINATIONS_CREDITS_ONLY':'true','GEMINI_API_TOKEN':'x','TBM_GEMINI_FREE_CONFIRMED':'true'},clear=True):
            self.assertEqual(len(r.routes()),5)
            self.assertTrue(all(x.base.startswith('https://') for x in r.routes()[2:]))
            os.environ['TBM_HF_MODEL']='org/model,paid/model';self.assertNotIn('huggingface-text',[x.alias for x in r.routes()])
    async def test_reservation(self):
        b=r.Budget();a,c=r.routes()[:2]; now=time.monotonic()
        _,reservation=await b.acquire([a],7000,now+1)
        self.assertGreater(b.delay(a,2000,now),0)
        selected,_=await b.acquire([a,c],2000,now+1);self.assertEqual(selected,c)
        await b.outcome(a,True,reservation=reservation,actual=500)
        self.assertEqual(b.delay(a,2000,time.monotonic()),0)
    async def test_rejected_and_cooldown(self):
        b=r.Budget();a=r.routes()[0];_,ticket=await b.acquire([a],5000,time.monotonic()+1)
        await b.outcome(a,False,5,reservation=ticket,rejected=True)
        self.assertEqual(ticket[1],0);self.assertGreater(b.delay(a,1000,time.monotonic()),0)
    async def test_route_switch_on_429(self):
        seen=[];results=[HTTPError(429,60),'hello'];st=state()
        with patch.object(r,'BUDGET',r.Budget()),patch.dict(os.environ,{'GROQ_KEY':'x'},clear=True):
            out=await r.complete(lambda:FakeClient(results,seen),'task','sys',False,parse_object,'standard',st)
        self.assertEqual(out,'hello');self.assertEqual([x['model'] for x in seen],['tbm-tool-quality','tbm-tool-fast']);self.assertEqual(st['attempts'],2)
    async def test_json_error_retry(self):
        seen=[];results=[HTTPError(400),'{"rows":[]}']
        with patch.object(r,'BUDGET',r.Budget()),patch.dict(os.environ,{'GROQ_KEY':'x'},clear=True):
            out=await r.complete(lambda:FakeClient(results,seen),'task','extract',True,parse_object,'analytics',state())
        self.assertEqual(json.loads(out),{'rows':[]});self.assertIn('response_format',seen[0]);self.assertNotIn('response_format',seen[1])
    async def test_cloudflare_direct(self):
        seen=[];results=['{"rows":[]}']
        with patch.object(r,'BUDGET',r.Budget()),patch.object(r,'AsyncOpenAI',side_effect=lambda **kw:FakeClient(results,seen)) as client,patch.dict(os.environ,{'GROQ_KEY':'x','CLOUDFLARE_API_TOKEN':'x','CLOUDFLARE_ACCOUNT_ID':'a'*32,'TBM_CF_FREE_CONFIRMED':'true'},clear=True):
            await r.complete(lambda:None,'task','extract',True,parse_object,'analytics',state())
            self.assertIn('/ai/v1',client.call_args.kwargs['base_url'])
            self.assertNotIn('extra_body',seen[0])
    def test_minimum_order_not_price(self):
        self.assertEqual(facts('Минимальный заказ: 1 000 руб. Доставка',True)[1],'')
        self.assertEqual(facts('Цена 1 000 руб./шт.',True)[1],'1 000 руб./шт.')
    def test_model_minimum_order(self):
        source={'title':'ООО «Тест»','content':'ООО «Тест». Минимальный заказ: 1 000 руб.','url':'https://example.by'}
        row=extract_row({'id':1,'name':'ООО «Тест»','capacity':'','tariff':'1 000 руб.','phone':'','conditions':'','quote':source['content']},{1:source},None,None)
        self.assertEqual(row[2],'Не указано')
    async def test_v2_dispatch(self):
        from tbm_retry import tool_completion,begin_job,end_job
        seen=[];results=['answer']
        with patch.object(r,'BUDGET',r.Budget()),patch.dict(os.environ,{'GROQ_KEY':'x','TBM_ROUTER_V2':'true'},clear=True):
            token=begin_job()
            try:
                self.assertEqual(await tool_completion(lambda:FakeClient(results,seen),'task','sys',False,parse_object),'answer')
            finally:end_job(token)
        self.assertEqual(seen[0]['model'],'tbm-tool-quality')
    async def test_external_403_falls_back(self):
        seen=[];external=[HTTPError(403)];local=['{"rows":[]}']
        with patch.object(r,'BUDGET',r.Budget()),patch.object(r,'AsyncOpenAI',side_effect=lambda **kw:FakeClient(external,seen)),patch.dict(os.environ,{'GROQ_KEY':'x','CLOUDFLARE_API_TOKEN':'x','CLOUDFLARE_ACCOUNT_ID':'a'*32,'TBM_CF_FREE_CONFIRMED':'true'},clear=True):
            out=await r.complete(lambda:FakeClient(local,seen),'task','extract',True,parse_object,'analytics',state())
            self.assertEqual(json.loads(out),{'rows':[]});self.assertEqual(seen[1]['model'],'tbm-tool-fast');self.assertGreater(r.BUDGET.cooldown['cloudflare-text'],time.monotonic())
