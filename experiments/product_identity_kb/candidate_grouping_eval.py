"""Compatibility import for marketlens.batch.evidence_projection."""
import sys

from marketlens.batch import evidence_projection

sys.modules[__name__] = evidence_projection
