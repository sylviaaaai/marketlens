"""Format 5 additive DDL, SQL guards, and explicit offline migration.

The shared Annotation connector installs these guards; no second DB is used.
"""
import hashlib
from pathlib import Path
import re
import sqlite3

from . import schema

BINDING_FIELDS = ('research_project_id','dataset_id','dataset_name','dataset_version','source_run_id',
                  'manifest_sha256','source_database_path','source_data_dir','manifest_dir')
SOURCE_FIELDS = ('source_type','source_id','comment_id','observation_id','level',
                 'parent_observation_id','text_sha256')
TABLES = ('stage_b_tasks','stage_b_posts','stage_b_sources')


def text_hash(value):
    # Null and an empty string have distinct hashes.
    from ..storage import canonical
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def ddl():
    sql = """
CREATE TABLE stage_b_tasks(
 task_id INTEGER PRIMARY KEY, task_key TEXT NOT NULL UNIQUE CHECK(length(trim(task_key))>0),
 project_id INTEGER NOT NULL REFERENCES annotation_projects(project_id),
 schema_version TEXT NOT NULL CHECK(schema_version='stage_b_human_v1'),
 guidelines_version TEXT NOT NULL CHECK(length(trim(guidelines_version))>0),
 binding_json TEXT NOT NULL CHECK(json_valid(binding_json)),
 scope_json TEXT NOT NULL CHECK(json_valid(scope_json)),
 created_at TEXT NOT NULL CHECK(annotation_time_valid(created_at)=1));
CREATE TABLE stage_b_posts(
 task_id INTEGER NOT NULL REFERENCES stage_b_tasks(task_id),
 post_id INTEGER NOT NULL CHECK(typeof(post_id)='integer' AND post_id>0),
 snapshot_id INTEGER NOT NULL CHECK(typeof(snapshot_id)='integer' AND snapshot_id>0),
 status TEXT NOT NULL CHECK(status IN ('unannotated','draft','confirmed','needs_review')),
 revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision>=0),
 annotations_json TEXT NOT NULL CHECK(json_valid(annotations_json)),
 annotator_id TEXT CHECK(annotator_id IS NULL OR length(trim(annotator_id))>0),
 confirmed_at TEXT CHECK(confirmed_at IS NULL OR annotation_time_valid(confirmed_at)=1),
 confirmed_revision INTEGER,
 created_at TEXT NOT NULL CHECK(annotation_time_valid(created_at)=1),
 updated_at TEXT NOT NULL CHECK(annotation_time_valid(updated_at)=1 AND updated_at>=created_at),
 PRIMARY KEY(task_id,post_id),
 CHECK((status='confirmed' AND confirmed_at IS NOT NULL AND confirmed_revision IS NOT NULL
        AND confirmed_revision=revision AND annotator_id IS NOT NULL)
    OR (status!='confirmed' AND confirmed_at IS NULL AND confirmed_revision IS NULL)));
CREATE TABLE stage_b_sources(
 task_id INTEGER NOT NULL,post_id INTEGER NOT NULL,
 source_type TEXT NOT NULL CHECK(source_type IN ('title','body','comment')),
 source_id INTEGER NOT NULL CHECK(typeof(source_id)='integer' AND source_id>0),
 comment_id INTEGER CHECK(comment_id IS NULL OR (typeof(comment_id)='integer' AND comment_id>0)),
 observation_id INTEGER,level INTEGER,parent_observation_id INTEGER,
 source_text TEXT, text_sha256 TEXT NOT NULL CHECK(length(text_sha256)=64),
 review_status TEXT NOT NULL CHECK(review_status IN ('unchecked','checked','checked_no_annotations','needs_review')),
 PRIMARY KEY(task_id,post_id,source_type,source_id),
 FOREIGN KEY(task_id,post_id) REFERENCES stage_b_posts(task_id,post_id),
 CHECK((source_type IN ('title','body') AND source_id=post_id AND comment_id IS NULL
        AND observation_id IS NULL AND level IS NULL AND parent_observation_id IS NULL)
 OR (source_type='comment' AND observation_id IS NOT NULL AND source_id=observation_id
     AND level IS NOT NULL AND ((level=1 AND parent_observation_id IS NULL)
       OR (level=2 AND parent_observation_id IS NOT NULL AND parent_observation_id>0
           AND parent_observation_id!=observation_id)))));
CREATE TRIGGER stage_b_task_insert BEFORE INSERT ON stage_b_tasks BEGIN
 SELECT RAISE(ABORT,'stage_b_task_invalid') WHERE stage_b_task_valid(NEW.project_id,NEW.binding_json,NEW.scope_json)!=1;
 SELECT RAISE(ABORT,'stage_b_conflict') WHERE EXISTS(SELECT 1 FROM stage_b_tasks WHERE task_id=NEW.task_id OR task_key=NEW.task_key);
END;
CREATE TRIGGER stage_b_post_insert BEFORE INSERT ON stage_b_posts BEGIN
 SELECT RAISE(ABORT,'stage_b_initial_state') WHERE NEW.status!='unannotated' OR NEW.revision!=0
 OR NEW.annotator_id IS NOT NULL OR NEW.annotations_json!=stage_b_empty();
 SELECT RAISE(ABORT,'stage_b_scope_invalid') WHERE stage_b_post_scope(NEW.task_id,NEW.post_id,NEW.snapshot_id)!=1;
 SELECT RAISE(ABORT,'stage_b_conflict') WHERE EXISTS(SELECT 1 FROM stage_b_posts WHERE task_id=NEW.task_id AND post_id=NEW.post_id);
END;
CREATE TRIGGER stage_b_post_update BEFORE UPDATE ON stage_b_posts BEGIN
 SELECT RAISE(ABORT,'stage_b_identity_immutable') WHERE NEW.task_id IS NOT OLD.task_id OR NEW.post_id IS NOT OLD.post_id
 OR NEW.snapshot_id IS NOT OLD.snapshot_id OR NEW.created_at IS NOT OLD.created_at;
 SELECT RAISE(ABORT,'stage_b_revision_invalid') WHERE NEW.revision!=OLD.revision+1;
 SELECT RAISE(ABORT,'stage_b_state_invalid') WHERE NEW.status='unannotated' OR NEW.annotator_id IS NULL
 OR (OLD.status='confirmed' AND NEW.status='confirmed') OR NEW.updated_at<OLD.updated_at;
 SELECT RAISE(ABORT,'stage_b_annotations_invalid') WHERE stage_b_annotations_valid(NEW.task_id,NEW.post_id,NEW.annotations_json,0)!=1;
 SELECT RAISE(ABORT,'stage_b_confirmation_invalid') WHERE NEW.status='confirmed' AND
 (OLD.status NOT IN ('draft','needs_review') OR NEW.annotations_json IS NOT OLD.annotations_json OR
 NEW.confirmed_at IS NOT NEW.updated_at OR stage_b_annotations_valid(NEW.task_id,NEW.post_id,NEW.annotations_json,1)!=1);
END;
CREATE TRIGGER stage_b_source_insert BEFORE INSERT ON stage_b_sources BEGIN
 SELECT RAISE(ABORT,'stage_b_source_invalid') WHERE NEW.review_status!='unchecked' OR
 stage_b_source_valid(NEW.task_id,NEW.post_id,NEW.source_type,NEW.source_id,NEW.comment_id,
 NEW.observation_id,NEW.level,NEW.parent_observation_id,NEW.source_text,NEW.text_sha256)!=1;
 SELECT RAISE(ABORT,'stage_b_source_closed') WHERE NOT EXISTS(SELECT 1 FROM stage_b_posts
 WHERE task_id=NEW.task_id AND post_id=NEW.post_id AND status='unannotated');
 SELECT RAISE(ABORT,'stage_b_conflict') WHERE EXISTS(SELECT 1 FROM stage_b_sources WHERE
 task_id=NEW.task_id AND post_id=NEW.post_id AND source_type=NEW.source_type AND source_id=NEW.source_id);
END;
CREATE TRIGGER stage_b_source_update BEFORE UPDATE ON stage_b_sources BEGIN
 SELECT RAISE(ABORT,'stage_b_source_closed') WHERE NOT EXISTS(SELECT 1 FROM stage_b_posts
 WHERE task_id=OLD.task_id AND post_id=OLD.post_id AND status IN ('draft','needs_review'));
"""
    immutable = ('task_id','post_id','source_type','source_id','comment_id','observation_id',
                 'level','parent_observation_id','source_text','text_sha256')
    sql += " SELECT RAISE(ABORT,'stage_b_identity_immutable') WHERE "
    sql += ' OR '.join(f'NEW.{k} IS NOT OLD.{k}' for k in immutable) + '; END;'
    sql += "CREATE TRIGGER stage_b_task_update BEFORE UPDATE ON stage_b_tasks BEGIN SELECT RAISE(ABORT,'stage_b_task_immutable'); END;"
    for table in TABLES:
        sql += f"CREATE TRIGGER {table}_delete BEFORE DELETE ON {table} BEGIN SELECT RAISE(ABORT,'stage_b_deletion_forbidden'); END;"
    return sql


