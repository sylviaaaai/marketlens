"""Resolve the formal analysis directory without creating or migrating data."""
import os
from pathlib import Path


PROJECT = Path(__file__).resolve().parents[2]
LEGACY_IDENTITY_ROOT = PROJECT / "experiments/product_identity_kb"
LEGACY_MVP_ROOT = LEGACY_IDENTITY_ROOT / "runs/formal_mvp"
MVP_ROOT = PROJECT / "local_data/marketlens/analysis"


def mvp_root():
    """Respect explicit configuration, then preserve any existing legacy directory."""
    configured = os.environ.get("MARKETLENS_MVP_BATCH_ROOT")
    if configured:
        return Path(configured).resolve()
    try:
        LEGACY_MVP_ROOT.lstat()
    except FileNotFoundError:
        return MVP_ROOT.resolve()
    legacy = LEGACY_MVP_ROOT.resolve(strict=True)
    if not legacy.is_dir():
        raise ValueError("legacy_analysis_path_is_not_a_directory")
    return legacy
