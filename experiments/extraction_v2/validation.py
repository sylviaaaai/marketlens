"""Compatibility import for marketlens.extraction.validation."""
import sys

from marketlens.extraction import validation

sys.modules[__name__] = validation
