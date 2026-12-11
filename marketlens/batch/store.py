"""Independent task ledger. Never opens the research/annotation databases for writing."""
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import sqlite3
import uuid
from datetime import datetime, timezone

PROJECT = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = PROJECT/'experiments/product_identity_kb/runs/foundation_batch_v1'
MVP_ROOT = PROJECT/'experiments/product_identity_kb/runs/formal_mvp'


def mvp_root():
    return Path(os.environ.get('MARKETLENS_MVP_BATCH_ROOT', MVP_ROOT)).resolve()


def now(): return datetime.now(timezone.utc).isoformat()


def dump(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf8')
    os.replace(temporary, path)


def read(path): return json.loads(Path(path).read_text(encoding='utf8'))


class Store:
    def __init__(self, root=DEFAULT_ROOT):
        self.root = Path(root).resolve(); self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root/'tasks.db'
        with self.db() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, manifest TEXT NOT NULL,
              config TEXT NOT NULL, status TEXT NOT NULL, pause INTEGER NOT NULL DEFAULT 0,
              owner TEXT, pid INTEGER, started TEXT, updated TEXT NOT NULL, error TEXT);
            CREATE TABLE IF NOT EXISTS jobs(run_id TEXT REFERENCES runs(id), post_id TEXT,
              snapshot_id INTEGER NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
              error TEXT, result TEXT, PRIMARY KEY(run_id,post_id));
            CREATE TABLE IF NOT EXISTS calls(id TEXT PRIMARY KEY, run_id TEXT REFERENCES runs(id),
              post_id TEXT, stage TEXT NOT NULL, state TEXT NOT NULL,
              reserved REAL NOT NULL, cost REAL, input_tokens INTEGER, output_tokens INTEGER,
              usage_estimated INTEGER NOT NULL DEFAULT 0, response TEXT, error TEXT, created TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS calls_run ON calls(run_id,state);
            CREATE TABLE IF NOT EXISTS approvals(run_id TEXT PRIMARY KEY REFERENCES runs(id),
              fingerprint TEXT NOT NULL, ceiling REAL NOT NULL, actor TEXT NOT NULL, created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS budget_accounts(id TEXT PRIMARY KEY,ceiling REAL NOT NULL,actor TEXT NOT NULL,created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,run_id TEXT REFERENCES runs(id),
              action TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL);
            ''')

    @contextmanager
    def db(self):
        c=sqlite3.connect(self.path, timeout=30); c.row_factory=sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON'); c.execute('PRAGMA busy_timeout=30000')
        try:
            c.execute('BEGIN IMMEDIATE'); yield c; c.commit()
        except BaseException:
            c.rollback(); raise
        finally: c.close()

    def event(self,c,rid,action,payload=None):
        c.execute('INSERT INTO events(run_id,action,payload,created) VALUES(?,?,?,?)',
                  (rid,action,json.dumps(payload or {},ensure_ascii=False),now()))

    def run(self,rid):
        with self.db() as c:
            row=c.execute('SELECT * FROM runs WHERE id=?',(rid,)).fetchone()
        if not row: raise ValueError('run_not_found')
        return dict(row)

    def jobs(self,rid):
        with self.db() as c: return [dict(r) for r in c.execute('SELECT * FROM jobs WHERE run_id=? ORDER BY rowid',(rid,))]

    def counts(self,rid):
        with self.db() as c:
            states={r[0]:r[1] for r in c.execute('SELECT state,count(*) FROM jobs WHERE run_id=? GROUP BY state',(rid,))}
            calls=[dict(r) for r in c.execute('SELECT * FROM calls WHERE run_id=?',(rid,))]
        return dict(states=states,calls_by_stage={stage:sum(r['stage']==stage for r in calls) for stage in ('extraction','identity')},
            input_tokens=sum(r['input_tokens'] or 0 for r in calls),output_tokens=sum(r['output_tokens'] or 0 for r in calls),
            estimated_list_cost_cny=sum(r['cost'] if r['cost'] is not None else r['reserved'] for r in calls),
            uncertain_calls=sum(r['state']=='started' for r in calls),usage_estimated_calls=sum(r['usage_estimated'] for r in calls))

    def control(self,rid,action):
        with self.db() as c:
            run=c.execute('SELECT * FROM runs WHERE id=?',(rid,)).fetchone()
            if not run:raise ValueError('run_not_found')
            if action=='pause':c.execute('UPDATE runs SET pause=1,updated=? WHERE id=?',(now(),rid))
            elif action=='resume':c.execute("UPDATE runs SET pause=0,status=CASE WHEN owner IS NULL THEN 'ready' ELSE status END,updated=? WHERE id=?",(now(),rid))
            elif action=='retry':
                if run['owner']:raise ValueError('worker_still_active')
                if c.execute("SELECT 1 FROM jobs WHERE run_id=? AND state='failed_uncertain'",(rid,)).fetchone():raise ValueError('select_uncertain_posts_and_acknowledge_duplicate_cost')
                c.execute("UPDATE jobs SET state='pending',error=NULL WHERE run_id=? AND state IN ('failed','retryable')",(rid,))
                c.execute("UPDATE runs SET status='ready',pause=0 WHERE id=?",(rid,))
            else:raise ValueError('unknown_action')
            self.event(c,rid,action)

    def retry_selected(self,rid,post_ids,*,accept_unknown_cost=False):
        ids=list(dict.fromkeys(post_ids))
        if not ids:raise ValueError('select_failed_posts')
        with self.db() as c:
            run=c.execute('SELECT * FROM runs WHERE id=?',(rid,)).fetchone()
            if run['owner']:raise ValueError('worker_still_active')
            for pid in ids:
                job=c.execute('SELECT * FROM jobs WHERE run_id=? AND post_id=?',(rid,pid)).fetchone()
                if not job or job['state'] not in ('failed','failed_uncertain','retryable'):raise ValueError('only_failed_posts_can_be_retried')
                uncertain=c.execute("SELECT 1 FROM calls WHERE run_id=? AND post_id=? AND state='started'",(rid,pid)).fetchone()
                if uncertain and not accept_unknown_cost:raise ValueError('duplicate_cost_acknowledgment_required')
                self.event(c,rid,'post_retry_authorized',dict(post_id=pid,retry_token=uuid.uuid4().hex,unknown_cost_accepted=bool(uncertain)))
                c.execute("UPDATE jobs SET state='pending',error=NULL WHERE run_id=? AND post_id=?",(rid,pid))
            c.execute("UPDATE runs SET status='ready',pause=0,error=NULL WHERE id=?",(rid,))

    def approve(self,rid,ceiling,actor):
        run=self.run(rid); cfg=json.loads(run['config']); manifest=read(run['manifest'])
        if not isinstance(ceiling,(float,int)) or not math.isfinite(ceiling) or not actor.strip() or ceiling<=0 or ceiling!=cfg['budget_cny']:raise ValueError('explicit_matching_budget_required')
        with self.db() as c:
            c.execute('INSERT OR REPLACE INTO approvals VALUES(?,?,?,?,?)',(rid,manifest['fingerprint'],ceiling,actor,now()))
            c.execute('INSERT OR REPLACE INTO budget_accounts VALUES(?,?,?,?)',(cfg['budget_scope'],ceiling,actor,now()))
            self.event(c,rid,'budget_approved',dict(ceiling=ceiling,actor=actor))

    def acquire(self,rid):
        token=uuid.uuid4().hex
        with self.db() as c:
            run=c.execute('SELECT * FROM runs WHERE id=?',(rid,)).fetchone()
            if not run:raise ValueError('run_not_found')
            if run['owner']:
                if process_alive(run['pid']):raise ValueError('worker_already_running')
                # Paid requests with uncertain outcome stay started: never automatically resubmit.
                c.execute("UPDATE jobs SET state='pending',error='worker_interrupted' WHERE run_id=? AND state='running'",(rid,))
                self.event(c,rid,'recovered_dead_worker',dict(pid=run['pid']))
            c.execute("UPDATE runs SET owner=?,pid=?,status='running',started=?,updated=? WHERE id=?",(token,os.getpid(),now(),now(),rid))
        return token

    def release(self,rid,token,status,error=None):
        with self.db() as c:
            c.execute('UPDATE runs SET owner=NULL,pid=NULL,status=?,updated=?,error=? WHERE id=? AND owner=?',(status,now(),error,rid,token))


def process_alive(pid):
    if not pid:return False
    if os.name=='nt':
        import ctypes
        kernel=ctypes.windll.kernel32
        handle=kernel.OpenProcess(0x1000,False,int(pid))
        if not handle:return False
        code=ctypes.c_ulong();ok=kernel.GetExitCodeProcess(handle,ctypes.byref(code));kernel.CloseHandle(handle)
        return bool(ok and code.value==259)
    try:os.kill(pid,0);return True
    except ProcessLookupError:return False
    except PermissionError:return True
