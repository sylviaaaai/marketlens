from importlib import import_module
from pathlib import Path

from marketlens.batch import dataset, mvp_analysis
from marketlens.batch.store import PROJECT
from marketlens.extraction import fusion, inputs, validation


def test_extraction_modules_load_without_legacy_packages(forbid_legacy_imports):
    for name in ("fusion", "identity", "inputs", "knowledge", "run", "schema", "validation"):
        module = import_module(f"marketlens.extraction.{name}")
        assert Path(module.__file__) == PROJECT / "marketlens" / "extraction" / f"{name}.py"


def test_formal_extraction_pins_resolve_to_the_runtime_package():
    cfg = mvp_analysis.settings("粉底液")
    assert cfg["extraction_version"] == fusion.C2_R1_VERSION
    assert cfg["validator_sha256"] == dataset.file_sha(Path(validation.__file__))
    pins = cfg["knowledge_code_sha256"]
    for module in (fusion, inputs):
        path = Path(module.__file__)
        assert pins[path.relative_to(PROJECT).as_posix()] == dataset.file_sha(path)
    assert all(not name.startswith("experiments/extraction_v2/") for name in pins)


def test_historical_scoped_signature_uses_the_same_input_digest():
    cfg = dataset.config(extraction_version=fusion.C2_R1_VERSION, separate_post=True)
    pins = cfg["knowledge_code_sha256"]
    old_pins = dict(pins)
    old_pins["experiments/extraction_v2/inputs.py"] = old_pins.pop("marketlens/extraction/inputs.py")
    assert dataset.extraction_signature(cfg) == dataset.extraction_signature(
        dict(cfg, knowledge_code_sha256=old_pins)
    )
