"""Independent human annotation storage. No research database is opened here.

All writers must use connect(): foreign keys, recursive triggers and validation
functions are required. Unregistered SQLite connections fail closed on protected
writes. This guards application SQL, not an administrator dropping triggers.
"""
from contextlib import contextmanager
from datetime import datetime
from functools import lru_cache
import hashlib
import json
import re
from pathlib import Path
import sqlite3
from . import search_labels as search

LABEL_SCHEMAS = ('stage_a_v1', 'stage_a_v2', search.SCHEMA)

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def parse(raw):
    def pairs(values):
        d = {}
        for k, v in values:
            if k in d: raise ValueError('duplicate_key')
            d[k] = v
        return d
    return json.loads(raw, object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid_number')))


def valid_labels(kind, status, reason, raw, note):
    try:
        data = parse(raw)
        if set(data) != {'schema_version','answers'} or data['schema_version'] not in LABEL_SCHEMAS: return 0
        answers = data['answers']
        if type(answers) is not dict: return 0
        if data['schema_version']==search.SCHEMA:return int(search.valid(kind,status,reason,answers,note))
        if status == 'not_assessable':
            return int(answers == {} and reason in ('missing_text','blank_text','unable_to_assess') and
                       (reason != 'unable_to_assess' or isinstance(note,str) and bool(note.strip())))
        if status != 'assessed' or reason is not None: return 0
        if kind == 'title':
            return int(set(answers)=={'category','ambiguous'} and type(answers['ambiguous']) is bool and
                       answers['category'] in ('review_test','experience','recommendation','warning','comparison',
                       'collection','repurchase','purchase','question','other'))
        fields = {'brand_count','has_evaluation'} | ({'text_sufficient'} if kind=='body' else set())
        if kind == 'comment' and data['schema_version'] == 'stage_a_v2': fields.add('low_information')
        return int(kind in ('body','comment') and set(answers)==fields and
                   answers['brand_count'] in ('zero','one_to_three','four_plus') and
                   all(type(answers[k]) is bool for k in fields-{'brand_count'}))
    except (ValueError, TypeError, KeyError): return 0


def valid_scope(raw):
    try:
        s = parse(raw)
        if set(s) != {'schema_version','posts'} or s['schema_version']!='annotation_scope_v1': return 0
        if type(s['posts']) is not list or canonical(s)!=raw: return 0
        ids = set()
        obs = set()
        for seq,p in enumerate(s['posts'],1):
            if set(p)!={'post_id','snapshot_id','post_sequence_no','observation_ids'}: return 0
            if any(type(p[k]) is not int or p[k]<=0 for k in ('post_id','snapshot_id','post_sequence_no')): return 0
            if p['post_id'] in ids or p['post_sequence_no']!=seq: return 0
            ids.add(p['post_id'])
            values=p['observation_ids']
            if type(values) is not list or any(type(v) is not int or v<=0 for v in values): return 0
            if values!=sorted(set(values)) or obs.intersection(values): return 0
            obs.update(values)
        return 1
    except (ValueError, TypeError, KeyError): return 0


def valid_time(value):
    try:
        return int(isinstance(value,str) and
                   datetime.strptime(value,'%Y-%m-%dT%H:%M:%S.%fZ').isoformat(timespec='milliseconds')+'Z'==value)
    except (ValueError,TypeError): return 0


# This exact set is compared in both directions at locking. Sequence values are
# part of the comparison; counts alone cannot establish scope completeness.
EXPECTED = """
SELECT json_extract(p.value,'$.post_id') post_id,
 json_extract(p.value,'$.snapshot_id') snapshot_id, 'title' item_type, NULL observation_id,
 json_extract(p.value,'$.post_sequence_no') post_sequence_no, 1 item_sequence_no
FROM annotation_versions v,json_each(v.scope_metadata_json,'$.posts') p WHERE v.version_id=NEW.version_id
UNION ALL
SELECT json_extract(p.value,'$.post_id'),json_extract(p.value,'$.snapshot_id'),'body',NULL,
 json_extract(p.value,'$.post_sequence_no'),2
FROM annotation_versions v,json_each(v.scope_metadata_json,'$.posts') p WHERE v.version_id=NEW.version_id
UNION ALL
SELECT json_extract(p.value,'$.post_id'),json_extract(p.value,'$.snapshot_id'),'comment',o.value,
 json_extract(p.value,'$.post_sequence_no'),CAST(o.key AS INTEGER)+3
FROM annotation_versions v,json_each(v.scope_metadata_json,'$.posts') p,
 json_each(p.value,'$.observation_ids') o WHERE v.version_id=NEW.version_id
 AND (SELECT labels_schema_version FROM annotation_projects WHERE project_id=v.project_id)!='stage_a_search_v1'
UNION ALL
SELECT json_extract(p.value,'$.post_id'),json_extract(p.value,'$.snapshot_id'),'comments_section',NULL,
 json_extract(p.value,'$.post_sequence_no'),3
FROM annotation_versions v,json_each(v.scope_metadata_json,'$.posts') p WHERE v.version_id=NEW.version_id
 AND (SELECT labels_schema_version FROM annotation_projects WHERE project_id=v.project_id)='stage_a_search_v1'
"""
ACTUAL = 'SELECT post_id,snapshot_id,item_type,observation_id,post_sequence_no,item_sequence_no FROM annotation_items WHERE version_id=NEW.version_id'

DDL = """
CREATE TABLE annotation_projects(
 project_id INTEGER PRIMARY KEY, project_key TEXT NOT NULL UNIQUE, project_name TEXT NOT NULL,
 research_project_id INTEGER NOT NULL CHECK(research_project_id>0), dataset_id INTEGER NOT NULL CHECK(dataset_id>0),
 dataset_name TEXT NOT NULL,dataset_version TEXT NOT NULL,source_run_id INTEGER NOT NULL CHECK(source_run_id>0),
 manifest_sha256 TEXT NOT NULL CHECK(length(manifest_sha256)=64 AND manifest_sha256 NOT GLOB '*[^0-9a-f]*'),
 source_database_path TEXT NOT NULL,source_data_dir TEXT NOT NULL,manifest_dir TEXT NOT NULL,
 screening_batch_key TEXT NOT NULL,screening_metadata_json TEXT NOT NULL CHECK(json_valid(screening_metadata_json)),
 stage TEXT NOT NULL CHECK(stage='A'),guidelines_version TEXT NOT NULL,
 labels_schema_version TEXT NOT NULL CHECK(labels_schema_version IN ('stage_a_v1','stage_a_v2','stage_a_search_v1')),
 selected_version_id INTEGER,created_at TEXT NOT NULL,
 FOREIGN KEY(project_id,selected_version_id) REFERENCES annotation_versions(project_id,version_id));
CREATE TABLE annotation_versions(
 version_id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES annotation_projects(project_id),
 version_no INTEGER NOT NULL CHECK(typeof(version_no)='integer' AND version_no>=1),
 source_version_id INTEGER,status TEXT NOT NULL CHECK(status IN ('editing','locked')),
 edit_revision INTEGER NOT NULL DEFAULT 0 CHECK(typeof(edit_revision)='integer' AND edit_revision>=0),
 created_at TEXT NOT NULL,locked_at TEXT,content_sha256 TEXT,
 scope_metadata_json TEXT NOT NULL CHECK(annotation_scope_valid(scope_metadata_json)=1),
 UNIQUE(project_id,version_no),UNIQUE(project_id,version_id),
 FOREIGN KEY(project_id,source_version_id) REFERENCES annotation_versions(project_id,version_id),
 CHECK((version_no=1 AND source_version_id IS NULL) OR (version_no>1 AND source_version_id IS NOT NULL)),
 CHECK((status='editing' AND locked_at IS NULL AND content_sha256 IS NULL) OR
 (status='locked' AND locked_at IS NOT NULL AND content_sha256 IS NOT NULL AND length(content_sha256)=64
 AND content_sha256 NOT GLOB '*[^0-9a-f]*')));
CREATE TABLE annotation_items(
 item_id INTEGER PRIMARY KEY,version_id INTEGER NOT NULL REFERENCES annotation_versions(version_id),
 post_id INTEGER NOT NULL CHECK(typeof(post_id)='integer' AND post_id>0),
 snapshot_id INTEGER NOT NULL CHECK(typeof(snapshot_id)='integer' AND snapshot_id>0),
 item_type TEXT NOT NULL CHECK(item_type IN ('title','body','comment','comments_section')),observation_id INTEGER,
 post_sequence_no INTEGER NOT NULL CHECK(typeof(post_sequence_no)='integer' AND post_sequence_no>0),
 item_sequence_no INTEGER NOT NULL CHECK(typeof(item_sequence_no)='integer' AND item_sequence_no>0),
 CHECK((item_type IN ('title','body','comments_section') AND observation_id IS NULL) OR
 (item_type='comment' AND observation_id IS NOT NULL AND typeof(observation_id)='integer' AND observation_id>0)),
 UNIQUE(version_id,post_id,item_sequence_no));
CREATE UNIQUE INDEX annotation_text_unique ON annotation_items(version_id,post_id,item_type) WHERE item_type!='comment';
CREATE UNIQUE INDEX annotation_comment_unique ON annotation_items(version_id,observation_id) WHERE item_type='comment';
CREATE INDEX annotation_page ON annotation_items(version_id,post_id);
CREATE TABLE annotation_records(
 record_id INTEGER PRIMARY KEY,item_id INTEGER NOT NULL UNIQUE REFERENCES annotation_items(item_id),
 annotator_id TEXT NOT NULL CHECK(length(trim(annotator_id))>0),
 assessment_status TEXT NOT NULL CHECK(assessment_status IN ('assessed','not_assessable')),reason_code TEXT,
 labels_json TEXT NOT NULL CHECK(json_valid(labels_json)),note TEXT,submitted_at TEXT NOT NULL,updated_at TEXT NOT NULL,
 CHECK((assessment_status='assessed' AND reason_code IS NULL) OR
 (assessment_status='not_assessable' AND reason_code IS NOT NULL AND
 reason_code IN ('missing_text','blank_text','unable_to_assess'))));
CREATE TRIGGER project_insert BEFORE INSERT ON annotation_projects BEGIN
 SELECT RAISE(ABORT,'project_conflict') WHERE EXISTS(SELECT 1 FROM annotation_projects WHERE project_id=NEW.project_id OR project_key=NEW.project_key);
 SELECT RAISE(ABORT,'selected_version_invalid') WHERE NEW.selected_version_id IS NOT NULL;
END;
CREATE TRIGGER version_insert BEFORE INSERT ON annotation_versions BEGIN
 SELECT RAISE(ABORT,'version_conflict') WHERE EXISTS(SELECT 1 FROM annotation_versions WHERE version_id=NEW.version_id OR (project_id=NEW.project_id AND version_no=NEW.version_no));
 SELECT RAISE(ABORT,'version_must_start_editing') WHERE NEW.status!='editing';
 SELECT RAISE(ABORT,'source_version_invalid') WHERE NEW.source_version_id IS NOT NULL AND NOT EXISTS(
 SELECT 1 FROM annotation_versions WHERE version_id=NEW.source_version_id AND project_id=NEW.project_id AND status IN ('editing','locked') AND version_no<NEW.version_no);
END;
CREATE TRIGGER version_update BEFORE UPDATE ON annotation_versions BEGIN
 SELECT RAISE(ABORT,'version_locked') WHERE OLD.status='locked';
 SELECT RAISE(ABORT,'version_identity_immutable') WHERE NEW.version_id IS NOT OLD.version_id OR NEW.project_id IS NOT OLD.project_id OR NEW.version_no IS NOT OLD.version_no OR NEW.source_version_id IS NOT OLD.source_version_id OR NEW.created_at IS NOT OLD.created_at;
 SELECT RAISE(ABORT,'revision_invalid') WHERE NEW.edit_revision!=OLD.edit_revision+1;
END;
CREATE TRIGGER item_insert BEFORE INSERT ON annotation_items BEGIN
 SELECT RAISE(ABORT,'version_not_editable') WHERE NOT EXISTS(SELECT 1 FROM annotation_versions WHERE version_id=NEW.version_id AND status='editing');
 SELECT RAISE(ABORT,'item_schema_mismatch') WHERE EXISTS(SELECT 1 FROM annotation_versions v JOIN annotation_projects p USING(project_id) WHERE v.version_id=NEW.version_id AND
 ((p.labels_schema_version='stage_a_search_v1' AND NEW.item_type='comment') OR
 (p.labels_schema_version!='stage_a_search_v1' AND NEW.item_type='comments_section')));
 SELECT RAISE(ABORT,'item_conflict') WHERE EXISTS(SELECT 1 FROM annotation_items WHERE item_id=NEW.item_id OR
 (version_id=NEW.version_id AND ((post_id=NEW.post_id AND item_type=NEW.item_type AND NEW.item_type!='comment') OR (observation_id=NEW.observation_id AND NEW.item_type='comment') OR (post_id=NEW.post_id AND item_sequence_no=NEW.item_sequence_no))));
 SELECT RAISE(ABORT,'page_order_conflict') WHERE EXISTS(SELECT 1 FROM annotation_items WHERE version_id=NEW.version_id AND
 ((post_id=NEW.post_id AND (post_sequence_no!=NEW.post_sequence_no OR snapshot_id!=NEW.snapshot_id)) OR (post_id!=NEW.post_id AND post_sequence_no=NEW.post_sequence_no)));
END;
CREATE TRIGGER item_update BEFORE UPDATE ON annotation_items BEGIN SELECT RAISE(ABORT,'item_immutable'); END;
"""


def schema_sql(*,format_version=4):
    if type(format_version) is not int or format_version not in (1,2,3,4,5):
        raise ValueError('annotation_schema_invalid')
    sql=DDL.replace('created_at TEXT NOT NULL','created_at TEXT NOT NULL CHECK(annotation_time_valid(created_at)=1)')
    sql=sql.replace('locked_at TEXT,','locked_at TEXT CHECK(locked_at IS NULL OR annotation_time_valid(locked_at)=1),')
    sql=sql.replace('submitted_at TEXT NOT NULL,updated_at TEXT NOT NULL',
        'submitted_at TEXT NOT NULL CHECK(annotation_time_valid(submitted_at)=1),updated_at TEXT NOT NULL CHECK(annotation_time_valid(updated_at)=1 AND updated_at>=submitted_at)')
    sql=sql.replace('CHECK(json_valid(screening_metadata_json))',
        "CHECK(json_valid(screening_metadata_json) AND json_type(screening_metadata_json)='object')")
    if format_version<3:
        labels="='stage_a_v1'" if format_version==1 else " IN ('stage_a_v1','stage_a_v2')"
        sql=sql.replace(" IN ('stage_a_v1','stage_a_v2','stage_a_search_v1')",labels)
        sql=sql.replace("('title','body','comment','comments_section')","('title','body','comment')")
        sql=sql.replace("('title','body','comments_section')","('title','body')")
        start=sql.index("SELECT RAISE(ABORT,'item_schema_mismatch')")
        end=sql.index("SELECT RAISE(ABORT,'item_conflict')",start)
        sql=sql[:start]+sql[end:]
    immutable=('project_id','project_key','project_name','research_project_id','dataset_id','dataset_name',
        'dataset_version','source_run_id','manifest_sha256','source_database_path','source_data_dir','manifest_dir',
        'screening_batch_key','screening_metadata_json','stage','guidelines_version','labels_schema_version','created_at')
    sql+="CREATE TRIGGER project_update BEFORE UPDATE ON annotation_projects BEGIN SELECT RAISE(ABORT,'project_immutable') WHERE "
    sql+=' OR '.join(f'NEW.{k} IS NOT OLD.{k}' for k in immutable)+';'
    sql+="SELECT RAISE(ABORT,'selected_version_invalid') WHERE NEW.selected_version_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM annotation_versions WHERE version_id=NEW.selected_version_id AND project_id=NEW.project_id AND status='locked'); END;"
    for table in ('projects','versions','items','records'):
        sql+=f"CREATE TRIGGER {table}_delete BEFORE DELETE ON annotation_{table} BEGIN SELECT RAISE(ABORT,'deletion_forbidden'); END;"
    for event in ('INSERT','UPDATE'):
        sql+=f"""CREATE TRIGGER record_{event.lower()} BEFORE {event} ON annotation_records BEGIN
        SELECT RAISE(ABORT,'version_not_editable') WHERE NOT EXISTS(SELECT 1 FROM annotation_items i JOIN annotation_versions v USING(version_id) WHERE i.item_id=NEW.item_id AND v.status='editing');
        SELECT RAISE(ABORT,'labels_invalid') WHERE NOT EXISTS(SELECT 1 FROM annotation_items i WHERE i.item_id=NEW.item_id AND annotation_labels_valid(i.item_type,NEW.assessment_status,NEW.reason_code,NEW.labels_json,NEW.note)=1);
        """
        if format_version>=2:
            sql+="""SELECT RAISE(ABORT,'labels_schema_mismatch') WHERE NOT EXISTS(
        SELECT 1 FROM annotation_items i JOIN annotation_versions v USING(version_id)
        JOIN annotation_projects p USING(project_id) WHERE i.item_id=NEW.item_id
        AND json_extract(NEW.labels_json,'$.schema_version')=p.labels_schema_version);
        """
        if format_version>=3:
            sql+="""SELECT RAISE(ABORT,'comment_reference_invalid') WHERE EXISTS(
        SELECT 1 FROM annotation_items i JOIN annotation_versions v USING(version_id),
        json_each(v.scope_metadata_json,'$.posts') s WHERE i.item_id=NEW.item_id
        AND json_extract(s.value,'$.post_id')=i.post_id
        AND annotation_search_scope_valid(i.item_type,NEW.labels_json,s.value)!=1);
        """
        if event=='INSERT':
            sql+="SELECT RAISE(ABORT,'record_conflict') WHERE EXISTS(SELECT 1 FROM annotation_records WHERE record_id=NEW.record_id OR item_id=NEW.item_id);"
        else:
            sql+="SELECT RAISE(ABORT,'record_identity_immutable') WHERE NEW.record_id IS NOT OLD.record_id OR NEW.item_id IS NOT OLD.item_id OR NEW.submitted_at IS NOT OLD.submitted_at;"
        sql+='END;'
    expected=EXPECTED if format_version>=3 else EXPECTED[:EXPECTED.index('AND (SELECT labels_schema_version')]
    sql+=f"""CREATE TRIGGER lock_complete BEFORE UPDATE ON annotation_versions WHEN NEW.status='locked' BEGIN
    SELECT RAISE(ABORT,'scope_empty') WHERE json_array_length(NEW.scope_metadata_json,'$.posts')=0;
    SELECT RAISE(ABORT,'scope_changed_during_lock') WHERE NEW.scope_metadata_json IS NOT OLD.scope_metadata_json;
    SELECT RAISE(ABORT,'scope_items_mismatch') WHERE EXISTS(SELECT * FROM ({expected}) EXCEPT {ACTUAL}) OR EXISTS({ACTUAL} EXCEPT SELECT * FROM ({expected}));
    SELECT RAISE(ABORT,'records_incomplete') WHERE EXISTS(SELECT 1 FROM annotation_items i LEFT JOIN annotation_records r USING(item_id) WHERE i.version_id=NEW.version_id AND r.record_id IS NULL);
    SELECT RAISE(ABORT,'lock_hash_mismatch') WHERE NEW.content_sha256 IS NOT annotation_digest(NEW.version_id);
    END;"""
    if format_version<4:
        sql=sql.replace("status IN ('editing','locked') AND version_no<NEW.version_no", "status='locked' AND version_no<NEW.version_no")
    if format_version == 5:
        from .stage_b.storage import ddl
        sql += ddl()
    return sql


def digest(conn, version_id):
    v=dict(conn.execute('SELECT * FROM annotation_versions WHERE version_id=?',(version_id,)).fetchone())
    p=dict(conn.execute('SELECT * FROM annotation_projects WHERE project_id=?',(v['project_id'],)).fetchone())
    p.pop('selected_version_id')
    records=[]
    for row in conn.execute('''SELECT i.post_id,i.snapshot_id,i.item_type,i.observation_id,i.post_sequence_no,i.item_sequence_no,
        r.annotator_id,r.assessment_status,r.reason_code,r.labels_json,r.note FROM annotation_items i
        JOIN annotation_records r USING(item_id) WHERE i.version_id=? ORDER BY i.post_sequence_no,i.item_sequence_no''',(version_id,)):
        item=dict(row);item['labels_json']=parse(item['labels_json']);records.append(item)
    payload=dict(format='annotation_lock_v1',project=p,version_id=version_id,version_no=v['version_no'],
                 source_version_id=v['source_version_id'],scope=parse(v['scope_metadata_json']),records=records)
    return hashlib.sha256(canonical(payload).encode()).hexdigest()


def connect(path):
    """Open an existing annotation database only. Never auto-create a path."""
    path=Path(path).resolve()
    c=sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,isolation_level=None)
    c.row_factory=sqlite3.Row
    for key in ('foreign_keys','recursive_triggers'):
        c.execute(f'PRAGMA {key}=ON')
        if c.execute(f'PRAGMA {key}').fetchone()[0]!=1: c.close();raise RuntimeError('sqlite_configuration')
    c.execute('PRAGMA busy_timeout=5000')
    c.execute('PRAGMA synchronous=FULL')
    c.create_function('annotation_scope_valid',1,valid_scope,deterministic=True)
    c.create_function('annotation_time_valid',1,valid_time,deterministic=True)
    def search_scope_valid(kind,raw,post):
        try:
            data=parse(raw)
            return int(data['schema_version']!=search.SCHEMA or search.frozen_scope_valid(kind,data['answers'],parse(post)))
        except (ValueError,TypeError,KeyError):return 0
    c.create_function('annotation_search_scope_valid',3,search_scope_valid,deterministic=True)
    storage_version=c.execute('PRAGMA user_version').fetchone()[0]
    def labels_valid(kind,status,reason,raw,note):
        # Legacy SQL triggers have no project-schema predicate. Fail closed on
        # v2 labels there; connecting never upgrades a database or its records.
        if storage_version == 1:
            try:
                if parse(raw).get('schema_version') != 'stage_a_v1': return 0
            except (ValueError,TypeError,AttributeError): return 0
        if storage_version == 2:
            try:
                if parse(raw).get('schema_version') == search.SCHEMA:return 0
            except (ValueError,TypeError,AttributeError):return 0
        return valid_labels(kind,status,reason,raw,note)
    c.create_function('annotation_labels_valid',5,labels_valid,deterministic=True)
    c.create_function('annotation_digest',1,lambda vid:digest(c,vid))
    if storage_version >= 5:
        from .stage_b.storage import register
        register(c)
    return c


