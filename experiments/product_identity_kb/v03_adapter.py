"""Compatibility import for marketlens.knowledge.identity.v03_adapter."""
import sys

from marketlens.knowledge.identity import v03_adapter

sys.modules[__name__] = v03_adapter
