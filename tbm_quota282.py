"""Local daily counters in the existing encrypted-snapshot SQLite database.
Not an authoritative provider balance; unsnapshotted writes may be lost on redeploy.
"""
from contextlib import closing
from pathlib import Path
import sqlite3

class DailyStore:
    def __init__(self,path=None):self.path=Path(path) if path is not None else None
    def connect(self):
        if self.path is None:
            from tbm_memory import DB
            path=DB
        else:path=self.path
        # Never create a competing empty application database before memory restore.
        if not path.exists():raise RuntimeError('quota database not ready')
        c=sqlite3.connect(path,timeout=1)
        try:
            c.execute('CREATE TABLE IF NOT EXISTS tbm_provider_usage (day TEXT NOT NULL, route TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, ok INTEGER NOT NULL DEFAULT 0, fail INTEGER NOT NULL DEFAULT 0, tokens INTEGER NOT NULL DEFAULT 0, units INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day,route))')
            if 'units' not in {r[1] for r in c.execute('PRAGMA table_info(tbm_provider_usage)')}:c.execute('ALTER TABLE tbm_provider_usage ADD COLUMN units INTEGER NOT NULL DEFAULT 0')
            c.commit();return c
        except BaseException:c.close();raise
    def load(self,day):
        with closing(self.connect()) as c:
            return {r[0]:dict(attempts=r[1],ok=r[2],fail=r[3],tokens=r[4],units=r[5]) for r in c.execute('SELECT route,attempts,ok,fail,tokens,units FROM tbm_provider_usage WHERE day=?',(str(day),))}
    def reserve(self,day,route,limit,units=0,unit_limit=0):
        with closing(self.connect()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            c.execute('DELETE FROM tbm_provider_usage WHERE day < date(?,\'-30 day\')',(str(day),))
            c.execute('INSERT OR IGNORE INTO tbm_provider_usage(day,route) VALUES (?,?)',(str(day),route))
            n,u=c.execute('SELECT attempts,units FROM tbm_provider_usage WHERE day=? AND route=?',(str(day),route)).fetchone()
            if (limit and n>=limit) or (unit_limit and u+units>unit_limit):return None
            c.execute('UPDATE tbm_provider_usage SET attempts=attempts+1,units=units+? WHERE day=? AND route=?',(units,str(day),route))
            return n+1,u+units
    def outcome(self,day,route,ok,tokens,units_delta=0):
        with closing(self.connect()) as c,c:
            c.execute('INSERT OR IGNORE INTO tbm_provider_usage(day,route) VALUES (?,?)',(str(day),route))
            c.execute('UPDATE tbm_provider_usage SET ok=ok+?, fail=fail+?, tokens=tokens+?, units=max(0,units+?) WHERE day=? AND route=?',(int(ok),int(not ok),max(0,tokens),units_delta,str(day),route))
