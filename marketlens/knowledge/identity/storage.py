"""Exclusive synthetic/isolated experiment DB creation; append-only events."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from marketlens.database.paths import LEGACY_IDENTITY_ROOT, mvp_root

# Preserve the existing database boundary independently of the source location.
ROOT=LEGACY_IDENTITY_ROOT
APP_ID=0x4D4C4B31
EXPERIMENT_APP_ID=0x4D4C4B32
EXPERIMENT_ROOT=ROOT/'runs'


def canonical(v):return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
def digest(v):return hashlib.sha256(canonical(v).encode()).hexdigest()


DDL='''
CREATE TABLE entities(id TEXT PRIMARY KEY, entity_key TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('brand','family','product')),parent_id TEXT REFERENCES entities(id),
 category TEXT,model TEXT,generation TEXT,variant TEXT,evidence TEXT NOT NULL);
CREATE TABLE aliases(id TEXT PRIMARY KEY, alias_key TEXT NOT NULL UNIQUE, surface TEXT NOT NULL,normalized TEXT NOT NULL,
 entity_id TEXT NOT NULL REFERENCES entities(id),brand_scope TEXT REFERENCES entities(id),category_scope TEXT,evidence TEXT NOT NULL,rule_version TEXT NOT NULL);
CREATE INDEX aliases_lookup ON aliases(normalized,category_scope,brand_scope);
CREATE TABLE mentions(id TEXT PRIMARY KEY,namespace TEXT NOT NULL CHECK(namespace LIKE 'synthetic:%'),origin_ref TEXT NOT NULL,
 source_id TEXT NOT NULL,surface TEXT NOT NULL,source_text TEXT NOT NULL,constraints_json TEXT NOT NULL CHECK(json_valid(constraints_json)),
 UNIQUE(namespace,origin_ref));
CREATE INDEX mention_source ON mentions(namespace,source_id);
CREATE TABLE claim_refs(id TEXT PRIMARY KEY,namespace TEXT NOT NULL CHECK(namespace LIKE 'synthetic:%'),origin_ref TEXT NOT NULL,
 source_id TEXT NOT NULL,content_sha256 TEXT NOT NULL CHECK(length(content_sha256)=64),UNIQUE(namespace,origin_ref));
CREATE TABLE targets(mention_id TEXT NOT NULL REFERENCES mentions(id),claim_id TEXT NOT NULL REFERENCES claim_refs(id),
 role TEXT NOT NULL CHECK(role IN ('subject','object','from','to','referent')),PRIMARY KEY(mention_id,claim_id,role));
CREATE TABLE pi_products(id TEXT PRIMARY KEY,identity TEXT NOT NULL UNIQUE);
CREATE TABLE legacy_links(legacy_id TEXT PRIMARY KEY REFERENCES pi_products(id),entity_id TEXT NOT NULL REFERENCES entities(id));
CREATE TABLE plans(id TEXT PRIMARY KEY,operation_key TEXT NOT NULL UNIQUE,knowledge_hash TEXT NOT NULL,plan_json TEXT NOT NULL CHECK(json_valid(plan_json)));
CREATE TABLE events(id INTEGER PRIMARY KEY,operation_key TEXT NOT NULL UNIQUE,payload_sha256 TEXT NOT NULL,
 kind TEXT NOT NULL,entity_id TEXT REFERENCES entities(id),alias_id TEXT REFERENCES aliases(id),plan_id TEXT REFERENCES plans(id),
 status TEXT NOT NULL,payload TEXT NOT NULL CHECK(json_valid(payload)),created TEXT NOT NULL,
 CHECK((kind='entity' AND status IN ('candidate','confirmed','deprecated') AND entity_id IS NOT NULL AND alias_id IS NULL AND plan_id IS NULL)
 OR (kind='alias' AND status IN ('candidate','confirmed','rejected','revoked') AND alias_id IS NOT NULL AND entity_id IS NULL AND plan_id IS NULL)
 OR (kind='resolve' AND status='applied' AND entity_id IS NULL AND alias_id IS NULL AND plan_id IS NULL)
 OR (kind='rematch' AND status IN ('applied','reverted') AND plan_id IS NOT NULL AND entity_id IS NULL AND alias_id IS NULL)));
CREATE INDEX events_entity ON events(entity_id,id);
CREATE INDEX events_alias ON events(alias_id,id);
CREATE TABLE resolutions(id INTEGER PRIMARY KEY,mention_id TEXT NOT NULL REFERENCES mentions(id),entity_id TEXT REFERENCES entities(id),
 status TEXT NOT NULL CHECK(status IN ('confirmed','candidate','ambiguous','unresolved')),reason TEXT NOT NULL,
 knowledge_hash TEXT NOT NULL,evidence TEXT NOT NULL CHECK(json_valid(evidence)),event_id INTEGER NOT NULL REFERENCES events(id),
 supersedes INTEGER REFERENCES resolutions(id),UNIQUE(event_id,mention_id));
CREATE INDEX resolutions_mention ON resolutions(mention_id,id DESC);
'''


def create(path,*,synthetic=False):
    path=Path(path).resolve()
    if not synthetic:raise ValueError('explicit_synthetic_flag_required')
    if ROOT not in path.parents and Path(tempfile.gettempdir()).resolve() not in path.parents:raise ValueError('synthetic_path_outside_experiment_or_temp')
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('xb'):pass
    with sqlite3.connect(path) as c:
        c.execute('PRAGMA foreign_keys=ON');c.executescript('BEGIN IMMEDIATE;\n'+DDL)
        names=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for name in names:
            for op in ['UPDATE','DELETE']:
                c.execute(f"CREATE TRIGGER {name}_{op.lower()} BEFORE {op} ON {name} BEGIN SELECT RAISE(ABORT,'append_only'); END")
        c.execute(f'PRAGMA application_id={APP_ID}');c.execute('PRAGMA user_version=1')
    return path


def create_experiment(path,*,provenance):
    """New, explicitly marked real-source experiment; never migrate an old DB."""
    path=Path(path).resolve()
    if EXPERIMENT_ROOT.resolve() not in path.parents and mvp_root() not in path.parents:raise ValueError('experiment_path_outside_isolated_runs')
    if not isinstance(provenance,dict) or not provenance.get('input_sha256') or not provenance.get('run_id'):raise ValueError('experiment_provenance_required')
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('xb'):pass
    schema=DDL.replace("namespace LIKE 'synthetic:%'", "namespace LIKE 'experiment:%'")
    with sqlite3.connect(path) as c:
        c.execute('PRAGMA foreign_keys=ON')
        c.executescript('BEGIN IMMEDIATE;\n'+schema+EXPERIMENT_DDL)
        c.execute('INSERT INTO experiment_metadata VALUES(?,?)',('experiment',canonical(provenance)))
        for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            for op in ('UPDATE','DELETE'):
                c.execute(f"CREATE TRIGGER {name}_{op.lower()} BEFORE {op} ON {name} BEGIN SELECT RAISE(ABORT,'append_only'); END")
        c.execute(f'PRAGMA application_id={EXPERIMENT_APP_ID}');c.execute('PRAGMA user_version=2')
    return path


EXPERIMENT_DDL='''
CREATE TABLE experiment_metadata(mode TEXT PRIMARY KEY CHECK(mode='experiment'),provenance_json TEXT NOT NULL CHECK(json_valid(provenance_json)));
CREATE TABLE experiment_sources(namespace TEXT NOT NULL,source_id TEXT NOT NULL,parent_source_id TEXT,
 source_type TEXT NOT NULL,text_sha256 TEXT NOT NULL,author_role TEXT,locator_json TEXT NOT NULL CHECK(json_valid(locator_json)),
 PRIMARY KEY(namespace,source_id));
CREATE TABLE experiment_records(namespace TEXT NOT NULL,origin_ref TEXT NOT NULL,record_type TEXT NOT NULL,
 source_id TEXT,record_sha256 TEXT NOT NULL,locator_json TEXT NOT NULL CHECK(json_valid(locator_json)),
 validation_status TEXT NOT NULL,errors_json TEXT NOT NULL CHECK(json_valid(errors_json)),metadata_json TEXT NOT NULL CHECK(json_valid(metadata_json)),
 PRIMARY KEY(namespace,origin_ref));
CREATE TABLE experiment_targets(namespace TEXT NOT NULL,claim_ref TEXT NOT NULL,target_index INTEGER NOT NULL,
 mention_id TEXT REFERENCES mentions(id),role TEXT NOT NULL,linkage TEXT NOT NULL,anchor_source_id TEXT,status TEXT NOT NULL,reason TEXT NOT NULL,
 evidence_json TEXT NOT NULL CHECK(json_valid(evidence_json)),PRIMARY KEY(namespace,claim_ref,target_index),
 FOREIGN KEY(namespace,claim_ref) REFERENCES experiment_records(namespace,origin_ref));
'''


def database_mode(c):
    marker=c.execute('PRAGMA application_id').fetchone()[0]
    version=c.execute('PRAGMA user_version').fetchone()[0]
    if marker==APP_ID and version==1:return 'synthetic'
    if marker==EXPERIMENT_APP_ID and version==2:
        row=c.execute('SELECT mode FROM experiment_metadata').fetchone()
        if row and row[0]=='experiment':return 'experiment'
    raise ValueError('not_synthetic_kb_database_or_marked_experiment')


@contextmanager
def connection(path,write=False):
    path=Path(path).resolve()
    legacy_or_temp = ROOT in path.parents or Path(tempfile.gettempdir()).resolve() in path.parents
    if not legacy_or_temp and mvp_root() not in path.parents:raise ValueError('isolated_database_required')
    c=sqlite3.connect(path.as_uri()+('?mode=rw' if write else '?mode=ro'),uri=True,timeout=10)
    c.row_factory=sqlite3.Row
    try:
        c.execute('PRAGMA foreign_keys=ON');c.execute('PRAGMA recursive_triggers=ON')
        mode=database_mode(c)
        if mode=='experiment' and EXPERIMENT_ROOT.resolve() not in path.parents and mvp_root() not in path.parents:raise ValueError('experiment_path_outside_isolated_runs')
        if mode=='synthetic' and not legacy_or_temp:raise ValueError('isolated_database_required')
        if not write:c.execute('PRAGMA query_only=ON')
        c.execute('BEGIN IMMEDIATE' if write else 'BEGIN');yield c;c.commit()
    except BaseException:c.rollback();raise
    finally:c.close()
