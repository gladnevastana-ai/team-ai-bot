"""Opt-in encrypted SQLite snapshots, explicit per-user notes, no network on chat path."""
import asyncio, contextvars, hashlib, json, logging, os, re, sqlite3, tempfile, threading, time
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
_recovery_last_try = float('-inf')
_recovery_digest = None
_recovery_result = 'ещё не выполнено'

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

    def write_recovery(self,rev,data):
        """Append-only encrypted recovery slots. At most eight; never overwrite another branch."""
        if not data or len(data)>LIMIT:raise ValueError('recovery_size')
        digest=digest_bytes(data)
        for _ in range(3):
            r=self.client.get('tbm_snapshot_recovery',params={'select':'slot,digest'});r.raise_for_status()
            rows=r.json()
            if not isinstance(rows,list) or len(rows)>8 or any(type(x.get('slot')) is not int or not 1<=x['slot']<=8 for x in rows):raise ValueError('recovery_metadata')
            for row in rows:
                if row.get('digest')==digest:return row['slot']
            used={x['slot'] for x in rows};slot=next((x for x in range(1,9) if x not in used),None)
            if slot is None:raise ValueError('recovery_slots_full')
            r=self.client.post('tbm_snapshot_recovery',headers={'Prefer':'return=minimal'},json={'slot':slot,'base_revision':rev,'digest':digest,'payload':self.fernet.encrypt(data).decode()})
            if r.status_code==409:continue
            r.raise_for_status();return slot
        raise RuntimeError('recovery_slot_race')

class Conflict(RuntimeError): pass

def state_write(rev):
    STATE.parent.mkdir(parents=True,exist_ok=True)
    tmp=STATE.with_suffix('.tmp');tmp.write_text(str(rev));os.replace(tmp,STATE)

