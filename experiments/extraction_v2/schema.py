"""Compatibility import for marketlens.extraction.schema."""
import sys

from marketlens.extraction import schema

sys.modules[__name__] = schema
