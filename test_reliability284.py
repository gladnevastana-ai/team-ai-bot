"""Regression scenarios from Render 2026-12-11. No real API calls or generated-code execution."""
import asyncio
import json
import os
import time
import unittest
import zipfile
from unittest.mock import patch

import tbm_router28 as router
from tbm_agents import ProjectIncomplete, parse_object, reviewed_project
from tbm_analytics import UNKNOWN, anchored_phone, extract_row, extraction_row
from tbm_provider282 import object_reply
from tbm_tools import project_zip
from test_analytics276 import source, row, progress
from test_router28 import FakeClient, HTTPError, state


def files(*pairs):
    return {'files': [{'path':p, 'content':c} for p,c in pairs]}


def fake_ask(responses, calls):
    async def ask(text,system,structured=False,profile='standard'):
        calls.append((profile,text,system))
        answer=responses.pop(0)
        if isinstance(answer,Exception):raise answer
        return json.dumps(answer,ensure_ascii=False)
    return ask


class Coding284(unittest.IsolatedAsyncioTestCase):
    async def test_syntax_error_repairs_only_bad_file(self):
        calls=[]
        a=fake_ask([files(('main.py','print(1)'),('tests/test_main.py','def test_bad('),('README.md','Run Python')),
                    files(('tests/test_main.py','def test_ok():\n    assert 1 == 1')),
                    {'ok':True,'issues':[]}],calls)
        data=await reviewed_project('Создай Python проект',a,progress,phase_ask=a)
        self.assertEqual([x[0] for x in calls],['code_generate','code_repair','code_review'])
        payload=json.loads(calls[1][1])
        self.assertEqual(payload['file']['path'],'tests/test_main.py')
        self.assertNotIn('project',payload)
        self.assertEqual(payload['other_paths'],['main.py','README.md'])
        with zipfile.ZipFile(data) as z:
            self.assertEqual(z.read('main.py'),b'print(1)')
            self.assertEqual(z.read('README.md'),b'Run Python')
            self.assertEqual(z.read('tests/test_main.py'),b'def test_ok():\n    assert 1 == 1')
            self.assertFalse(z.comment)

    async def test_invalid_path_repairs_only_invalid_file(self):
        calls=[]
        a=fake_ask([files(('main.py','pass'),('README.md','readme'),('LICENSE','MIT')),
                    files(('LICENSE.txt','MIT')),
                    {'ok':True,'issues':[]}],calls)
        with zipfile.ZipFile(await reviewed_project('test',a,progress,phase_ask=a)) as z:
            self.assertEqual(z.namelist(),['main.py','README.md','LICENSE.txt'])
        self.assertEqual(json.loads(calls[1][1])['file']['path'],'LICENSE')

    async def test_review_named_file_uses_small_context(self):
        calls=[]
        a=fake_ask([files(('main.py','print(1)'),('README.md','run')),
                    {'ok':False,'issues':['main.py: wrong result']},files(('main.py','print(2)')),
                    {'ok':True,'issues':[]}],calls)
        with zipfile.ZipFile(await reviewed_project('test',a,progress,phase_ask=a)) as z:
            self.assertEqual(z.read('main.py'),b'print(2)')
        self.assertNotIn('project',json.loads(calls[2][1]))

    async def test_review_timeout_delivers_marked_draft(self):
        calls=[]
        a=fake_ask([files(('main.py','print(1)')),TimeoutError()],calls)
        with self.assertRaises(ProjectIncomplete) as cm:
            await reviewed_project('test',a,progress,phase_ask=a)
        with zipfile.ZipFile(cm.exception.data) as z:
            self.assertIn(b'NOT VERIFIED',z.comment)
            self.assertIn('ЧЕРНОВИК',z.read('TBM_DRAFT_WARNING.txt').decode())
            self.assertEqual(z.read('main.py'),b'print(1)')

    async def test_invalid_initial_archive_keeps_valid_files_on_timeout(self):
        calls=[]
        a=fake_ask([files(('main.py','print(1)'),('../evil.py','pass'),('tests/bad.py','def f(')),TimeoutError()],calls)
        with self.assertRaises(ProjectIncomplete) as cm:
            await reviewed_project('test',a,progress,phase_ask=a)
        with zipfile.ZipFile(cm.exception.data) as z:
            self.assertEqual(z.namelist(),['main.py','TBM_DRAFT_WARNING.txt'])
            self.assertIn('Пропущено недопустимых файлов: 2',z.read('TBM_DRAFT_WARNING.txt').decode())

    async def test_no_valid_files_does_not_send_archive(self):
        a=fake_ask([files(('../bad.py','pass')),TimeoutError()],[])
        with self.assertRaises(ValueError) as cm:
            await reviewed_project('test',a,progress,phase_ask=a)
        self.assertNotIsInstance(cm.exception,ProjectIncomplete)

    async def test_patch_cannot_replace_unrelated_file(self):
        a=fake_ask([files(('main.py','pass'),('bad.py','def f(')),files(('main.py','print(999)'))],[])
        with self.assertRaises(ProjectIncomplete) as cm:
            await reviewed_project('test',a,progress,phase_ask=a)
        with zipfile.ZipFile(cm.exception.data) as z:
            self.assertEqual(z.read('main.py'),b'pass')
            self.assertNotIn('bad.py',z.namelist())

    async def test_cancel_propagates(self):
        async def a(*args,**kwargs):raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):await reviewed_project('test',a,progress,phase_ask=a)

    def test_windows_case_and_reserved_paths(self):
        for names in [('A.py','a.py'),('aux.txt',),('a.py','a.py/b.txt'),('x//y.py',),('x/./y.py',),('foo./x.py',),('credentials/a.txt',)]:
            with self.subTest(names=names),self.assertRaises(ValueError):
                project_zip(files(*[(n,'pass') for n in names]))

    def test_compile_catches_invalid_context(self):
        for content in ['return 2','break','continue','await x()']:
            with self.subTest(content=content),self.assertRaises(SyntaxError):project_zip(files(('main.PY',content)))

    def test_compile_does_not_execute(self):
        with zipfile.ZipFile(project_zip(files(('main.py','raise RuntimeError("never executed")')))) as z:
            self.assertIn(b'raise RuntimeError',z.read('main.py'))


