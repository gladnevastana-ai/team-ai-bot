import unittest, tempfile, sqlite3, types, sys, os, ast
from pathlib import Path
from unittest.mock import patch, AsyncMock
from contextlib import closing
import tbm_memory as m
import tbm_stability as s
import test_memory

class StabilityTests(unittest.TestCase):
    def test_roundtrip_checkpoint(self):
        # Same snapshot machinery as production, simulated remote API.
        t=test_memory.MemoryTests(); t.setUp()
        try:
            t.setup_db()
            hist=[{'role':'user','content':'Код Север'},{'role':'assistant','content':'Принято'}]
            s.checkpoint(1,hist);self.assertEqual(s.checkpoint(2),[])
            self.assertIn('версия 1',m.backup(t.store))
            m.DB.unlink();m.STATE.unlink();m.restore(t.store)
            self.assertEqual(s.checkpoint(1),hist);s.checkpoint(1,clear=True);self.assertEqual(s.checkpoint(1),[])
            self.assertIn('Текущая версия снимка: 1',m.status())
        finally:t.doCleanups()
    def test_bounds(self):
        h=[{'role':r,'content':'я'*7000,'metadata':{'image':object()}} for i in range(50) for r in ('user','assistant')]
        h.append({'role':'user','content':'pending'})
        v=s.clean_history(h)
        self.assertTrue(v);self.assertEqual(v[0]['role'],'user');self.assertEqual(v[-1]['role'],'assistant');self.assertLessEqual(len(v),24)
        import json
        self.assertLessEqual(len(json.dumps(v,ensure_ascii=False).encode()),48000);self.assertNotIn('metadata',v[0])
    def test_empty(self):
        self.assertEqual(s.clean_history([{'role':'user','content':'unfinished'}]),[])
    def test_patches(self):
        # Extract pure transforms without executing build script against /app.
        tree=ast.parse(Path('patch_bot.py').read_text()); ns={}
        for n in tree.body:
            if isinstance(n,ast.FunctionDef) and n.name.startswith('stability_'):
                exec(compile(ast.Module(body=[n],type_ignores=[]),'patch','exec'),ns)
        main='''def entry_points():\n    return [\n        CommandHandler("start", start),\n    ]\ndef states():\n    return {\n        CHOOSING: [\n        ],\n    }\nconv=ConversationHandler(allow_reentry=True)\n'''
        changed=ns['stability_main'](main);ast.parse(changed);self.assertEqual(changed.count('tbm_stability'),2);self.assertIn('allow_reentry=False',changed)
        conv='''async def start_conversation(update,context):\n    if conv_id:\n        message_content = 'hello'\nasync def reply(update,context):\n    try:\n        if not chat_session:\n            history: list[dict] = []\n            context.user_data["chat_session"] = chat_session\n        context.user_data["last_ai_chat_id"] = last_btn_msg.chat_id\n    finally:\n        pass\n'''
        changed=ns['stability_conversation'](conv);ast.parse(changed);self.assertIn('await __import__("tbm_stability").save',changed)

class ResumeTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_called_once_and_history_loaded(self):
        f=AsyncMock(return_value=2)
        modules={
            'tbm_pro':types.SimpleNamespace(authorized=lambda u:True),
            'handlers.conversation':types.SimpleNamespace(reply_and_new_message=f),
            'handlers.common':types.SimpleNamespace(_get_pool=lambda c:object()),
            'database.database':types.SimpleNamespace(get_user=AsyncMock(return_value={'id':1}),set_active_provider=AsyncMock(),set_user_provider_settings=AsyncMock(),update_user_settings=AsyncMock())}
        update=types.SimpleNamespace(effective_user=types.SimpleNamespace(id=1));ctx=types.SimpleNamespace(user_data={})
        history=[{'role':'user','content':'test'},{'role':'assistant','content':'ok'}]
        with patch.dict(sys.modules,modules),patch.dict(os.environ,{'LITELLM_MASTER_KEY':'test'}),patch.object(s,'checkpoint',return_value=history):
            self.assertEqual(await s.resume(update,ctx),2)
        f.assert_awaited_once_with(update,ctx);self.assertEqual(ctx.user_data['tbm_resume_history'],history);self.assertEqual(ctx.user_data['active_provider'],'openai')
    async def test_unauthorized(self):
        f=AsyncMock(); modules={'tbm_pro':types.SimpleNamespace(authorized=lambda u:False),'handlers.conversation':types.SimpleNamespace(reply_and_new_message=f),'handlers.common':types.SimpleNamespace(_get_pool=lambda c:None),'database.database':types.SimpleNamespace(get_user=f,set_active_provider=f,set_user_provider_settings=f,update_user_settings=f)}
        with patch.dict(sys.modules,modules):self.assertIsNone(await s.resume(None,None))
        f.assert_not_awaited()
