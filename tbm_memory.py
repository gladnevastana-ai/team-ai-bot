"""Opt-in encrypted SQLite snapshots, explicit per-user notes, no network on chat path."""
import asyncio, contextvars, hashlib, logging, os, re, sqlite3, tempfile, threading, time
from pathlib import Path
from contextlib import closing
import httpx
from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger('tbm.memory')
DB = Path('data/gemini_bot.db')
STATE = Path('data/.tbm_snapshot_revision')
LIMIT = 8 * 1024 * 1024
LOCK = threading.RLock()
CURRENT_USER = contextvars.ContextVar('tbm_user', default=None)
_last_digest = None
_last_result = 'ещё не выполнено'
_conflict = False

def enabled():
    return os.getenv('TBM_MEMORY','false').lower() == 'true'

class MemoryConfigError(ValueError): pass

class SnapshotStore:
    def __init__(self, transport=None):
        base = os.getenv('SUPABASE_URL', '').strip().rstrip('/')
        if base.endswith('/rest/v1'): base = base[:-8]
        if not re.fullmatch(r'https://[a-z0-9]+\.supabase\.co',base):
            raise MemoryConfigError('SUPABASE_URL_INVALID: use https://PROJECT.supabase.co')
        key = os.getenv('SUPABASE_SERVICE_KEY','').strip()
        if not key or key.startswith('sb_publishable_'):
            raise MemoryConfigError('SUPABASE_SERVICE_KEY_INVALID: use server secret key')
        try:
            self.fernet = Fernet(os.getenv('TBM_MEMORY_KEY','').strip().encode())
        except (ValueError, TypeError):
            raise MemoryConfigError('TBM_MEMORY_KEY_INVALID: expected Fernet key (44 characters)') from None
        log.info('TBM memory configuration validated')
        headers = {'apikey':key,'Accept':'application/json'}
        if not key.startswith('sb_secret_'): headers['Authorization']='Bearer '+key
        self.client = httpx.Client(base_url=base+'/rest/v1/',headers=headers,timeout=httpx.Timeout(20,connect=5),transport=transport,follow_redirects=False)
    def __enter__(self): return self
    def __exit__(self,*args): self.client.close()
    def read(self):
        r=self.client.get('tbm_snapshot',params={'id':'eq.1','select':'revision,payload'});r.raise_for_status()
        rows=r.json()
        if not isinstance(rows,list) or len(rows)!=1: raise MemoryConfigError('SUPABASE_SNAPSHOT_ROW_MISSING: check SQL setup and id=1')
        rev, payload=rows[0]['revision'],rows[0]['payload']
        if type(rev) is not int or rev<0 or (rev==0)!=(payload is None): raise ValueError('Некорректная запись резервной копии')
        if payload is None:return rev,None
        if len(payload)>LIMIT*2:raise ValueError('Слишком большая облачная копия')
        data=self.fernet.decrypt(payload.encode())
        if len(data)>LIMIT:raise ValueError('Слишком большая база')
        return rev,data
    def write(self,rev,data):
        if not data or len(data)>LIMIT:raise ValueError('Размер базы превышает 8 МБ')
        r=self.client.patch('tbm_snapshot',params={'id':'eq.1','revision':f'eq.{rev}','select':'revision'},headers={'Prefer':'return=representation'},json={'revision':rev+1,'payload':self.fernet.encrypt(data).decode()});r.raise_for_status()
        rows=r.json()
        if len(rows)!=1 or rows[0].get('revision')!=rev+1:raise Conflict('Конфликт версий; запись остановлена')
        return rev+1

class Conflict(RuntimeError): pass

def state_write(rev):
    STATE.parent.mkdir(parents=True,exist_ok=True)
    tmp=STATE.with_suffix('.tmp');tmp.write_text(str(rev));os.replace(tmp,STATE)

