"""Format 1 AI SQLite. Explicit creation, read-only gates, append-only versions."""
from contextlib import contextmanager
from pathlib import Path
import re
import sqlite3
import hashlib
import json
from datetime import datetime,timezone
import uuid

FORMAT = 1
APPLICATION_ID = 0x4D4C4149
DDL = (
    """CREATE TABLE ai_metadata (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        schema_version INTEGER NOT NULL CHECK(schema_version=1))""",
    """CREATE TABLE ai_config_versions (
        config_version_id INTEGER PRIMARY KEY,
        context_sha256 TEXT NOT NULL CHECK(length(context_sha256)=64),
        context_json TEXT NOT NULL CHECK(json_valid(context_json) AND json_type(context_json)='object'),
        config_key TEXT NOT NULL CHECK(length(trim(config_key)) BETWEEN 1 AND 100),
        version_no INTEGER NOT NULL CHECK(version_no>0),
        parent_config_version_id INTEGER,
        provider TEXT NOT NULL CHECK(provider='qwen'),
        model_id TEXT NOT NULL CHECK(length(trim(model_id)) BETWEEN 1 AND 200),
        prompt TEXT NOT NULL CHECK(length(trim(prompt)) BETWEEN 1 AND 100000),
        prompt_sha256 TEXT NOT NULL CHECK(length(prompt_sha256)=64),
        mode TEXT NOT NULL CHECK(mode='zero_shot'),
        inference_params_json TEXT NOT NULL CHECK(json_valid(inference_params_json) AND json_type(inference_params_json)='object'),
        capability_profile TEXT NOT NULL,
        annotation_schema_version TEXT NOT NULL CHECK(annotation_schema_version='stage_a_search_v1'),
        contract_json TEXT NOT NULL CHECK(json_valid(contract_json) AND json_type(contract_json)='object'),
        content_sha256 TEXT NOT NULL CHECK(length(content_sha256)=64),
        save_request_id TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        UNIQUE(context_sha256,config_key,version_no),
        UNIQUE(context_sha256,config_key,config_version_id),
        FOREIGN KEY(context_sha256,config_key,parent_config_version_id)
            REFERENCES ai_config_versions(context_sha256,config_key,config_version_id),
        CHECK((version_no=1 AND parent_config_version_id IS NULL) OR
              (version_no>1 AND parent_config_version_id IS NOT NULL)))""",
    """CREATE TRIGGER ai_config_no_update BEFORE UPDATE ON ai_config_versions
        BEGIN SELECT RAISE(ABORT,'ai_config_immutable'); END""",
    """CREATE TRIGGER ai_config_no_delete BEFORE DELETE ON ai_config_versions
        BEGIN SELECT RAISE(ABORT,'ai_config_immutable'); END""",
    """CREATE TRIGGER ai_config_insert_guard BEFORE INSERT ON ai_config_versions BEGIN
        SELECT CASE WHEN EXISTS(SELECT 1 FROM ai_config_versions WHERE
            config_version_id=NEW.config_version_id OR save_request_id=NEW.save_request_id OR
            (context_sha256=NEW.context_sha256 AND config_key=NEW.config_key AND version_no=NEW.version_no))
            THEN RAISE(ABORT,'ai_config_immutable') END;
        SELECT CASE WHEN NEW.version_no != (SELECT coalesce(max(version_no),0)+1 FROM ai_config_versions
            WHERE context_sha256=NEW.context_sha256 AND config_key=NEW.config_key)
            THEN RAISE(ABORT,'ai_version_conflict') END;
        SELECT CASE WHEN NEW.parent_config_version_id IS NOT NULL AND NOT EXISTS(
            SELECT 1 FROM ai_config_versions WHERE config_version_id=NEW.parent_config_version_id
            AND context_sha256=NEW.context_sha256 AND config_key=NEW.config_key AND version_no<NEW.version_no)
            THEN RAISE(ABORT,'ai_parent_invalid') END;
        END""",
    """CREATE TRIGGER ai_metadata_no_update BEFORE UPDATE ON ai_metadata
        BEGIN SELECT RAISE(ABORT,'ai_metadata_immutable'); END""",
    """CREATE TRIGGER ai_metadata_no_delete BEFORE DELETE ON ai_metadata
        BEGIN SELECT RAISE(ABORT,'ai_metadata_immutable'); END""",
    """CREATE TRIGGER ai_metadata_no_replace BEFORE INSERT ON ai_metadata
        WHEN EXISTS(SELECT 1 FROM ai_metadata)
        BEGIN SELECT RAISE(ABORT,'ai_metadata_immutable'); END""",
)


