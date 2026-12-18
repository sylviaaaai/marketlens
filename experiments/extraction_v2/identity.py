"""Compatibility import for marketlens.extraction.identity."""
import sys

from marketlens.extraction import identity

sys.modules[__name__] = identity
