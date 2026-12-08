"""Bounded durable job evidence, shared by host and generic Python slave."""
import json
import os
from pathlib import Path
import sqlite3
import threading
import time

TERMINAL=frozenset({'completed','failed','cancelled','rejected'})


class TaskRecords:
    def __init__(self,path=':memory:'):
        if path!=':memory:': Path(path).parent.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock()
        self.db=sqlite3.connect(str(path),check_same_thread=False)
        if path!=':memory:' and os.name!='nt': os.chmod(path,0o600)
        self.db.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
        self.db.commit()
        for row in self.list():
            if row['state'] in ('running','submitted'):
                self.update(row['task_id'],state='unknown_after_restart',may_still_be_running=True)

    def get(self,task_id):
        with self.lock:
            row=self.db.execute('SELECT body FROM jobs WHERE id=?',(task_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def list(self):
        with self.lock: return [json.loads(row[0]) for row in self.db.execute('SELECT body FROM jobs')]

    def begin(self,task_id,fingerprint,target=''):
        with self.lock:
            old=self.get(task_id)
            if old:
                if old['fingerprint']!=fingerprint or old.get('target','')!=target: raise ValueError('task_id conflicts with a different request')
                return False
            rows=self.list()
            for row in sorted(rows,key=lambda r:r['updated_at']):
                if len(rows)<512: break
                if row['state'] in TERMINAL:
                    self.db.execute('DELETE FROM jobs WHERE id=?',(row['task_id'],));rows.remove(row)
            if len(rows)>=512: raise ValueError('Task history capacity reached')
            now=time.time()
            self._save({'task_id':task_id,'fingerprint':fingerprint,'target':target,'state':'submitted',
                'created_at':now,'updated_at':now,'stdout':'','stderr':'','stdout_total':0,'stderr_total':0,
                'exit_code':None,'may_still_be_running':True})
            return True

    def _save(self,row):
        self.db.execute('INSERT OR REPLACE INTO jobs VALUES (?,?)',
                        (row['task_id'],json.dumps(row,ensure_ascii=False)))
        self.db.commit()

    def update(self,task_id,**fields):
        with self.lock:
            row=self.get(task_id)
            if not row:return
            row.update(fields,updated_at=time.time())
            if row['state'] in TERMINAL:row['may_still_be_running']=False
            self._save(row)

    def append(self,task_id,stream,text):
        if stream not in ('stdout','stderr') or not isinstance(text,str):return
        with self.lock:
            row=self.get(task_id)
            if not row:return
            row[stream]=(row[stream]+text)[-131072:]
            row[stream+'_total']+=len(text);row['updated_at']=time.time();self._save(row)

    def snapshot(self,task_id,limit=4000):
        if type(limit) is not int or not 1<=limit<=4000:raise ValueError('output_limit must be 1..4000')
        row=self.get(task_id)
        if not row:return {'ok':False,'code':'UNKNOWN_TASK','error':'Task record not found'}
        row.pop('fingerprint',None)
        for stream in ('stdout','stderr'):
            row[stream]=row[stream][-limit:]
            row[stream+'_start']=row[stream+'_total']-len(row[stream])
        row['output_truncated']=any(row[s+'_start']>0 for s in ('stdout','stderr'))
        row['ok']=True
        return row

    def close(self):
        with self.lock:self.db.close()