def _connect(path, write=False):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError('ai_database_missing')
    c = sqlite3.connect(path.as_uri()+('?mode=rw' if write else '?mode=ro'), uri=True, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    c.execute('PRAGMA recursive_triggers=ON')
    if not write:
        c.execute('PRAGMA query_only=ON')
    return c


@contextmanager
def transaction(path, write=False):
    c = _connect(path, write)
    try:
        c.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        yield c
        c.commit()
    except BaseException:
        c.rollback()
        raise
    finally:
        c.close()


def _normal(sql):
    return re.sub(r'\s+', ' ', sql.strip().rstrip(';')).lower()


def _validate(c):
    version = c.execute('PRAGMA user_version').fetchone()[0]
    if (version not in (1, 2, 3) or
            c.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID):
        raise ValueError('ai_storage_invalid')
    actual = {_normal(r[0]) for r in c.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'")}
    expected = {1:DDL,2:FORMAT2_DDL,3:FORMAT3_DDL}[version]
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='pi_metadata'").fetchone():
        from .insights import DDL as insights_ddl
        if version!=3 or [tuple(r) for r in c.execute('SELECT * FROM pi_metadata')]!=[(1,1)]:raise ValueError('ai_storage_invalid')
        expected=(*expected,*insights_ddl)
    if actual != {_normal(sql) for sql in expected}:
        raise ValueError('ai_storage_invalid')
    if [tuple(r) for r in c.execute('SELECT * FROM ai_metadata')] != [(1, version)]:
        raise ValueError('ai_storage_invalid')


def validate_structure(path):
    with transaction(path) as c:
        _validate(c)


def get_format(path):
    with transaction(path) as c:
        _validate(c)
        return c.execute('PRAGMA user_version').fetchone()[0]


# Format 1 config tables and their protection triggers are retained verbatim.
RUN_DDL = (
    """CREATE TABLE ai_samples (
        sample_id INTEGER PRIMARY KEY, context_sha256 TEXT NOT NULL,
        package_sha256 TEXT NOT NULL, package_json TEXT NOT NULL CHECK(json_valid(package_json)),
        reviewed_at TEXT NOT NULL, UNIQUE(context_sha256,package_sha256))""",
    """CREATE TABLE ai_runs (
        run_id INTEGER PRIMARY KEY, context_sha256 TEXT NOT NULL,
        sample_id INTEGER NOT NULL REFERENCES ai_samples(sample_id),
        config_version_id INTEGER NOT NULL REFERENCES ai_config_versions(config_version_id),
        config_sha256 TEXT NOT NULL, created_at TEXT NOT NULL,
        create_request_id TEXT NOT NULL UNIQUE)""",
    """CREATE TABLE ai_run_posts (
        run_id INTEGER NOT NULL REFERENCES ai_runs(run_id), post_id INTEGER NOT NULL,
        sequence_no INTEGER NOT NULL CHECK(sequence_no>0), snapshot_id INTEGER NOT NULL,
        input_sha256 TEXT NOT NULL, post_json TEXT NOT NULL CHECK(json_valid(post_json)),
        PRIMARY KEY(run_id,post_id), UNIQUE(run_id,sequence_no))""",
    """CREATE TABLE ai_attempts (
        attempt_id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, post_id INTEGER NOT NULL,
        started_at TEXT NOT NULL,
        FOREIGN KEY(run_id,post_id) REFERENCES ai_run_posts(run_id,post_id))""",
    """CREATE TABLE ai_attempt_results (
        attempt_id INTEGER PRIMARY KEY REFERENCES ai_attempts(attempt_id),
        status TEXT NOT NULL CHECK(status IN ('succeeded','failed')),
        raw_output TEXT, prediction_json TEXT CHECK(prediction_json IS NULL OR json_valid(prediction_json)),
        validation_json TEXT NOT NULL CHECK(json_valid(validation_json)),
        telemetry_json TEXT NOT NULL CHECK(json_valid(telemetry_json)),
        error_code TEXT, completed_at TEXT NOT NULL,
        CHECK((status='succeeded' AND error_code IS NULL AND prediction_json IS NOT NULL) OR status='failed'))""",
    """CREATE TRIGGER ai_run_binding BEFORE INSERT ON ai_runs BEGIN
        SELECT CASE WHEN NOT EXISTS(SELECT 1 FROM ai_samples s JOIN ai_config_versions c
            ON s.context_sha256=c.context_sha256 WHERE s.sample_id=NEW.sample_id
            AND c.config_version_id=NEW.config_version_id AND c.context_sha256=NEW.context_sha256
            AND c.content_sha256=NEW.config_sha256) THEN RAISE(ABORT,'ai_run_binding_invalid') END;
        END""",
    """CREATE TRIGGER ai_attempt_serial BEFORE INSERT ON ai_attempts BEGIN
        SELECT CASE WHEN EXISTS(SELECT 1 FROM ai_attempts a LEFT JOIN ai_attempt_results r
            ON a.attempt_id=r.attempt_id WHERE a.run_id=NEW.run_id AND r.attempt_id IS NULL)
            THEN RAISE(ABORT,'ai_attempt_uncertain') END;
        SELECT CASE WHEN EXISTS(SELECT 1 FROM ai_attempts a JOIN ai_attempt_results r
            ON a.attempt_id=r.attempt_id WHERE a.run_id=NEW.run_id AND a.post_id=NEW.post_id
            AND r.status='succeeded') THEN RAISE(ABORT,'ai_post_already_completed') END;
        END""",
)

IMMUTABLE_RUN_DDL = tuple(
    f"CREATE TRIGGER {table}_no_{op.lower()} BEFORE {op} ON {table} "
    "BEGIN SELECT RAISE(ABORT,'ai_run_immutable'); END"
    for table in ('ai_samples','ai_runs','ai_run_posts','ai_attempts','ai_attempt_results')
    for op in ('UPDATE','DELETE')
) + tuple(
    f"CREATE TRIGGER {table}_no_replace BEFORE INSERT ON {table} WHEN EXISTS(SELECT 1 FROM {table} WHERE {condition}) "
    "BEGIN SELECT RAISE(ABORT,'ai_run_immutable'); END"
    for table, condition in (
        ('ai_samples','sample_id=NEW.sample_id OR (context_sha256=NEW.context_sha256 AND package_sha256=NEW.package_sha256)'),
        ('ai_runs','run_id=NEW.run_id OR create_request_id=NEW.create_request_id'),
        ('ai_run_posts','(run_id=NEW.run_id AND post_id=NEW.post_id) OR (run_id=NEW.run_id AND sequence_no=NEW.sequence_no)'),
        ('ai_attempts','attempt_id=NEW.attempt_id'),
        ('ai_attempt_results','attempt_id=NEW.attempt_id'))
)
FORMAT2_DDL = (DDL[0].replace('schema_version=1', 'schema_version=2'), *DDL[1:], *RUN_DDL, *IMMUTABLE_RUN_DDL)

SCOPE_DDL=(
    """CREATE TABLE ai_run_scopes (
        run_id INTEGER PRIMARY KEY REFERENCES ai_runs(run_id),
        scope_json TEXT NOT NULL CHECK(json_valid(scope_json)), scope_sha256 TEXT NOT NULL CHECK(length(scope_sha256)=64),
        requests_json TEXT NOT NULL CHECK(json_valid(requests_json)), rendered_prompt_sha256 TEXT NOT NULL CHECK(length(rendered_prompt_sha256)=64))""",
    """CREATE TRIGGER ai_scope_no_update BEFORE UPDATE ON ai_run_scopes
        BEGIN SELECT RAISE(ABORT,'ai_scope_immutable'); END""",
    """CREATE TRIGGER ai_scope_no_delete BEFORE DELETE ON ai_run_scopes
        BEGIN SELECT RAISE(ABORT,'ai_scope_immutable'); END""",
    """CREATE TRIGGER ai_scope_no_replace BEFORE INSERT ON ai_run_scopes
        WHEN EXISTS(SELECT 1 FROM ai_run_scopes WHERE run_id=NEW.run_id)
        BEGIN SELECT RAISE(ABORT,'ai_scope_immutable'); END""",
)
FORMAT3_DDL=(FORMAT2_DDL[0].replace('schema_version=2','schema_version=3'),*FORMAT2_DDL[1:],*SCOPE_DDL)


def _fingerprint(c):
    names=sorted(r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
    if any(not re.fullmatch(r'(ai|pi)_[a-z_]+',name) for name in names):raise ValueError('ai_storage_invalid')
    data={name:[tuple(r) for r in c.execute('SELECT * FROM '+name+' ORDER BY rowid')] for name in names}
    return hashlib.sha256(json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def logical_fingerprint(path):
    with transaction(path) as c:
        _validate(c);return _fingerprint(c)


def backup_verified(path,backup_path=None):
    """Consistent Backup API archive + independent restore/integrity verification."""
    path=Path(path).resolve()
    if backup_path is None:
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+uuid.uuid4().hex[:8]
        backup_path=path.parent/'backups'/f'{path.stem}_before_scope_{stamp}.db'
    target=Path(backup_path).resolve()
    target.parent.mkdir(parents=True,exist_ok=True)
    with target.open('xb'):pass
    source=_connect(path);dest=sqlite3.connect(target)
    try:source.backup(dest)
    finally:dest.close();source.close()
    with transaction(target) as c:
        _validate(c)
        if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or c.execute('PRAGMA foreign_key_check').fetchone():
            raise ValueError('ai_backup_invalid')
        fingerprint=_fingerprint(c)
    # Restore the backup into a separate in-memory SQLite to prove readability.
    source=_connect(target);restored=sqlite3.connect(':memory:')
    try:
        source.backup(restored)
        _validate(restored)
        if restored.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or _fingerprint(restored)!=fingerprint:
            raise ValueError('ai_backup_restore_invalid')
    finally:restored.close();source.close()
    return dict(path=str(target),fingerprint=fingerprint,restored=True)


def upgrade_for_scopes(path,*,expected_fingerprint=None):
    """Explicit atomic Format 2 -> 3. No historical Run is backfilled/rebound."""
    with transaction(path,True) as c:
        _validate(c)
        version=c.execute('PRAGMA user_version').fetchone()[0]
        if version==3:return
        if version!=2:raise ValueError('ai_scope_requires_format2')
        if expected_fingerprint is not None and _fingerprint(c)!=expected_fingerprint:
            raise ValueError('ai_backup_stale')
        if c.execute('SELECT 1 FROM ai_attempts a LEFT JOIN ai_attempt_results r USING(attempt_id) WHERE r.attempt_id IS NULL LIMIT 1').fetchone():
            raise ValueError('ai_attempt_uncertain')
        for name in ('ai_metadata_no_update','ai_metadata_no_delete','ai_metadata_no_replace'):
            c.execute('DROP TRIGGER '+name)
        c.execute('DROP TABLE ai_metadata');c.execute(FORMAT3_DDL[0]);c.execute('INSERT INTO ai_metadata VALUES(1,3)')
        for sql in DDL[-3:]:c.execute(sql)
        for sql in SCOPE_DDL:c.execute(sql)
        c.execute('PRAGMA user_version=3');_validate(c)
        if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
            raise ValueError('ai_storage_invalid')


def upgrade_for_runs(path):
    """Explicit atomic Format 1 -> 2; never invoked by page load or config save.

    Validate before and after DDL; on failure rollback restores Format 1. No
    config record or config protection trigger is changed.
    """
    with transaction(path, True) as c:
        _validate(c)
        if c.execute('PRAGMA user_version').fetchone()[0] in (2,3):
            return
        for name in ('ai_metadata_no_update','ai_metadata_no_delete','ai_metadata_no_replace'):
            c.execute('DROP TRIGGER '+name)
        c.execute('DROP TABLE ai_metadata')
        c.execute(FORMAT2_DDL[0])
        c.execute('INSERT INTO ai_metadata VALUES(1,2)')
        for sql in DDL[-3:]:
            c.execute(sql)
        for sql in (*RUN_DDL, *IMMUTABLE_RUN_DDL):
            c.execute(sql)
        c.execute('PRAGMA user_version=2')
        _validate(c)
        if c.execute('PRAGMA foreign_key_check').fetchone() or c.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('ai_storage_invalid')


def initialize(path):
    """Create only a new AI file. Never upgrade or repurpose another database."""
    path = Path(path).resolve()
    if path.exists():
        validate_structure(path)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation also prevents concurrent initialization from clobbering.
    try:
        with path.open('xb'):
            pass
    except FileExistsError:
        validate_structure(path)
        return
    with transaction(path, True) as c:
        for sql in DDL:
            c.execute(sql)
        c.execute('INSERT INTO ai_metadata VALUES(1,?)', (FORMAT,))
        c.execute(f'PRAGMA user_version={FORMAT}')
        c.execute(f'PRAGMA application_id={APPLICATION_ID}')
        _validate(c)
