"""Durable intent-before-submit journal. Unknown submissions never blindly repeat."""
from __future__ import annotations
import hashlib, json, sqlite3, time
from pathlib import Path

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

class Journal:
    def __init__(self,path,scope=None):
        self.db=sqlite3.connect(path,timeout=10)
        self.scope=scope
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS jobs (entity TEXT, attempt INTEGER, kind TEXT, state TEXT, token TEXT UNIQUE, input_hash TEXT, external_id TEXT, output TEXT, error TEXT, updated REAL, PRIMARY KEY(entity,attempt,kind))')
        self.db.commit()
    def intent(self,entity,attempt,kind,payload):
        identity=[entity,attempt,kind,digest(payload)]
        token=digest([self.scope,*identity] if self.scope else identity)
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?)',
                (entity,attempt,kind,'intent',token,digest(payload),None,None,None,time.time()))
        row=self.get(entity,attempt,kind)
        if row['input_hash']!=digest(payload): raise ValueError('Изменённый вход требует новой версии/попытки')
        return row
    def get(self,entity,attempt,kind):
        r=self.db.execute('SELECT * FROM jobs WHERE entity=? AND attempt=? AND kind=?',(entity,attempt,kind)).fetchone()
        return dict(r) if r else None
    def update(self,entity,attempt,kind,**values):
        if set(values)-{'state','external_id','output','error'}: raise ValueError('Недопустимое поле')
        values['updated']=time.time()
        with self.db:
            self.db.execute('UPDATE jobs SET '+','.join(k+'=?' for k in values)+' WHERE entity=? AND attempt=? AND kind=?',[*values.values(),entity,attempt,kind])
    def rows(self): return [dict(r) for r in self.db.execute('SELECT * FROM jobs ORDER BY updated')]

def choose_reference(reference, scores):
    if reference.exact_text: return 'imagegen:exact_text'
    if len(scores)>=2 and all(x<=7 for x in scores[-2:]): return 'imagegen:two_failed_local_files'
    return 'local'

def video_decision(scores):
    if not scores: return 'generate'
    if scores[-1]>7: return 'accept'
    return 'retry' if len(scores)==1 else 'needs_review_no_third_take'

def contained(root,relative):
    result=(Path(root)/relative).resolve()
    if not result.is_relative_to(Path(root).resolve()): raise ValueError('Путь вне проекта')
    return result