def initialize(path):
    """Explicit new annotation database creation; refuses any existing file."""
    path=Path(path).resolve()
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('xb'): pass
    c=connect(path)
    try:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('BEGIN IMMEDIATE;'+schema_sql()+'PRAGMA user_version=4;COMMIT;')
    finally: c.close()


TABLES=('annotation_projects','annotation_versions','annotation_items','annotation_records')


def _snapshot(c):
    return {t:[dict(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY 1')] for t in TABLES}


def _fingerprint(c):
    data=dict(format=c.execute('PRAGMA user_version').fetchone()[0],rows=_snapshot(c),
              schema=[tuple(r) for r in c.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name")])
    if data['format'] == 5:
        from .stage_b.storage import TABLES as stage_b_tables
        data['stage_b_rows'] = {t:[dict(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY '+
            {'stage_b_tasks':'task_id','stage_b_posts':'task_id,post_id',
             'stage_b_sources':'task_id,post_id,source_type,source_id'}[t])] for t in stage_b_tables}
    return hashlib.sha256(canonical(data).encode()).hexdigest()


def storage_fingerprint(path):
    """Read-only full annotation identity, including committed WAL data."""
    c=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)
    c.row_factory=sqlite3.Row
    try:
        c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
        return _fingerprint(c)
    finally:c.close()


def _statements(sql):
    pending=''
    for char in sql:
        pending+=char
        if char==';' and sqlite3.complete_statement(pending):
            yield pending.strip();pending=''
    if pending.strip():raise ValueError('incomplete_schema')


def upgrade_to_search(path,*,expected_fingerprint,target_format=3):
    """EXPLICIT offline Format 2 -> 3 (or 4); never called by app startup.

    Caller must first stop writers and verify a recoverable Backup API archive.
    Preserves every project, scope, row ID, answer, revision and locked digest;
    creates no project and never changes a project's labels schema.
    """
    if target_format not in (3,4):raise ValueError('upgrade_target_invalid')
    if not isinstance(expected_fingerprint,str) or len(expected_fingerprint)!=64:
        raise ValueError('upgrade_fingerprint_required')
    c=connect(path)
    try:
        c.execute('PRAGMA foreign_keys=OFF');c.execute('BEGIN EXCLUSIVE')
        if c.execute('PRAGMA user_version').fetchone()[0]!=2:raise ValueError('upgrade_requires_format_2')
        if _fingerprint(c)!=expected_fingerprint:raise ValueError('upgrade_source_changed')
        statements=list(_statements(schema_sql(format_version=target_format)))
        known=set(TABLES)|{'annotation_text_unique','annotation_comment_unique','annotation_page',
            'project_insert','project_update','version_insert','version_update','item_insert','item_update',
            'record_insert','record_update','lock_complete','projects_delete','versions_delete','items_delete','records_delete'}
        actual={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        if actual!=known:raise ValueError('upgrade_unknown_schema_objects')
        _validate_schema(c,2)
        if c.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('upgrade_foreign_keys_invalid')
        before=_snapshot(c)
        for v in before['annotation_versions']:
            if v['status']=='locked' and digest(c,v['version_id'])!=v['content_sha256']:raise ValueError('lock_hash_invalid')
        for trigger in c.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            c.execute('DROP TRIGGER '+trigger[0])
        for table in reversed(TABLES):c.execute('DROP TABLE '+table)
        triggers=[]
        for statement in statements:
            if statement.startswith('CREATE TRIGGER'):triggers.append(statement)
            else:c.execute(statement)
        for table,rows in before.items():
            for row in rows:
                c.execute('INSERT INTO '+table+'('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',tuple(row.values()))
        for statement in triggers:c.execute(statement)
        c.execute(f'PRAGMA user_version={target_format}')
        if _snapshot(c)!=before or c.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('upgrade_verification_failed')
        if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('upgrade_integrity_failed')
        for v in before['annotation_versions']:
            if v['status']=='locked' and digest(c,v['version_id'])!=v['content_sha256']:raise ValueError('lock_hash_invalid')
        _validate_schema(c,target_format)
        c.commit()
    except BaseException:
        c.rollback();raise
    finally:
        c.execute('PRAGMA foreign_keys=ON');c.close()
    return storage_fingerprint(path)


def upgrade_copy_sources(path,*,expected_fingerprint):
    """Explicit Format 3 -> 4: one trigger only; no row or label migration.

    Back up with SQLite Backup API first. The transaction/CAS refuses a changed
    source; old Gold Standard references and locked digests remain identical.
    """
    c=connect(path)
    try:
        c.execute('BEGIN IMMEDIATE')
        if c.execute('PRAGMA user_version').fetchone()[0]!=3:raise ValueError('upgrade_requires_format_3')
        if _fingerprint(c)!=expected_fingerprint:raise ValueError('upgrade_source_changed')
        _validate_schema(c,3)
        def version_trigger(format_version):
            return next(s for s in _statements(schema_sql(format_version=format_version)) if s.startswith('CREATE TRIGGER version_insert '))
        actual=c.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='version_insert'").fetchone()
        if actual is None or actual[0].strip().rstrip(';')!=version_trigger(3).strip().rstrip(';'):
            raise ValueError('upgrade_unknown_version_trigger')
        if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('upgrade_integrity_failed')
        before=_snapshot(c)
        for v in before['annotation_versions']:
            if v['status']=='locked' and digest(c,v['version_id'])!=v['content_sha256']:raise ValueError('lock_hash_invalid')
        c.execute('DROP TRIGGER version_insert');c.execute(version_trigger(4));c.execute('PRAGMA user_version=4')
        if _snapshot(c)!=before or c.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('upgrade_verification_failed')
        if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('upgrade_integrity_failed')
        for v in before['annotation_versions']:
            if v['status']=='locked' and digest(c,v['version_id'])!=v['content_sha256']:raise ValueError('lock_hash_invalid')
        _validate_schema(c,4)
        c.commit()
    except BaseException:
        c.rollback();raise
    finally:c.close()
    return storage_fingerprint(path)


@lru_cache(maxsize=256)
def _sql_tokens(sql):
    # Cache parsing of SQL text only, never a database's validation result.
    # Preserve literals; formatting and SQL keyword case do not change meaning.
    return tuple(t if t.startswith(("'",'"')) else t.lower() for t in
        re.findall(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[^\s]",sql.strip().rstrip(';')))


@lru_cache(maxsize=8)
def _schema_contract(sql):
    expected={}
    for statement in _statements(sql):
        match=re.match(r'CREATE (?:UNIQUE )?(TABLE|INDEX|TRIGGER) (\w+)',statement)
        if match is None:raise ValueError('upgrade_contract_invalid')
        expected[(match[1].lower(),match[2])]=_sql_tokens(statement)
    return tuple(expected.items())


def _validate_schema(c,format_version):
    """Metadata-only, version-specific contract shared by startup/migration.

    Compare complete CREATE definitions, including column constraints, foreign
    keys, indexes, lock/delete/replace guards and evidence/schema guards.
    Never read annotation rows or cache acceptance of a database.
    """
    expected=dict(_schema_contract(schema_sql(format_version=format_version)))
    actual={(r['type'],r['name']):_sql_tokens(r['sql']) for r in c.execute(
        "SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
    if actual!=expected:raise ValueError('annotation_schema_invalid')


def validate_structure(path):
    """Validate an existing Format 1..5 database using a read-only snapshot.

    This is a structural gate, not an audit of records, digests or source data.
    No integrity_check, row fingerprint, migration or repair is performed.
    """
    c=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)
    c.row_factory=sqlite3.Row
    try:
        c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
        version=c.execute('PRAGMA user_version').fetchone()[0]
        _validate_schema(c,version)
        return version
    finally:c.close()


def upgrade_to_format4(path,*,expected_fingerprint):
    """Explicit OFFLINE upgrade; caller must stop writers and verify a backup.

    Format 2 -> 4 uses one exclusive rebuilding transaction, Format 3 -> 4
    reuses the existing trigger upgrade, and a matching valid Format 4 is a
    read-only no-op. A retry uses the returned/current fingerprint, never a
    stale source fingerprint. No projects or answers are created.
    """
    if not isinstance(expected_fingerprint,str) or re.fullmatch('[0-9a-f]{64}',expected_fingerprint) is None:
        raise ValueError('upgrade_fingerprint_required')
    c=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)
    c.row_factory=sqlite3.Row
    try:
        c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
        c.create_function('annotation_scope_valid',1,valid_scope,deterministic=True)
        c.create_function('annotation_time_valid',1,valid_time,deterministic=True)
        version=c.execute('PRAGMA user_version').fetchone()[0]
        if _fingerprint(c)!=expected_fingerprint:raise ValueError('upgrade_source_changed')
        if version not in (2,3,4):raise ValueError('upgrade_format_unsupported')
        if version in (3,4):_validate_schema(c,version)
        if c.execute('PRAGMA foreign_key_check').fetchall():raise ValueError('upgrade_foreign_keys_invalid')
        if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('upgrade_integrity_failed')
        if version==4:
            for v in c.execute("SELECT version_id,content_sha256 FROM annotation_versions WHERE status='locked'"):
                if digest(c,v['version_id'])!=v['content_sha256']:raise ValueError('lock_hash_invalid')
            return expected_fingerprint
    finally:c.close()
    if version==2:return upgrade_to_search(path,expected_fingerprint=expected_fingerprint,target_format=4)
    return upgrade_copy_sources(path,expected_fingerprint=expected_fingerprint)


@contextmanager
def transaction(path, write=True):
    c=connect(path)
    try:
        c.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        yield c
        c.commit()
    except BaseException:
        c.rollback();raise
    finally: c.close()