def register(c):
    """Registered on application connections; raw SQLite writes fail closed."""
    from .. import storage as db

    def safe(fn):
        def wrapped(*args):
            try:
                return int(fn(*args))
            except (ValueError, TypeError, KeyError, IndexError, StopIteration, sqlite3.Error):
                return 0
        return wrapped

    def task_valid(project_id, binding_raw, scope_raw):
        p = c.execute('SELECT * FROM annotation_projects WHERE project_id=?', (project_id,)).fetchone()
        binding, scope = db.parse(binding_raw), db.parse(scope_raw)
        if p is None or binding_raw != db.canonical({k:p[k] for k in BINDING_FIELDS}):
            return False
        if type(scope) is not list or not scope or db.canonical(scope) != scope_raw:
            return False
        seen = set()
        for post in scope:
            schema.shape(post, 'post_id snapshot_id sources')
            if any(type(post[k]) is not int or post[k] <= 0 for k in ('post_id','snapshot_id')):
                return False
            if post['post_id'] in seen or type(post['sources']) is not list:
                return False
            seen.add(post['post_id'])
            keys = set()
            for source in post['sources']:
                schema.shape(source, ' '.join(SOURCE_FIELDS))
                if type(source['source_id']) is not int or source['source_id']<=0:
                    return False
                if any(source[k] is not None and (type(source[k]) is not int or source[k]<=0)
                       for k in ('comment_id','observation_id','parent_observation_id')):
                    return False
                if type(source['text_sha256']) is not str or re.fullmatch('[0-9a-f]{64}',source['text_sha256']) is None:
                    return False
                if source['source_type'] in ('title','body'):
                    if source['source_id']!=post['post_id'] or any(source[k] is not None
                            for k in ('comment_id','observation_id','level','parent_observation_id')):
                        return False
                elif (source['observation_id']!=source['source_id'] or type(source['level']) is not int or
                      source['level'] not in (1,2) or
                      (source['level']==1 and source['parent_observation_id'] is not None) or
                      (source['level']==2 and (source['parent_observation_id'] is None or
                                               source['parent_observation_id']==source['source_id']))):
                    return False
                key = schema.source_key(source)
                if key in keys or source['source_type'] not in ('title','body','comment'):
                    return False
                keys.add(key)
            if ('title',post['post_id']) not in keys or ('body',post['post_id']) not in keys:
                return False
        return True

    def scope_post(task_id, post_id):
        task = c.execute('SELECT scope_json FROM stage_b_tasks WHERE task_id=?', (task_id,)).fetchone()
        return next(p for p in db.parse(task[0]) if p['post_id'] == post_id)

    def source_valid(task_id, post_id, *values):
        record = dict(zip((*SOURCE_FIELDS[:-1], 'source_text', 'text_sha256'), values))
        # The SQL order equals SOURCE_FIELDS except source_text precedes hash.
        expected = {k:record[k] for k in SOURCE_FIELDS}
        return expected in scope_post(task_id, post_id)['sources'] and text_hash(record['source_text']) == record['text_sha256']

    def annotations_valid(task_id, post_id, raw, complete):
        sources = [dict(r) for r in c.execute('SELECT * FROM stage_b_sources WHERE task_id=? AND post_id=?', (task_id,post_id))]
        expected = scope_post(task_id,post_id)['sources']
        if len(sources) != len(expected):
            return False
        order = lambda s:(s['source_type'],s['source_id'])
        if sorted(({k:s[k] for k in SOURCE_FIELDS} for s in sources), key=order) != sorted(expected,key=order):
            return False
        doc = db.parse(raw)
        if not complete:
            # A save updates the post before its source review states in the
            # same transaction. Full final-state validation belongs to service
            # saves and the confirmation guard, never an intermediate row.
            sources = [dict(s,review_status='unchecked') for s in sources]
        schema.validate(doc, sources, complete=bool(complete))
        return db.canonical(doc) == raw

    c.create_function('stage_b_empty',0,lambda:db.canonical(schema.empty_annotations()),deterministic=True)
    c.create_function('stage_b_task_valid',3,safe(task_valid))
    c.create_function('stage_b_post_scope',3,safe(lambda t,p,s:scope_post(t,p)['snapshot_id']==s))
    c.create_function('stage_b_source_valid',10,safe(source_valid))
    c.create_function('stage_b_annotations_valid',4,safe(annotations_valid))


