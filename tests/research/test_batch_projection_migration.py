from copy import deepcopy
from importlib import import_module
from pathlib import Path

from marketlens.batch import cross_post_insights, dataset, evidence_projection, mvp_analysis
from marketlens.batch.store import PROJECT
from marketlens.knowledge.identity import KnowledgeBase, storage


def test_projection_compatibility_and_runtime_pins():
    for former, current in (
        ("candidate_grouping_eval", evidence_projection),
        ("cross_post_insights", cross_post_insights),
    ):
        assert import_module(f"experiments.product_identity_kb.{former}") is current
    cfg = mvp_analysis.settings("粉底液")
    for module in (evidence_projection, cross_post_insights):
        path = Path(module.__file__)
        assert cfg["batch_code_sha256"][path.relative_to(PROJECT).as_posix()] == dataset.file_sha(path)
    assert "experiments/product_identity_kb/candidate_grouping_eval.py" not in cfg["knowledge_code_sha256"]


def test_tentative_group_deduplicates_claims_without_changing_original_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "EXPERIMENT_ROOT", tmp_path)
    kb = KnowledgeBase.create_experiment(tmp_path / "experiment.db",
                                         provenance={"run_id": "synthetic", "input_sha256": "fixed"})
    category, surface, namespace = "粉底液", "星光简称", "experiment:fixture"
    brand = kb.register_candidate("合成星牌", "brand", evidence="synthetic")
    family = kb.register_candidate("星光", "family", parent_id=brand, category=category, evidence="synthetic")
    product = kb.register_candidate("星光粉底液", "product", parent_id=family, category=category, evidence="synthetic")
    for uid in (family, product):
        kb.register_alias(surface, uid, brand_scope=brand, category_scope=category, evidence="synthetic", rule_version="fixture")
    mention = kb.import_mention(namespace, "fixed", "reply", surface, f"{surface}用起来很服帖。",
                                brand_id=brand, category=category)
    groups = kb.discover_candidate_groups()
    assert len(groups) == 1 and set(groups[0]["members"]) == {family, product}
    assert kb.classify_mention(mention)["classification"] == "tentative_group"
    with storage.connection(kb.path, write=True) as conn:
        conn.execute("INSERT INTO experiment_sources VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (namespace, "reply", "comment", "reply", storage.digest(surface), None, "{}"))
    fact = dict(mention_id=mention, entity_id=None, reasons=["identity_unresolved"], raw_target={"surface": surface},
                mention={"surface": surface}, claim={"aspect": "服帖", "sentiment": "positive", "kind": "opinion"},
                identity_status="unresolved", bucket="quarantine", surface=surface, claim_key="claim",
                post_id="post", source_id="reply")
    occurrences = [dict(mention_id=mention, entity_id=None, post_id="post", surface=surface)]
    data = dict(facts=[fact, deepcopy(fact)], mention_occurrences=occurrences)
    before = deepcopy(data)
    result = evidence_projection.project_evidence(kb, data, category)
    assert data == before
    [summary] = result["products"]
    assert summary["entity_id"] == groups[0]["group_id"]
    assert summary["brand_id"] == brand and summary["is_tentative_group"]
    assert summary["valid_claim_count"] == summary["source_count"] == 1
    assert summary["sentiments"] == {"positive": 1}
    [occurrence] = result["mention_occurrences"]
    assert occurrence["parent_source_id"] == "comment" and occurrence["text"] == f"{surface}用起来很服帖。"
