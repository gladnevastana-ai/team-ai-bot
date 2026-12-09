import os, sqlite3, tempfile, unittest, json
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
import httpx
from cryptography.fernet import Fernet, InvalidToken
import tbm_memory as m

class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        d=Path(self.tmp.name)
        self.paths=patch.multiple(m,DB=d/'data'/'db.sqlite',STATE=d/'data'/'revision',_last_digest=None,_last_result='',_conflict=False);self.paths.start();self.addCleanup(self.paths.stop)
        self.env=patch.dict(os.environ,{'TBM_MEMORY':'true','SUPABASE_URL':'https://example.supabase.co','SUPABASE_SERVICE_KEY':'sb_secret_test','TBM_MEMORY_KEY':Fernet.generate_key().decode()});self.env.start();self.addCleanup(self.env.stop)
        self.remote={'revision':0,'payload':None}
        def handler(req):
            self.assertEqual(req.headers['apikey'],'sb_secret_test');self.assertNotIn('authorization',req.headers)
            if req.method=='GET':return httpx.Response(200,json=[self.remote])
            if req.url.params['revision']!=f'eq.{self.remote["revision"]}':return httpx.Response(200,json=[])
            self.remote.update(json.loads(req.content));return httpx.Response(200,json=[self.remote])
        self.store=m.SnapshotStore(httpx.MockTransport(handler));self.addCleanup(self.store.client.close)
    def setup_db(self):
        m.restore(self.store)
        with closing(sqlite3.connect(m.DB)) as c, c:c.execute('CREATE TABLE users (id INTEGER PRIMARY KEY, message TEXT)');c.execute('INSERT INTO users VALUES (1,?)',('secret history',))
    def test_roundtrip(self):
        self.setup_db();m.note_op(1,'add','Проект ТБМ');self.assertIn('версия 1',m.backup(self.store));self.assertNotIn('secret history',self.remote['payload']);m.DB.unlink();m.STATE.unlink();m.restore(self.store)
        with closing(sqlite3.connect(m.DB)) as c, c:self.assertEqual(c.execute('SELECT message FROM users').fetchone()[0],'secret history')
        self.assertEqual(m.note_op(1,'list')[0][1],'Проект ТБМ')
    def test_isolation(self):
        self.setup_db();note=m.note_op(1,'add','private')[0][0];self.assertEqual(m.note_op(2,'list'),[]);m.note_op(2,'delete',str(note));self.assertEqual(len(m.note_op(1,'list')),1)
        token=m.CURRENT_USER.set(2)
        try:self.assertEqual(m.context_notes(),'')
        finally:m.CURRENT_USER.reset(token)
        m.note_op(1,'delete','all');self.assertEqual(m.note_op(1,'list'),[])
    def test_conflict(self):
        self.setup_db();self.remote['revision']=5;self.assertIn('Конфликт',m.backup(self.store));self.assertTrue(m._conflict)
    def test_wrong_key(self):
        self.setup_db();m.backup(self.store);m.DB.unlink();m.STATE.unlink()
        with patch.dict(os.environ,{'TBM_MEMORY_KEY':Fernet.generate_key().decode()}):
            with m.SnapshotStore(self.store.client._transport) as other:
                with self.assertRaises(InvalidToken):m.restore(other)
        self.assertFalse(m.DB.exists())
    def test_local_conflict(self):
        self.setup_db();m.backup(self.store);m.STATE.write_text('0')
        with self.assertRaises(m.Conflict):m.restore(self.store)
    def test_disabled(self):
        with patch.dict(os.environ,{'TBM_MEMORY':'false'}):
            m.restore();self.assertIn('выключена',m.backup());self.assertFalse(m.DB.exists())
    def test_wal_snapshot(self):
        self.setup_db()
        with closing(sqlite3.connect(m.DB)) as c, c:
            c.execute('PRAGMA journal_mode=WAL');c.execute('INSERT INTO users VALUES (2,?)',('wal data',));c.commit();self.assertIn('версия 1',m.backup(self.store))
        rev,data=self.store.read();p=m.DB.parent/'check.db';p.write_bytes(data)
        with closing(sqlite3.connect(p)) as c, c:self.assertEqual(c.execute('SELECT count(*) FROM users').fetchone()[0],2)
if __name__=='__main__':unittest.main(verbosity=2)