def _audit(c):
    from .. import storage as db
    schema.require(c.execute('PRAGMA integrity_check').fetchone()[0] == 'ok', 'integrity_failed')
    schema.require(not c.execute('PRAGMA foreign_key_check').fetchall(), 'foreign_keys_invalid')
    for row in c.execute("SELECT version_id,content_sha256 FROM annotation_versions WHERE status='locked'"):
        schema.require(db.digest(c,row['version_id']) == row['content_sha256'], 'lock_hash_invalid')
    if c.execute('PRAGMA user_version').fetchone()[0] == 5:
        for row in c.execute('SELECT * FROM stage_b_posts'):
            schema.require(c.execute('SELECT stage_b_annotations_valid(?,?,?,?)',
                (row['task_id'],row['post_id'],row['annotations_json'],int(row['status']=='confirmed'))).fetchone()[0]==1,
                'stage_b_backup_invalid')


def _create_backup(source, target):
    """Exclusive target creation. Caller keeps writers offline for migration."""
    from .. import storage as db
    target = Path(target).resolve()
    schema.require(target != Path(source).resolve(), 'backup_path_invalid')
    with target.open('xb'):
        pass
    src = db.connect(source)
    dest = sqlite3.connect(target)
    try:
        src.backup(dest)
    finally:
        dest.close()
        src.close()
    return target


