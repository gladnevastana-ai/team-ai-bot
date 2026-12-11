"""2.8.3 release tests: isolated SQLite and mock HTTP only; no live credentials."""
import asyncio, json, os, sqlite3, tempfile, time, unittest, zipfile
from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch, AsyncMock
import httpx
from cryptography.fernet import Fernet
import tbm_memory as m
import tbm_router28 as router
from tbm_quota282 import DailyStore
from tbm_agents import parse_object
from tbm_provider282 import object_reply, envelope
from tbm_analytics import (UNKNOWN,REVIEW,extraction_row,extract_row,anchored,research_analytics_workbook,build_research_report,validate_research_plan)
from tbm_static import static_issues
from test_router28 import FakeClient,state
from test_analytics276 import source,row,progress,sheet

class Memory283(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory();self.addCleanup(d.cleanup);p=Path(d.name)
        q=patch.multiple(m,DB=p/'db.sqlite',STATE=p/'revision',_last_digest=None,_last_result='',_conflict=False,_recovery_last_try=float('-inf'),_recovery_digest=None,_recovery_result='');q.start();self.addCleanup(q.stop)
        q=patch.dict(os.environ,{'TBM_MEMORY':'true','TBM_RECOVERY_ENABLED':'false','SUPABASE_URL':'https://example.supabase.co','SUPABASE_SERVICE_KEY':'sb_secret_fake','TBM_MEMORY_KEY':Fernet.generate_key().decode(),'AUTHORIZED_USER':'123','TBM_BACKUP_ADMIN_ID':''});q.start();self.addCleanup(q.stop)
        self.remote={'revision':0,'payload':None};self.archives=[];self.requests=[];self.lose_ack=False;self.fail_read=False;self.slot_race=False
        def handler(req):
            target=req.url.path.rsplit('/',1)[-1];self.requests.append((req.method,target))
            if target=='tbm_snapshot_recovery':
                if req.method=='GET':return httpx.Response(200,json=[{k:x[k] for k in ('slot','digest')} for x in self.archives])
                item=json.loads(req.content)
                if self.slot_race:
                    self.slot_race=False;self.archives.append({'slot':item['slot'],'digest':'a'*64,'payload':'other','base_revision':1});return httpx.Response(409)
                if any(x['slot']==item['slot'] or x['digest']==item['digest'] for x in self.archives):return httpx.Response(409)
                self.archives.append(item);return httpx.Response(201)
            if req.method=='GET':
                if self.fail_read:raise httpx.ReadTimeout('mock',request=req)
                return httpx.Response(200,json=[self.remote])
            if req.url.params['revision']!=f'eq.{self.remote["revision"]}':return httpx.Response(200,json=[])
            self.remote.update(json.loads(req.content))
            if self.lose_ack:
                self.lose_ack=False;raise httpx.ReadTimeout('ack lost',request=req)
            return httpx.Response(200,json=[{'revision':self.remote['revision']}])
        self.store=m.SnapshotStore(httpx.MockTransport(handler));self.addCleanup(self.store.client.close)
        m.restore(self.store)
        with closing(sqlite3.connect(m.DB)) as c,c:c.execute('CREATE TABLE users (id INTEGER PRIMARY KEY, message TEXT)');c.execute('INSERT INTO users VALUES (1,?)',('local history',))
    def remote_branch(self):
        self.remote={'revision':2,'payload':self.store.fernet.encrypt(b'other branch').decode()}
    def test_ack_lost_after_commit(self):
        self.lose_ack=True
        self.assertIn('версия 1',m.backup(self.store));self.assertEqual(m.STATE.read_text(),'1');self.assertFalse(m.pending_path().exists());self.assertFalse(m._conflict)
        self.assertEqual(self.requests.count(('PATCH','tbm_snapshot')),1)
    def test_pending_reconciles_then_saves_new_changes(self):
        data=m.snapshot_bytes();m.pending_write(0,m.digest_bytes(data));self.store.write(0,data)
        m.note_op(1,'add','новая заметка')
        self.assertIn('версия 2',m.backup(self.store));self.assertEqual(m.STATE.read_text(),'2');self.assertNotEqual(self.store.read()[1],data)
    def test_restore_pending_after_restart(self):
        data=m.snapshot_bytes();m.pending_write(0,m.digest_bytes(data));self.store.write(0,data)
        m.restore(self.store);self.assertEqual(m.STATE.read_text(),'1');self.assertFalse(m.pending_path().exists())
    def test_divergence_remains_blocked_on_manual_backup(self):
        self.remote_branch();before=self.remote.copy()
        self.assertIn('Конфликт',m.backup(self.store));self.assertTrue(m._conflict)
        self.assertIn('Конфликт',m.backup(self.store,force=True));self.assertEqual(self.remote,before);self.assertEqual(m.STATE.read_text(),'0')
        self.assertEqual(m.note_op(1,'list'),[])
    def test_conflict_readback_failure_keeps_guard(self):
        self.remote_branch();self.fail_read=True
        self.assertIn('Конфликт',m.backup(self.store));self.assertTrue(m._conflict)
    def test_force_recovers_identical_remote(self):
        data=m.snapshot_bytes();self.store.write(0,data);m._conflict=True
        self.assertIn('версия 1',m.backup(self.store,force=True));self.assertFalse(m._conflict);self.assertEqual(self.remote['revision'],1)
    def test_status_read_only(self):
        self.remote_branch();before=self.remote.copy();r=m.backup_status(self.store)
        self.assertIn('Облачная ревизия: 2',r);self.assertIn('Локальная ревизия: 0',r);self.assertEqual(self.remote,before);self.assertEqual(m.STATE.read_text(),'0')
    def test_encrypted_export_and_admin(self):
        blob=m.encrypted_export();self.assertNotIn(b'local history',blob);self.assertEqual(self.store.fernet.decrypt(blob),m.snapshot_bytes());self.assertTrue(m.backup_admin(123));self.assertFalse(m.backup_admin(124))
        with patch.dict(os.environ,{'AUTHORIZED_USER':'123,124'}):
            self.assertFalse(m.backup_admin(123))
            with patch.dict(os.environ,{'TBM_BACKUP_ADMIN_ID':'124'}):self.assertTrue(m.backup_admin(124));self.assertFalse(m.backup_admin(123))
    def test_archive_conflict_no_main_overwrite(self):
        self.remote_branch();before=self.remote.copy()
        with patch.dict(os.environ,{'TBM_RECOVERY_ENABLED':'true'}):
            self.assertIn('слот 1',m.backup(self.store));self.assertTrue(m._conflict)
            self.assertEqual(self.remote,before);self.assertEqual(len(self.archives),1);self.assertEqual(self.store.fernet.decrypt(self.archives[0]['payload']),m.snapshot_bytes())
            self.assertIn('слот 1',m.backup(self.store,force=True));self.assertEqual(len(self.archives),1)
            m.note_op(1,'add','новая ветка');self.assertIn('слот 2',m.backup(self.store,force=True));self.assertEqual(self.remote,before)
    def test_archive_slot_race(self):
        self.slot_race=True
        self.assertEqual(self.store.write_recovery(0,m.snapshot_bytes()),2);self.assertEqual(len(self.archives),2)
    def test_archive_full(self):
        self.archives=[{'slot':i,'digest':f'{i:064x}'} for i in range(1,9)]
        with self.assertRaisesRegex(ValueError,'recovery_slots_full'):self.store.write_recovery(0,m.snapshot_bytes())
        self.assertEqual(len(self.archives),8)
    def test_archive_duplicate(self):
        data=m.snapshot_bytes();self.assertEqual(self.store.write_recovery(0,data),1);self.assertEqual(self.store.write_recovery(0,data),1);self.assertEqual(len(self.archives),1)

class Research283(unittest.IsolatedAsyncioTestCase):
    def test_id_mapping_and_numeric_string(self):
        s=source(7);r,reason=extraction_row(row('1',s),{1:7},{1:s},5,None)
        self.assertIsNone(reason);self.assertEqual(r[6],7)
    def test_wrong_id_unique_evidence_recovered(self):
        a,b=source(1),source(2);r,reason=extraction_row(row(99,b),{1:10,2:20},{1:a,2:b},5,None)
        self.assertIsNone(reason);self.assertEqual(r[6],20);self.assertEqual(r[0],b['title'])
    def test_ambiguous_evidence_stays_rejected(self):
        a=source(1);r,reason=extraction_row(row(99,a),{1:10,2:20},{1:a,2:dict(a,url='https://other.by')},5,None)
        self.assertIsNone(r);self.assertEqual(reason,'source_id')
    def test_fake_quote_does_not_repair_wrong_id(self):
        a,b=source(1),source(2);r,reason=extraction_row(row(99,b,quote='invented'),{1:10,2:20},{1:a,2:b},5,None)
        self.assertIsNone(r);self.assertEqual(reason,'source_id')
    def test_boolean_id_rejected(self):
        a=source(1);r,reason=extraction_row(row(True,a),{1:10},{1:a},5,None)
        self.assertIsNone(r);self.assertEqual(reason,'source_id')
    def test_field_independent_and_markup(self):
        s=source(1);r=extract_row(row(1,s,name='**'+s['title']+'**',tariff='1 BYN/км',phone='`+375 29 123-45-67`'),{1:s},5,None)
        self.assertIsNotNone(r);self.assertEqual(r[2],UNKNOWN);self.assertNotEqual(r[3],UNKNOWN)
        self.assertEqual(anchored('**10 тонн**','Грузоподъёмность 10 тонн.'),'10 тонн')
    def test_catalogue_entry_fields_stay_local(self):
        s={'title':'Каталог поставщиков','url':'https://example.by','content':'Альфа ООО Республика Беларусь, Минск. Гофрокартон Т22.\nБета ООО Республика Беларусь, Минск. Гофрокартон Т25. +375 29 123-45-67.'}
        p={'id':1,'name':'Альфа ООО','capacity':'Гофрокартон Т22','phone':'+375 29 123-45-67','tariff':'','conditions':'','quote':''}
        r=extract_row(p,{1:s},None,None);self.assertIsNotNone(r);self.assertEqual(r[1],'Гофрокартон Т22');self.assertEqual(r[3],UNKNOWN)
    async def test_report_local_ids_across_batches(self):
        ss=[source(i) for i in range(1,13)];calls=[]
        async def search(*args):return ss
        async def ask(t,*args):
            group=json.loads(t)['sources'];calls.append([s['id'] for s in group]);return json.dumps({'rows':[row(str(s['id']),s) for s in group]},ensure_ascii=False)
        p=await research_analytics_workbook('Перевозчики от 5 тонн',ask,progress,search)
        self.assertEqual(p['meta']['offers'],12);self.assertEqual(p['meta']['fallback_count'],0);self.assertEqual(p['meta']['dropped'],0);self.assertTrue(all(x==list(range(1,len(x)+1)) for x in calls));validate_research_plan(p)
        with tempfile.TemporaryDirectory() as d:build_research_report(p,Path(d)/'result.xlsx')
    async def test_drop_diagnostics_preserve_good_fields(self):
        s=source(1)
        async def search(*a):return [s]
        async def ask(t,*a):return json.dumps({'rows':[row(1,s,tariff='fake'),row(1,s,name='fiction')]})
        p=await research_analytics_workbook('Перевозчики от 5 тонн',ask,progress,search)
        self.assertEqual(p['meta']['dropped_by_reason'],{'name_not_in_source':1});self.assertEqual(p['meta']['field_drops'],{'tariff':1});self.assertEqual(p['meta']['records'],1)
        self.assertIn(['Причина отклонения ИИ: имя не найдено в источнике',1],sheet(p,'Качество исследования'))

class Provider283(unittest.IsolatedAsyncioTestCase):
    def test_reasoning_wrapper_and_id(self):
        obj=object_reply('<think>analysis</think>\n```json\n{"rows":[{"id":"2","name":"x"}]}\n```',parse_object,'extract','analytics')
        self.assertEqual(obj['rows'][0]['id'],2)
        with self.assertRaises(ValueError):object_reply('<think>unfinished {"rows":[]}',parse_object,'extract','analytics')
        with self.assertRaises(ValueError):object_reply('Here is JSON {"rows":[]}',parse_object,'extract','analytics')
    async def test_slow_cf_uses_fast_if_quota_available(self):
        b=router.Budget();b.latency['cloudflare-text']=10;seen=[]
        with patch.object(router,'BUDGET',b),patch.dict(os.environ,{'GROQ_KEY':'x','CLOUDFLARE_API_TOKEN':'x','CLOUDFLARE_ACCOUNT_ID':'a'*32,'TBM_CF_FREE_CONFIRMED':'true'},clear=True):
            st=state();await router.complete(lambda:FakeClient(['{"rows":[]}'],seen),'task','extract',True,parse_object,'analytics',st)
        self.assertEqual(seen[0]['model'],'tbm-tool-fast');self.assertIn('tbm-tool-fast',st['extraction_routes'])
    async def test_openrouter_long_cooldown(self):
        o=router.Route('openrouter-reserve','openrouter/free','OPENROUTER_API_KEY');f=router.Route('tbm-tool-fast','openai/gpt-oss-20b','GROQ_KEY',tpm=8000);b=router.Budget();seen=[]
        # Only reserve is available on first call; second call uses fast model.
        with patch.object(router,'BUDGET',b),patch.object(router,'routes',return_value=[o]):
            with self.assertRaises(TimeoutError):await router.complete(lambda:FakeClient([TimeoutError()],seen),'task','system',False,parse_object,'standard',state())
        self.assertGreater(b.cooldown[o.alias]-time.monotonic(),100)
        with patch.object(router,'BUDGET',b),patch.object(router,'routes',return_value=[o,f]):
            out=await router.complete(lambda:FakeClient(['ok'],seen),'task','system',False,parse_object,'standard',state())
        self.assertEqual(out,'ok');self.assertEqual(seen[-1]['model'],f.alias)
    async def test_probe_counts_failed_response_tokens(self):
        r=router.Route('tbm-tool-fast','model','GROQ_KEY',tpm=8000);b=router.Budget()
        with patch.object(router,'BUDGET',b),patch.object(router,'routes',return_value=[r]):
            out=await router.probe(lambda:FakeClient(['not json'],[]))
        self.assertIn('model_json/JSONDecodeError / HTTP 200',out);self.assertEqual(b.history[r.alias][-1][1],30)
    async def test_pollinations_json_mode_optin(self):
        r=router.Route('pollinations-text','model','POLLINATIONS_API_KEY','https://gen.pollinations.ai/v1');b=router.Budget()
        response=envelope(b'{"choices":[{"message":{"content":"{\\"ok\\":true}"},"finish_reason":"stop"}]}',200,'application/json')
        with patch.object(router,'BUDGET',b),patch.object(router,'routes',return_value=[r]),patch.object(router,'pollinations',AsyncMock(return_value=response)) as call,patch.dict(os.environ,{'POLLINATIONS_API_KEY':'fake','TBM_POLLINATIONS_JSON_MODE':'true'},clear=True):
            out=await router.probe(lambda:None)
        self.assertIn('JSON OK',out);self.assertEqual(call.await_args.args[0]['response_format'],{'type':'json_object'})
    async def test_hold_today_expires_by_date(self):
        r=router.routes()[0];b=router.Budget()
        with patch.dict(os.environ,{'TBM_TOOL_QUOTA_HOLD_DAY':datetime.now(timezone.utc).date().isoformat()}):
            with self.assertRaises(TimeoutError):await b.acquire([r],100,time.monotonic()+1)
        with patch.dict(os.environ,{'TBM_TOOL_QUOTA_HOLD_DAY':'2000-01-01'}):await b.acquire([r],100,time.monotonic()+1)
    async def test_quota_blocked_when_memory_conflicted(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'db';sqlite3.connect(p).close();b=router.Budget(DailyStore(p));r=router.routes()[0]
            with patch.dict(os.environ,{'TBM_MEMORY':'true'}),patch.object(m,'_conflict',True):
                with self.assertRaises(TimeoutError):await b.acquire([r],100,time.monotonic()+1)
                self.assertEqual(b.daily[r.alias],0)

class Code283(unittest.TestCase):
    def test_readme_import_and_version(self):
        plan={'files':[{'path':'pkg/__init__.py','content':''},{'path':'pkg/impl.py','content':'from dataclasses import dataclass\n@dataclass(slots=True)\nclass Thing: pass\n'},{'path':'README.md','content':'```python\nfrom pkg import Thing\n```\nPython >= 3.8'}]}
        issues=static_issues(plan)
        self.assertTrue(any('не экспортируется' in x for x in issues));self.assertTrue(any('3.10+' in x for x in issues))
        plan['files'][0]['content']='from .impl import Thing';plan['files'][2]['content']='from pkg import Thing\nPython >= 3.10';self.assertFalse(static_issues(plan))
    def test_actual_generated_project(self):
        p=Path('/mnt/data/TBM_project (7).zip')
        if not p.exists():self.skipTest('Original project not present')
        with zipfile.ZipFile(p) as z:plan={'files':[{'path':n,'content':z.read(n).decode()} for n in z.namelist() if not n.endswith('/')]}
        issues=static_issues(plan,'Создай программу Python для расчёта транспортных расходов в BYN')
        for part in ('не экспортируется','3.10+','общий контекст Decimal','прямое изменение','Decimal.quantize'):
            self.assertTrue(any(part in x for x in issues),part)

if __name__=='__main__':unittest.main()
