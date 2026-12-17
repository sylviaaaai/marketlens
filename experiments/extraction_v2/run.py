"""Compatibility import for marketlens.extraction.run."""
import sys

from marketlens.extraction import run

sys.modules[__name__] = run
