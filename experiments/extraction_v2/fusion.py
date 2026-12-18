"""Compatibility import for marketlens.extraction.fusion."""
import sys

from marketlens.extraction import fusion

sys.modules[__name__] = fusion