def check_db(path):
    with closing(sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro',uri=True)) as db:
        if db.execute('PRAGMA quick_check').fetchone()!=('ok',):raise ValueError('Повреждённая SQLite')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone():raise ValueError('Не найдена таблица users')

def restore(store=None):
    if not enabled(): return
    if store is None:
        with SnapshotStore() as s:return restore(s)
    rev,data=store.read()
    DB.parent.mkdir(parents=True,exist_ok=True)
    if DB.exists():
        if (STATE.exists() and int(STATE.read_text())==rev) or (rev==0 and not STATE.exists()):
            check_db(DB);state_write(rev);return
        raise Conflict('Локальная и облачная версии различаются. Автоматическая замена запрещена')
    if data is not None:
        if any(Path(str(DB)+suffix).exists() for suffix in ('-wal','-shm')):raise Conflict('Обнаружены файлы WAL/SHM без базы')
        with tempfile.TemporaryDirectory(dir=DB.parent) as d:
            p=Path(d)/'restore.db';p.write_bytes(data);check_db(p);os.chmod(p,0o600);os.replace(p,DB)
    state_write(rev)
    log.info('TBM memory restored revision=%s',rev)

def snapshot_bytes():
    if not DB.exists():raise ValueError('База ещё не создана')
    if DB.stat().st_size>LIMIT:raise ValueError('База превышает 8 МБ')
    deadline=time.monotonic()+10
    def progress(status,remaining,total):
        if time.monotonic()>deadline or total*page_size>LIMIT:raise ValueError('Превышен лимит копирования')
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/'backup.db'
        with closing(sqlite3.connect(f'{DB.resolve().as_uri()}?mode=ro',uri=True,timeout=3)) as src, closing(sqlite3.connect(p)) as dst:
            page_size=src.execute('PRAGMA page_size').fetchone()[0]
            src.backup(dst,pages=128,progress=progress,sleep=.05)
        check_db(p)
        if p.stat().st_size>LIMIT:raise ValueError('База превышает 8 МБ')
        return p.read_bytes()

def backup(store=None,force=False):
    global _last_digest,_last_result,_conflict
    if not enabled():return 'Облачная память выключена'
    with LOCK:
        if _conflict:return 'Конфликт версий: копирование остановлено до перезапуска и проверки'
        try:
            if not STATE.exists():raise ValueError('Не выполнено восстановление при запуске')
            rev=int(STATE.read_text());data=snapshot_bytes();digest=hashlib.sha256(data).hexdigest()
            if not force and digest==_last_digest:return _last_result
            if store is None:
                with SnapshotStore() as s:new_rev=s.write(rev,data)
            else:new_rev=store.write(rev,data)
            state_write(new_rev);_last_digest=digest;_last_result=f'Копия сохранена, версия {new_rev}, {time.strftime("%Y-%m-%d %H:%M:%S",time.gmtime())} UTC'
            log.info('TBM memory saved revision=%s bytes=%s',new_rev,len(data))
        except Conflict:
            _conflict=True;_last_result='Конфликт версий: копирование остановлено';log.error('TBM memory conflict')
        except Exception as e:
            _last_result='Копия не сохранена: '+type(e).__name__;log.warning('TBM memory backup failed: %s',type(e).__name__)
        return _last_result

def status():
    if not enabled(): return 'Облачная память: выключена; данные локальные и могут исчезнуть'
    try: rev = int(STATE.read_text())
    except (OSError, ValueError): rev = 'неизвестна'
    return f'Облачная память: включена\nТекущая версия снимка: {rev}\nПоследняя операция копирования в этом процессе: {_last_result}' 

# Notes live in the same SQLite database and are included in encrypted snapshots.
def note_op(uid,action,text=''):
    uid=int(uid)
    with closing(sqlite3.connect(DB,timeout=3)) as c, c:
        c.execute('CREATE TABLE IF NOT EXISTS tbm_notes (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, note TEXT NOT NULL)')
        if action=='add':
            if not text.strip() or len(text)>500:raise ValueError('Заметка: от 1 до 500 символов')
            if c.execute('SELECT count(*) FROM tbm_notes WHERE user_id=?',(uid,)).fetchone()[0]>=20:raise ValueError('Максимум 20 заметок; удалите лишние')
            c.execute('INSERT INTO tbm_notes(user_id,note) VALUES (?,?)',(uid,text.strip()))
        elif action=='delete':
            if text=='all':c.execute('DELETE FROM tbm_notes WHERE user_id=?',(uid,))
            elif text.isdecimal():c.execute('DELETE FROM tbm_notes WHERE user_id=? AND id=?',(uid,int(text)))
            else:raise ValueError('Укажите номер заметки или all')
        return c.execute('SELECT id,note FROM tbm_notes WHERE user_id=? ORDER BY id',(uid,)).fetchall()

def context_notes():
    uid=CURRENT_USER.get()
    if uid is None or not DB.exists():return ''
    try:
        with closing(sqlite3.connect(f'{DB.resolve().as_uri()}?mode=ro',uri=True,timeout=.15)) as c:
            rows=c.execute('SELECT note FROM tbm_notes WHERE user_id=? ORDER BY id DESC LIMIT 10',(int(uid),)).fetchall()
        return '\n'.join(r[0] for r in reversed(rows))[:3000]
    except sqlite3.Error:return ''

async def backup_job(context):await asyncio.to_thread(backup)

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO)
    try:restore()
    except Exception as e:
        if isinstance(e, MemoryConfigError): detail = str(e)
        elif isinstance(e, InvalidToken): detail = 'SNAPSHOT_DECRYPT_FAILED: check original encryption key; do not reset cloud data'
        elif isinstance(e, httpx.HTTPStatusError): detail = f'SUPABASE_HTTP_{e.response.status_code}'
        elif isinstance(e, Conflict): detail = 'SNAPSHOT_CONFLICT: local and cloud state conflict'
        elif isinstance(e, httpx.RequestError): detail = 'SUPABASE_CONNECTION_FAILED'
        else: detail = type(e).__name__ + ': check snapshot integrity and local database'
        log.error('TBM memory restore failed: %s; startup stopped to protect history',detail)
        raise SystemExit(1)
