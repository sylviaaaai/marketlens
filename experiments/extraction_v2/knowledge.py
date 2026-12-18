"""Compatibility import for marketlens.extraction.knowledge."""
import sys

from marketlens.extraction import knowledge

sys.modules[__name__] = knowledge