def digest_bytes(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None

def pending_path():
    return STATE.with_name(STATE.name+'.pending')

def pending_read():
    try:
        v=json.loads(pending_path().read_text())
        if type(v.get('revision')) is int and v['revision']>=0 and re.fullmatch(r'[0-9a-f]{64}',v.get('digest','')):return v
    except (OSError,ValueError,TypeError,AttributeError):pass
    return None

def pending_write(rev,digest):
    p=pending_path();tmp=p.with_name(p.name+'.tmp')
    tmp.write_text(json.dumps({'revision':rev,'digest':digest}));os.chmod(tmp,0o600);os.replace(tmp,p)

def clear_pending():
    pending_path().unlink(missing_ok=True)

def reconcile(store,rev,data,*,allow_identical=False):
    """Read-only proof of an already committed write. No automatic merge or forced CAS."""
    remote_rev,remote=store.read();pending=pending_read();remote_digest=digest_bytes(remote)
    if remote_rev==rev:return rev,None
    if remote_rev>rev and remote is not None and (
            (pending and pending['revision']==rev and remote_rev==rev+1 and remote_digest==pending['digest'])
            or (allow_identical and remote_digest==digest_bytes(data))):
        state_write(remote_rev);clear_pending()
        log.info('TBM memory reconciled local_revision=%s cloud_revision=%s exact_payload=true',rev,remote_rev)
        return remote_rev,remote_digest
    log.error('TBM memory conflict local_revision=%s cloud_revision=%s',rev,remote_rev)
    raise Conflict('Локальная и облачная копии различаются; автоматическая перезапись запрещена')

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
        if STATE.exists() and pending_read():
            old=int(STATE.read_text());new,matched=reconcile(store,old,snapshot_bytes())
            if matched:check_db(DB);return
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

def recovery_enabled():
    return os.getenv('TBM_RECOVERY_ENABLED','false').lower()=='true'

def conflicted():
    return enabled() and _conflict

def archive_conflict(store=None,force=False):
    global _recovery_last_try,_recovery_digest,_recovery_result
    if not recovery_enabled():return 'Отдельный облачный архив выключен; используйте /backup export.'
    if not force and time.monotonic()-_recovery_last_try<300:return _recovery_result
    _recovery_last_try=time.monotonic()
    try:
        data=snapshot_bytes();digest=digest_bytes(data);rev=int(STATE.read_text())
        if digest==_recovery_digest:return _recovery_result
        if store is None:
            with SnapshotStore() as s:slot=s.write_recovery(rev,data)
        else:slot=store.write_recovery(rev,data)
        _recovery_digest=digest;_recovery_result=f'Отдельная зашифрованная копия сохранена: слот {slot}. Основной снимок не изменён.'
        log.info('TBM memory recovery saved slot=%s base_revision=%s',slot,rev)
    except Exception as e:
        _recovery_result='Отдельная копия не сохранена: '+type(e).__name__+'. Используйте /backup export.'
        log.warning('TBM memory recovery not saved kind=%s',type(e).__name__)
    return _recovery_result

def backup(store=None,force=False):
    global _last_digest,_last_result,_conflict
    if not enabled():return 'Облачная память выключена'
    with LOCK:
        if _conflict and not force:return 'Конфликт версий: основная запись остановлена. '+archive_conflict(store)
        try:
            if not STATE.exists():raise ValueError('Не выполнено восстановление при запуске')
            rev=int(STATE.read_text());data=snapshot_bytes();digest=digest_bytes(data)
            if not force and not pending_read() and digest==_last_digest:return _last_result
            def save(s):
                nonlocal rev
                # If an earlier PATCH may have committed, prove it before retrying.
                if pending_read() or _conflict:
                    was_conflict=_conflict
                    rev,matched=reconcile(s,rev,data,allow_identical=force)
                    if was_conflict and not matched:
                        # A remote revision moving backwards is never a reason to clear the guard.
                        raise Conflict('Конфликт требует ручной проверки')
                    if matched==digest:return rev
                pending_write(rev,digest)
                try:new=s.write(rev,data)
                except (Conflict,httpx.RequestError,httpx.HTTPStatusError,ValueError) as original:
                    # Even a timeout can follow successful server commit. Readback proves it.
                    try:new,matched=reconcile(s,rev,data,allow_identical=False)
                    except Conflict:raise
                    except Exception as readback:
                        if isinstance(original,Conflict):
                            log.warning('TBM memory CAS conflict; readback unavailable kind=%s',type(readback).__name__)
                            raise original from None
                        raise
                    if not matched:raise original
                state_write(new);clear_pending();return new
            if store is None:
                with SnapshotStore() as s:new_rev=save(s)
            else:new_rev=save(store)
            _conflict=False;_last_digest=digest;_last_result=f'Копия сохранена, версия {new_rev}, {time.strftime("%Y-%m-%d %H:%M:%S",time.gmtime())} UTC'
            log.info('TBM memory saved revision=%s bytes=%s',new_rev,len(data))
        except Conflict:
            _conflict=True;_last_result='Конфликт версий: копирование остановлено. '+archive_conflict(store,force=True);log.error('TBM memory conflict; local data preserved')
        except Exception as e:
            _last_result='Копия не сохранена: '+type(e).__name__;log.warning('TBM memory backup failed: %s',type(e).__name__)
        return _last_result

def backup_status(store=None):
    """Inspect revisions without changing either database."""
    with LOCK:
        if not enabled():return 'Облачная память выключена'
        try:
            local=int(STATE.read_text());data=snapshot_bytes()
            if store is None:
                with SnapshotStore() as s:remote,payload=s.read()
            else:remote,payload=store.read()
            same=digest_bytes(data)==digest_bytes(payload)
            return f'Локальная ревизия: {local}\nОблачная ревизия: {remote}\nБайты копий совпадают: {"да" if same else "нет"}\nБлокировка конфликта: {"да" if _conflict else "нет"}\nНезавершённая запись: {"да" if pending_read() else "нет"}\nПоследняя операция: {_last_result}\nОтдельный архив: {_recovery_result} (включён: {recovery_enabled()})\nРазличие байтов не означает потерю данных. Сравнение не изменяет ревизии.'
        except Exception as e:return 'Не удалось прочитать состояние: '+type(e).__name__

def encrypted_export():
    """Only a Fernet-encrypted snapshot; no plaintext or key leaves the process."""
    with LOCK:
        if not enabled():raise ValueError('Облачная память выключена')
        key=Fernet(os.getenv('TBM_MEMORY_KEY','').strip().encode())
        return key.encrypt(snapshot_bytes())

def backup_admin(uid):
    # Full DB may include other users. Only a designated administrator or a sole authorised user.
    allowed=[x for x in re.split(r'[,;\s]+',os.getenv('AUTHORIZED_USER','').strip()) if x]
    admin=os.getenv('TBM_BACKUP_ADMIN_ID','').strip()
    return str(uid) in allowed and (str(uid)==admin if admin else len(allowed)==1)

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

async def backup_job(context):
    result=await asyncio.to_thread(backup)
    if result.startswith(('Конфликт','Копия не сохранена')):log.warning('TBM snapshot not saved; check /backup status')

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