def _apply_schema(c):
    from .. import storage as db
    # executescript implicitly commits: deliberately execute each statement.
    for statement in db._statements(ddl()):
        c.execute(statement)


def upgrade_v4_to_v5(path, *, expected_fingerprint, backup_path):
    """Explicit offline migration. No automatic callers or production defaults.

    Verified backup is retained even if the exclusive transaction rolls back.
    Restore into a NEW path using restore_backup; never replace a live database.
    """
    from .. import storage as db
    schema.require(type(expected_fingerprint) is str and re.fullmatch('[0-9a-f]{64}',expected_fingerprint) is not None,
                   'fingerprint_required')
    schema.require(db.validate_structure(path)==4, 'migration_requires_v4')
    schema.require(db.storage_fingerprint(path)==expected_fingerprint, 'migration_source_changed')
    backup = _create_backup(path, backup_path)
    schema.require(db.validate_structure(backup)==4 and db.storage_fingerprint(backup)==expected_fingerprint,
                   'backup_verification_failed')
    with db.transaction(backup,False) as c:
        _audit(c)
    c = db.connect(path)
    try:
        c.execute('BEGIN EXCLUSIVE')
        schema.require(db._fingerprint(c)==expected_fingerprint, 'migration_source_changed')
        db._validate_schema(c,4)
        _audit(c)
        before = db._snapshot(c)
        _apply_schema(c)
        c.execute('PRAGMA user_version=5')
        register(c)
        db._validate_schema(c,5)
        schema.require(db._snapshot(c)==before, 'stage_a_changed')
        _audit(c)
        c.commit()
    except BaseException:
        c.rollback()
        raise
    finally:
        c.close()
    return dict(format_version=5, backup_path=str(backup), fingerprint=db.storage_fingerprint(path))


def restore_backup(backup_path, restored_path, *, expected_fingerprint):
    """Verify a backup, restore to a NEW file, verify restored logical identity.

    Does not overwrite, remove sidecars, or switch the application's DB path.
    """
    from .. import storage as db
    schema.require(db.storage_fingerprint(backup_path)==expected_fingerprint, 'backup_verification_failed')
    db.validate_structure(backup_path)
    with db.transaction(backup_path,False) as c:
        _audit(c)
    restored = _create_backup(backup_path, restored_path)
    schema.require(db.storage_fingerprint(restored)==expected_fingerprint, 'restore_verification_failed')
    db.validate_structure(restored)
    with db.transaction(restored,False) as c:
        _audit(c)
    return restored