class Routing284(unittest.IsolatedAsyncioTestCase):
    env={'GROQ_KEY':'fake','OPENROUTER_API_KEY':'fake','CLOUDFLARE_API_TOKEN':'fake',
         'CLOUDFLARE_ACCOUNT_ID':'a'*32,'TBM_CF_FREE_CONFIRMED':'true',
         'POLLINATIONS_API_KEY':'fake','TBM_POLLINATIONS_CREDITS_ONLY':'true'}

    async def test_code_429_stays_on_groq(self):
        b=router.Budget(); seen=[]; replies=[HTTPError(429,60),'{}']
        with patch.object(router,'BUDGET',b),patch.dict(os.environ,self.env,clear=True),patch.object(router,'AsyncOpenAI',side_effect=AssertionError('external call')):
            out=await router.complete(lambda:FakeClient(replies,seen),'task','sys',True,parse_object,'code_repair',state())
        self.assertEqual(json.loads(out),{})
        self.assertEqual([x['model'] for x in seen],['tbm-tool-quality','tbm-tool-fast'])

    async def test_reserved_groq_wait_instead_of_slow_fallback(self):
        b=router.Budget(); seen=[]
        now=time.monotonic()
        for r in router.routes()[:2]:b.history[r.alias].append([now-59.9,7900,0])
        with patch.object(router,'BUDGET',b),patch.dict(os.environ,self.env,clear=True),patch.object(router,'AsyncOpenAI',side_effect=AssertionError('external call')):
            out=await router.complete(lambda:FakeClient(['{}'],seen),'task','sys',True,parse_object,'code_repair',state())
        self.assertEqual(json.loads(out),{})
        self.assertEqual(seen[0]['model'],'tbm-tool-quality')

    async def test_large_repair_adjusts_cap_to_feasible_reservation(self):
        b=router.Budget();seen=[];large='x'*15000
        with patch.object(router,'BUDGET',b),patch.dict(os.environ,self.env,clear=True),patch.object(router,'AsyncOpenAI',side_effect=AssertionError('external call')):
            await router.complete(lambda:FakeClient(['{}'],seen),large,'sys',True,parse_object,'code_repair',state())
        self.assertLess(seen[0]['max_tokens'],4500)
        self.assertLessEqual((len((large+'sys').encode())+2)//3+100+seen[0]['max_tokens'],8000)

    async def test_single_file_repair_cap_is_smaller(self):
        b=router.Budget();seen=[]
        text=json.dumps({'file':{'path':'x.py','content':'pass'}})
        with patch.object(router,'BUDGET',b),patch.dict(os.environ,self.env,clear=True):
            await router.complete(lambda:FakeClient(['{}'],seen),text,'sys',True,parse_object,'code_repair',state())
        self.assertEqual(seen[0]['max_tokens'],1000)

    async def test_oversized_context_does_not_bypass_quota(self):
        b=router.Budget();seen=[]
        with patch.object(router,'BUDGET',b),patch.dict(os.environ,self.env,clear=True):
            with self.assertRaisesRegex(ValueError,'Контекст проекта слишком велик'):
                await router.complete(lambda:FakeClient([],seen),'x'*30000,'sys',True,parse_object,'code_repair',state())
        self.assertEqual(seen,[])

    async def test_extraction_policy_unchanged(self):
        b=router.Budget();seen=[]
        with patch.object(router,'BUDGET',b),patch.dict(os.environ,self.env,clear=True),patch.object(router,'AsyncOpenAI',return_value=FakeClient(['{"rows":[]}'],seen)):
            await router.complete(lambda:None,'task','extract',True,parse_object,'analytics',state())
        self.assertEqual(seen[0]['model'],'@cf/mistralai/mistral-small-3.1-24b-instruct')


class Evidence284(unittest.TestCase):
    def test_missing_id_recovered_only_from_unique_evidence(self):
        a,b=source(1),source(2)
        data=row(None,b)
        parsed=object_reply(json.dumps({'rows':[data]}),parse_object,'extract','analytics')
        r,reason=extraction_row(parsed['rows'][0],{1:5,2:9},{1:a,2:b},5,None)
        self.assertIsNone(reason);self.assertEqual(r[6],9)

    def test_missing_id_ambiguity_and_invention_rejected(self):
        a=source(1)
        r,reason=extraction_row(row(None,a),{1:5,2:9},{1:a,2:dict(a,url='https://other.by')},5,None)
        self.assertIsNone(r);self.assertEqual(reason,'source_id')
        r,_=extraction_row(row(None,a,quote='invented'),{1:5},{1:a},5,None)
        self.assertIsNone(r)

    def test_phone_format_preserves_source_text(self):
        s=source(1,phone='8 029 123-45-67')
        self.assertEqual(anchored_phone('+375 (29) 1234567',s['content']),'8 029 123-45-67')
        r=extract_row(row(1,s,phone='+375 (29) 1234567'),{1:s},5,None)
        self.assertEqual(r[3],'8 029 123-45-67')
        self.assertEqual(anchored_phone('+375 29 0000000',s['content']),'')

    def test_formatted_phone_does_not_cross_company_boundary(self):
        s={'title':'Каталог поставщиков','url':'https://example.by','content':'Альфа ООО Республика Беларусь, Минск. Гофрокартон Т22.\nБета ООО Республика Беларусь, Минск. Гофрокартон Т25. +375 29 123-45-67.'}
        p={'id':1,'name':'Альфа ООО','capacity':'Гофрокартон Т22','phone':'+375 (29) 1234567','tariff':'','conditions':'','quote':''}
        r=extract_row(p,{1:s},None,None)
        self.assertEqual(r[3],UNKNOWN)

class EndToEnd284(unittest.IsolatedAsyncioTestCase):
    async def test_real_agent_router_contract_for_both_render_failures(self):
        # Exercise the actual agent + V2 router + retry contract, not just each unit.
        from tbm_retry import tool_completion, begin_job, end_job
        variants=[
            (files(('main.py','print(1)'),('README.md','Run Python'),('LICENSE','MIT')),files(('LICENSE.txt','MIT')),'LICENSE.txt'),
            (files(('main.py','print(1)'),('README.md','Run Python'),('tests/test_main.py','def test_bad(')),files(('tests/test_main.py','def test_ok():\n    assert 1 == 1')),'tests/test_main.py'),
        ]
        for original,repaired,expected in variants:
            with self.subTest(expected=expected):
                b=router.Budget();seen=[]
                replies=[json.dumps(x,ensure_ascii=False) for x in (original,repaired,{'ok':True,'issues':[]})]
                async def ask(t,s,structured=False,profile='standard'):
                    return await tool_completion(lambda:FakeClient(replies,seen),t,s,structured,parse_object,profile)
                with patch.object(router,'BUDGET',b),patch.dict(os.environ,Routing284.env,clear=True),patch.object(router,'AsyncOpenAI',side_effect=AssertionError('unexpected external route')):
                    token=begin_job()
                    try:data=await reviewed_project('test',ask,progress,phase_ask=ask)
                    finally:end_job(token)
                with zipfile.ZipFile(data) as z:
                    self.assertIn(expected,z.namelist());self.assertEqual(z.read('main.py'),b'print(1)')
                self.assertEqual(len(seen),3);self.assertEqual(replies,[])
                self.assertTrue(all(x['model'] in ('tbm-tool-quality','tbm-tool-fast') for x in seen))
                self.assertIn('file',json.loads(seen[1]['messages'][1]['content']))
                self.assertEqual(seen[-1]['max_tokens'],900)

    async def test_global_daily_hold_is_respected_by_code(self):
        from datetime import datetime,timezone
        b=router.Budget();seen=[]
        env={**Routing284.env,'TBM_TOOL_QUOTA_HOLD_DAY':datetime.now(timezone.utc).date().isoformat()}
        with patch.object(router,'BUDGET',b),patch.dict(os.environ,env,clear=True),patch.object(router,'AsyncOpenAI',side_effect=AssertionError('unexpected external route')):
            with self.assertRaises(TimeoutError):await router.complete(lambda:FakeClient([],seen),'task','sys',True,parse_object,'code_repair',state())
        self.assertEqual(seen,[])
