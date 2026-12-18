from types import SimpleNamespace

import pytest

from marketlens.batch import mvp_analysis, store
from marketlens.collection.locking import single_writer
from marketlens.database import paths
from marketlens.knowledge.identity import KnowledgeBase, storage


@pytest.fixture
def roots(tmp_path, monkeypatch):
    preferred = tmp_path / "local_data/marketlens/analysis"
    legacy = tmp_path / "experiments/product_identity_kb/runs/formal_mvp"
    monkeypatch.setattr(paths, "MVP_ROOT", preferred)
    monkeypatch.setattr(paths, "LEGACY_MVP_ROOT", legacy)
    monkeypatch.setattr(storage, "ROOT", legacy.parent.parent)
    monkeypatch.setattr(storage, "EXPERIMENT_ROOT", legacy.parent)
    monkeypatch.delenv("MARKETLENS_MVP_BATCH_ROOT", raising=False)
    return preferred, legacy


def test_fresh_lookup_and_missing_history_do_not_create_a_ledger(roots):
    preferred, legacy = roots
    assert store.mvp_root() == preferred
    assert mvp_analysis.analysis_history({"key": "missing", "run_id": 1}) == []
    with pytest.raises(ValueError, match="run_not_found"):
        mvp_analysis.task("missing")
    assert not preferred.exists() and not legacy.exists()


def test_existing_legacy_directory_takes_precedence(roots, monkeypatch):
    preferred, legacy = roots
    ledger = store.Store(legacy).path
    ledger_bytes = ledger.read_bytes()
    assert store.mvp_root() == legacy and not preferred.exists()
    preferred.mkdir(parents=True)
    assert store.mvp_root() == legacy
    monkeypatch.setenv("MARKETLENS_MVP_BATCH_ROOT", str(preferred))
    assert store.mvp_root() == preferred
    monkeypatch.setenv("MARKETLENS_MVP_BATCH_ROOT", str(legacy))
    assert store.mvp_root() == legacy
    assert ledger.read_bytes() == ledger_bytes
    assert not (preferred / "tasks.db").exists()


def test_invalid_legacy_path_refuses_to_fall_back(roots):
    preferred, legacy = roots
    legacy.parent.mkdir(parents=True)
    legacy.touch()
    with pytest.raises(ValueError, match="legacy_analysis_path_is_not_a_directory"):
        store.mvp_root()
    assert not preferred.exists()


def test_formal_identity_store_accepts_only_the_selected_formal_root(roots, tmp_path, monkeypatch):
    preferred, legacy = roots
    monkeypatch.setattr(storage, "tempfile", SimpleNamespace(gettempdir=lambda: str(tmp_path / "synthetic")))
    provenance = {"run_id": "fixture", "input_sha256": "fixed"}
    kb = KnowledgeBase.create_experiment(preferred / "task/experiment.db", provenance=provenance)
    assert KnowledgeBase(kb.path).mode == "experiment"
    for outside in (preferred.parent / "analysis-extra", tmp_path / "elsewhere"):
        target = outside / "experiment.db"
        with pytest.raises(ValueError, match="experiment_path_outside_isolated_runs"):
            KnowledgeBase.create_experiment(target, provenance=provenance)
        with pytest.raises(ValueError, match="isolated_database_required"):
            KnowledgeBase(target)
        assert not target.exists()

    custom = tmp_path / "configured"
    monkeypatch.setenv("MARKETLENS_MVP_BATCH_ROOT", str(custom))
    assert store.mvp_root() == custom
    custom_db = KnowledgeBase.create_experiment(custom / "task/experiment.db", provenance=provenance)
    assert KnowledgeBase(custom_db.path).mode == "experiment"
    with pytest.raises(ValueError, match="isolated_database_required"):
        KnowledgeBase(kb.path)
    old_db = KnowledgeBase.create_experiment(legacy / "old/experiment.db", provenance=provenance)
    assert KnowledgeBase(old_db.path).mode == "experiment"


def test_analysis_directory_locks_are_independent(roots):
    preferred, legacy = roots
    with single_writer(legacy):
        with pytest.raises(OSError):
            with single_writer(legacy):
                pytest.fail("same-root lock unexpectedly acquired")
        with single_writer(preferred):
            assert (preferred / "collector.lock").is_file()
    with single_writer(legacy):
        assert (legacy / "collector.lock").is_file()
