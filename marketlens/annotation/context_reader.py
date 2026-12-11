"""Frozen text reconstruction and session preflight, without writes/media auditing.

Ordinary reads check only requested frozen rows and their provenance. A successful
post_text result is not a full Dataset/SQLite/media audit. Manifest bytes are
revalidated for every call; there is no persistent verification cache.
"""
from dataclasses import asdict, dataclass
import hashlib
import json
import re
from pathlib import Path
import sqlite3
from time import perf_counter
from typing import Literal, MutableMapping

from marketlens.research import dataset_builder as builder
from marketlens.research.database import connect


class ContextReadError(ValueError):
    """Safe error code; never includes source text, paths or SQLite messages."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _require(condition, code="context_integrity_error"):
    if not condition:
        raise ContextReadError(code)


@dataclass(frozen=True)
class DatasetContext:
    dataset_id: int
    project_id: int
    source_run_id: int
    dataset_name: str
    version: str
    frozen_at: str
    manifest_sha256: str
    selection_rule_version: str
    observation_cutoff_at: str
    verification: Literal["post_text"] = "post_text"

    def __post_init__(self):
        _require(all(type(v) is int and v > 0 for v in
                     (self.dataset_id, self.project_id, self.source_run_id)))
        _require(self.verification == "post_text" and isinstance(self.manifest_sha256, str) and
                 len(self.manifest_sha256) == 64 and
                 all(c in "0123456789abcdef" for c in self.manifest_sha256))


@dataclass(frozen=True)
class CommentContext:
    comment_id: int | None
    observation_id: int
    post_id: int
    content: str | None
    level: Literal[1, 2]
    parent_comment_id: int | None
    parent_source_comment_id: str | None
    original_parent_observation_id: int | None
    resolved_parent_observation_id: int | None
    parent_status: Literal["not_applicable", "exact", "identity_mapped"]
    collection_attempt_id: int
    observed_at: str
    source_path: str
    display_position: int | None
    issues: tuple[str, ...]

    def __post_init__(self):
        _require(type(self.issues) is tuple and all(type(i) is str for i in self.issues))
        _require(type(self.level) is int and type(self.observation_id) is int and
                 type(self.post_id) is int and (self.content is None or type(self.content) is str))
        if self.level == 1:
            _require(self.parent_status == "not_applicable" and
                     self.original_parent_observation_id is None and
                     self.resolved_parent_observation_id is None and
                     self.parent_comment_id is None and self.parent_source_comment_id is None)
        else:
            _require(self.level == 2 and self.original_parent_observation_id is not None and
                     self.resolved_parent_observation_id is not None and
                     self.resolved_parent_observation_id != self.observation_id)
            expected = ("exact" if self.original_parent_observation_id ==
                        self.resolved_parent_observation_id else "identity_mapped")
            _require(self.parent_status == expected)

    @property
    def parent_recovered(self) -> bool | None:
        return None if self.parent_status == "not_applicable" else True


@dataclass(frozen=True)
class PostContext:
    post_id: int
    snapshot_id: int
    source_platform: str
    source_post_id: str
    title: str | None
    body: str | None
    published_at: str | None
    published_at_raw: str | None
    observed_at: str
    comments: tuple[CommentContext, ...]
    issues: tuple[str, ...]

    def __post_init__(self):
        _require(type(self.comments) is tuple and all(isinstance(c, CommentContext) for c in self.comments) and
                 type(self.issues) is tuple and all(type(i) is str for i in self.issues))
        by_id = {c.observation_id: c for c in self.comments}
        _require(len(by_id) == len(self.comments))
        identities = [c.comment_id for c in self.comments if c.comment_id is not None]
        _require(len(set(identities)) == len(identities))
        for c in self.comments:
            _require(c.post_id == self.post_id)
            if c.level == 2:
                parent = by_id.get(c.resolved_parent_observation_id)
                _require(parent is not None and parent.level == 1)


@dataclass(frozen=True)
class Context:
    dataset: DatasetContext
    post: PostContext
    schema_version: Literal["context_v1"] = "context_v1"

    def __post_init__(self):
        _require(isinstance(self.dataset, DatasetContext) and isinstance(self.post, PostContext) and
                 self.schema_version == "context_v1")

    def to_dict(self) -> dict:
        """JSON-compatible fresh containers; derived properties are excluded."""
        return json.loads(self.to_json())

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, allow_nan=False)


def _issues(**values):
    result = []
    for name, value in values.items():
        if value is None:
            result.append(name + "_missing")
        elif isinstance(value, str) and not value.strip():
            result.append(name + "_blank")
    return tuple(result)


def _row(conn, table, key, value):
    # Table/key names are internal constants, never caller-controlled SQL.
    row = conn.execute(f"SELECT * FROM {table} WHERE {key}=?", (value,)).fetchone()
    _require(row is not None)
    return dict(row)


def _binding(conn, database, data_dir, manifest_dir, dataset_id, expected_manifest_sha256):
    row = conn.execute("SELECT * FROM dataset_versions WHERE dataset_id=?", (dataset_id,)).fetchone()
    _require(row is not None, "dataset_not_found")
    d = dict(row)
    _require(d["status"] == "frozen", "dataset_not_frozen")
    path = builder._manifest_path(manifest_dir, d["project_id"], d["dataset_name"], d["version"])
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    _require(digest == d["manifest_sha256"] and
             (expected_manifest_sha256 is None or digest == expected_manifest_sha256))
    manifest = json.loads(raw)
    _require(raw == builder._encode(manifest) and manifest["format"] == builder.FORMAT)
    implementation = manifest["implementation"]
    _require(set(implementation) == {"module", "sha256"} and
             implementation["module"] == "dataset_builder.py" and
             isinstance(implementation["sha256"], str) and
             re.fullmatch(r"[0-9a-f]{64}", implementation["sha256"]) is not None)
    plan = manifest["plan"]
    descriptor = {k: d[k] for k in ("dataset_id", "project_id", "dataset_name", "version",
                                    "source_run_id", "created_at", "frozen_at")}
    _require(descriptor == manifest["dataset"] and
             json.loads(d["selection_rules_json"]) == plan["selection_rules"])
    _require(plan["selection_rules"] == builder._rules(plan["selection_rules"]["observation_cutoff_at"]))
    _require(manifest["execution"] == {"simulation": False, "target_database": str(database)} and
             plan["source"]["database"] == str(database) and plan["source"]["data_dir"] == str(data_dir) and
             plan["scope"] == {"project_id": d["project_id"], "source_run_id": d["source_run_id"]})
    run = _row(conn, "collection_runs", "run_id", d["source_run_id"])
    _require(run["status"] in ("completed", "partial", "failed", "cancelled") and
             run["finished_at"] == plan["source"]["run_finished_at"])
    anchor = plan["source"]["finalization_sha256"]
    if anchor is not None:
        evidence = [f for f in plan["files"] if f["role"] == "finalization"]
        _require(len(evidence) == 1)
        final_raw = Path(evidence[0]["path"]).read_bytes()
        _require(hashlib.sha256(final_raw).hexdigest() == anchor == evidence[0]["sha256"])
        final = json.loads(final_raw)
        _require(run["status"] == final["status"] and run["finished_at"] == final["finished_at"] and
                 run["error_summary"] == "local_finalization_v1:" + anchor)
    else:
        _require(not (run["error_summary"] or "").startswith("local_finalization_v1:"))
    collection_plan = _row(conn, "collection_plans", "plan_id", run["plan_id"])
    _require(collection_plan["project_id"] == d["project_id"])
    return d, plan


def _bind(conn, d, plan, post_id, member, selected, files):
    dataset_id = d["dataset_id"]
    _require(member is not None, "post_not_member")
    _require(member["inclusion_status"] == "included", "post_not_included")
    actual = [dict(r) for r in conn.execute("SELECT post_id,snapshot_id,inclusion_status FROM dataset_posts WHERE dataset_id=? AND post_id=?", (dataset_id, post_id))]
    _require(actual == [{k: member[k] for k in ("post_id", "snapshot_id", "inclusion_status")}])
    actual = [dict(r) for r in conn.execute("SELECT post_id,comment_id,observation_id FROM dataset_comments WHERE dataset_id=? AND post_id=? ORDER BY observation_id", (dataset_id, post_id))]
    expected = [{k: c[k] for k in ("post_id", "comment_id", "observation_id")} for c in sorted(selected,key=lambda c:c["observation_id"])]
    _require(actual == expected)
    post = _row(conn, "posts", "post_id", post_id)
    snapshot = _row(conn, "post_snapshots", "snapshot_id", member["snapshot_id"])
    _require(snapshot["post_id"] == post_id and builder._row_hash(post) == member["post_sha256"] and
             builder._row_hash(snapshot) == member["snapshot_sha256"])
    observations, identities = {}, {}
    for c in selected:
        o = _row(conn, "comment_observations", "observation_id", c["observation_id"])
        _require(o["post_id"] == post_id and o["comment_id"] == c["comment_id"] and
                 o["comment_level"] == c["comment_level"] and
                 builder._row_hash(o) == c["observation_sha256"])
        identity = None if o["comment_id"] is None else _row(conn, "comments", "comment_id", o["comment_id"])
        _require((builder._row_hash(identity) if identity is not None else None) == c["identity_sha256"])
        if identity is not None:
            _require(identity["post_id"] == post_id and identity["comment_level"] == o["comment_level"])
        observations[o["observation_id"]] = o
        identities[o["observation_id"]] = identity
    for c in selected:
        o, identity = observations[c["observation_id"]], identities[c["observation_id"]]
        _require(o["parent_observation_id"] == c["parent_observation_id"])
        if o["comment_level"] == 1:
            _require(c["dataset_parent_observation_id"] is None)
            continue
        original = _row(conn, "comment_observations", "observation_id", o["parent_observation_id"])
        parent = observations.get(c["dataset_parent_observation_id"])
        _require(original["post_id"] == post_id and original["comment_level"] == 1 and
                 original["collection_attempt_id"] == o["collection_attempt_id"] and
                 parent is not None and parent["post_id"] == post_id and parent["comment_level"] == 1)
        if original["comment_id"] is None:
            _require(original["observation_id"] == parent["observation_id"])
        else:
            _require(original["comment_id"] == parent["comment_id"])
        if identity is not None and identity["parent_comment_id"] is not None:
            _require(identity["parent_comment_id"] == original["comment_id"])
        if o["parent_source_comment_id"] is not None and original["comment_id"] is not None:
            parent_identity = _row(conn, "comments", "comment_id", original["comment_id"])
            _require(parent_identity["source_comment_id"] == o["parent_source_comment_id"])
    # Validate only attempts/raw artifacts used by this Post, once per artifact.
    checked = set()
    for observed in [snapshot, *observations.values()]:
        _require(observed["observed_at"] <= plan["selection_rules"]["observation_cutoff_at"])
        attempt = _row(conn, "collection_attempts", "attempt_id", observed["collection_attempt_id"])
        task = _row(conn, "collection_tasks", "task_id", attempt["task_id"])
        _require(task["run_id"] == d["source_run_id"] and task["post_id"] == post_id and
                 task["task_type"] == "feed_detail" and attempt["status"] in ("succeeded", "partial") and
                 attempt["finished_at"] is not None)
        artifacts = list(conn.execute("SELECT * FROM raw_artifacts WHERE attempt_id=?", (attempt["attempt_id"],)))
        _require(len(artifacts) == 1)
        artifact = dict(artifacts[0])
        _require(observed["raw_artifact_id"] is None or observed["raw_artifact_id"] == artifact["raw_artifact_id"])
        artifact_path = Path(artifact["file_path"]).resolve()
        _require(artifact_path.is_relative_to(Path(plan["source"]["data_dir"]) / "raw") and
                 artifact_path.name.startswith(f"attempt_{attempt['attempt_id']}_") and
                 artifact["artifact_type"] == "detail_response")
        if artifact["raw_artifact_id"] not in checked:
            expected_file = files.get(str(Path(artifact["file_path"]).resolve()))
            _require(expected_file is not None and expected_file["role"] in ("raw", "source_evidence"))
            actual_file = builder._file(artifact["file_path"], expected_file["role"])
            _require(actual_file == expected_file and actual_file["sha256"] == artifact["sha256"] and
                     (artifact["file_size_bytes"] is None or artifact["file_size_bytes"] == actual_file["bytes"]))
            checked.add(artifact["raw_artifact_id"])
    return d, plan, post, snapshot, selected, observations, identities


def _construct(bound):
    d, plan, post, s, selected, observations, identities = bound
    comments = []
    for c in sorted(selected, key=lambda item: item["observation_id"]):
        o, identity = observations[c["observation_id"]], identities[c["observation_id"]]
        parent = c["dataset_parent_observation_id"]
        status = "not_applicable" if o["comment_level"] == 1 else (
            "exact" if parent == o["parent_observation_id"] else "identity_mapped")
        comments.append(CommentContext(o["comment_id"], o["observation_id"], o["post_id"], o["content"],
            o["comment_level"], identity["parent_comment_id"] if identity else None,
            o["parent_source_comment_id"], o["parent_observation_id"], parent, status,
            o["collection_attempt_id"], o["observed_at"], o["source_path"], o["display_position"],
            _issues(content=o["content"], display_position=o["display_position"])))
    dataset = DatasetContext(d["dataset_id"], d["project_id"], d["source_run_id"], d["dataset_name"],
        d["version"], d["frozen_at"], d["manifest_sha256"], plan["selection_rules"]["rule_version"],
        plan["selection_rules"]["observation_cutoff_at"])
    return Context(dataset, PostContext(post["post_id"], s["snapshot_id"], post["source_platform"],
        post["source_post_id"], s["title"], s["description"], s["published_at"], s["published_at_raw"],
        s["observed_at"], tuple(comments), _issues(title=s["title"], body=s["description"])))


def _open(database):
    database = Path(database).resolve()
    _require(database.is_file() and database.name != "marketlens.db", "invalid_database_path")
    conn = connect(database, readonly=True)
    conn.execute("PRAGMA query_only=ON")
    conn.execute("BEGIN")
    return database, conn


def read_dataset_binding(database, dataset_id, *, data_dir, manifest_dir, expected_manifest_sha256=None):
    """Validate Dataset identity/Manifest/Run metadata, not all member content."""
    _require(type(dataset_id) is int and dataset_id > 0, "invalid_argument")
    database, conn = _open(database)
    try:
        d, _ = _binding(conn, database, Path(data_dir).resolve(), Path(manifest_dir).resolve(),
                        dataset_id, expected_manifest_sha256)
        return d
    except ContextReadError:
        raise
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        raise ContextReadError("dataset_verification_failed") from None
    finally:
        conn.close()


def _included_post_ids(conn, d, plan):
    """Frozen membership identities only; no text or media-file verification."""
    _require(builder._membership(conn, d['dataset_id']) == builder._expected(plan))
    _require(all(p['inclusion_status'] in ('included','detail_unavailable','type_mismatch') for p in plan['posts']))
    ids=tuple(sorted(p['post_id'] for p in plan['posts'] if p['inclusion_status']=='included'))
    _require(len(ids)==len(set(ids)))
    included=set(ids)
    _require(all(c['post_id'] in included for c in plan['comments']))
    # Exclude missing details; verify the referenced Snapshot owns that Post.
    actual=[tuple(r) for r in conn.execute('''SELECT p.post_id,p.snapshot_id FROM dataset_posts p
        JOIN post_snapshots s ON s.snapshot_id=p.snapshot_id AND s.post_id=p.post_id
        WHERE p.dataset_id=? AND p.inclusion_status='included' ORDER BY p.post_id''',(d['dataset_id'],))]
    expected=sorted((p['post_id'],p['snapshot_id']) for p in plan['posts'] if p['inclusion_status']=='included')
    _require(actual==expected)
    return ids


def read_dataset_membership(database, dataset_id, *, data_dir, manifest_dir, expected_manifest_sha256=None):
    """Return bound Dataset metadata and included Post IDs in one read view.

    Sampling must still use the Post Reader on the selected batch. This is not
    a substitute for the session's complete Dataset Text Preflight.
    """
    _require(type(dataset_id) is int and dataset_id>0,'invalid_argument')
    database,conn=_open(database)
    try:
        d,plan=_binding(conn,database,Path(data_dir).resolve(),Path(manifest_dir).resolve(),
                        dataset_id,expected_manifest_sha256)
        return d,_included_post_ids(conn,d,plan)
    except ContextReadError:raise
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error):
        raise ContextReadError('dataset_verification_failed') from None
    finally:conn.close()


def _read_contexts(database, dataset_id, post_ids, *, data_dir, manifest_dir,
                  expected_manifest_sha256=None, timings: MutableMapping[str, float] | None = None):
    """Shared batch implementation; None selects the Dataset preflight scope.

    Explicit batches read/hash no unrelated Snapshot/Observation. Preflight
    additionally checks all membership metadata. Historical parents may be consulted, but
    their old text is never substituted into the returned frozen Context.
    """
    start = perf_counter()
    conn = None
    stage = "dataset_verification_failed"
    try:
        ids = None if post_ids is None else tuple(post_ids)
        _require(type(dataset_id) is int and dataset_id > 0 and
                 (ids is None or (all(type(i) is int and i > 0 for i in ids) and
                                  len(set(ids)) == len(ids))), "invalid_argument")
        database, conn = _open(database)
        d, plan = _binding(conn, database, Path(data_dir).resolve(), Path(manifest_dir).resolve(),
                           dataset_id, expected_manifest_sha256)
        if timings is not None:
            timings["verification_seconds"] = perf_counter() - start
        stage = "context_integrity_error"
        if ids is None:
            # Dataset-wide membership metadata, including excluded candidates.
            # The same transaction/binder below verifies every included text.
            ids = _included_post_ids(conn,d,plan)
            for p in plan["posts"]:
                if p["inclusion_status"] != "included":
                    _require(builder._row_hash(_row(conn, "posts", "post_id", p["post_id"])) == p["post_sha256"])
        members = {}
        comments = {i: [] for i in ids}
        for member in plan["posts"]:
            if member["post_id"] in comments:
                _require(member["post_id"] not in members)
                members[member["post_id"]] = member
        for comment in plan["comments"]:
            if comment["post_id"] in comments:
                comments[comment["post_id"]].append(comment)
        bind_start = perf_counter()
        files = {f["path"]: f for f in plan["files"]}
        bound = [_bind(conn, d, plan, i, members.get(i), comments[i], files) for i in ids]
        if timings is not None:
            timings["binding_seconds"] = perf_counter() - bind_start
        construct_start = perf_counter()
        result = tuple(_construct(b) for b in bound)
        if timings is not None:
            timings["construction_seconds"] = perf_counter() - construct_start
        return result, d, plan
    except ContextReadError:
        raise
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        raise ContextReadError(stage) from None
    finally:
        if conn is not None:
            conn.close()
        if timings is not None:
            timings["total_seconds"] = perf_counter() - start


def read_contexts(database, dataset_id, post_ids, *, data_dir, manifest_dir,
                  expected_manifest_sha256=None, timings=None):
    """Verify an explicit Post batch in one read transaction, without an audit."""
    _require(post_ids is not None, "invalid_argument")
    return _read_contexts(database, dataset_id, post_ids, data_dir=data_dir,
        manifest_dir=manifest_dir, expected_manifest_sha256=expected_manifest_sha256, timings=timings)[0]


def preflight_dataset_text(database, dataset_id, *, data_dir, manifest_dir,
                           expected_manifest_sha256=None, timings=None):
    """Batch-check all frozen text and membership; never inspect image files.

    Returns only compact title metadata, not a persistent verification token.
    It shares the exact Post binder/constructor with read_contexts(). Ordinary
    Post reads still validate their own evidence regardless of a UI preflight.
    """
    contexts, d, plan = _read_contexts(database, dataset_id, None, data_dir=data_dir,
        manifest_dir=manifest_dir, expected_manifest_sha256=expected_manifest_sha256, timings=timings)
    return dict(dataset=d, titles={c.post.post_id: c.post.title for c in contexts},
                post_count=len(contexts), comment_count=sum(len(c.post.comments) for c in contexts),
                candidate_count=len(plan["posts"]), verification="dataset_text_preflight")


def read_context(database, dataset_id, post_id, *, data_dir, manifest_dir,
                 expected_manifest_sha256=None, timings=None) -> Context:
    """Verify and return one frozen Post; never performs a Dataset audit."""
    return read_contexts(database, dataset_id, (post_id,), data_dir=data_dir,
                         manifest_dir=manifest_dir, expected_manifest_sha256=expected_manifest_sha256,
                         timings=timings)[0]
