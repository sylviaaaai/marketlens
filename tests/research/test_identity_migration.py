import hashlib
from importlib import import_module
from pathlib import Path
import sqlite3

import pytest

from marketlens.batch import dataset, mvp_analysis, public_identity, store
from marketlens.knowledge.identity import KnowledgeBase, identity_recognition, storage, v03_adapter


def test_identity_modules_load_without_legacy_packages(forbid_legacy_imports):
    for name in ("storage", "service", "brand_evidence", "v03_adapter", "identity_recognition"):
        module = import_module(f"marketlens.knowledge.identity.{name}")
        assert Path(module.__file__) == store.PROJECT / "marketlens" / "knowledge" / "identity" / f"{name}.py"
    assert KnowledgeBase.__module__ == "marketlens.knowledge.identity.service"


def test_identity_resources_move_without_changing_the_database_boundary(tmp_path):
    legacy = store.PROJECT / "experiments/product_identity_kb"
    assert storage.ROOT == legacy
    assert storage.EXPERIMENT_ROOT == legacy / "runs"
    assert store.DEFAULT_ROOT == legacy / "runs/foundation_batch_v1"
    assert store.MVP_ROOT == store.PROJECT / "local_data/marketlens/analysis"
    cfg = mvp_analysis.settings("粉底液")
    assert not cfg["secondary_identity"] and cfg["identity_max_calls"] == 0
    assert cfg["adapter_sha256"] == dataset.file_sha(Path(v03_adapter.__file__))
    prompt = identity_recognition.PROMPT
    assert prompt.parent == store.PROJECT / "marketlens/knowledge/identity"
    assert cfg["identity_version"]["prompt_sha256"] == dataset.file_sha(prompt)

    outside = tmp_path / "outside.db"
    with pytest.raises(ValueError, match="experiment_path_outside_isolated_runs"):
        KnowledgeBase.create_experiment(outside, provenance={"run_id": "fixture", "input_sha256": "fixed"})
    assert not outside.exists()


def test_identity_public_seed_reopens_without_reimporting(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "EXPERIMENT_ROOT", tmp_path)
    db = tmp_path / "experiment.db"
    seed_digest = dataset.file_sha(public_identity.PUBLIC_SEED)
    public_identity.import_public_seed(db, seed_digest)
    original = hashlib.sha256(db.read_bytes()).hexdigest()
    reopened = public_identity.import_public_seed(db, seed_digest)

    with storage.connection(reopened.path) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT count(*) FROM entities").fetchone()[0] > 0
        assert conn.execute("SELECT count(*) FROM events WHERE operation_key = ?", (public_identity.MARKER,)).fetchone()[0] == 1

    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        with storage.connection(reopened.path, write=True) as conn:
            conn.execute("UPDATE entities SET name = name")
    assert hashlib.sha256(db.read_bytes()).hexdigest() == original
