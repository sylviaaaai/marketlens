"""Compatibility import for marketlens.knowledge.identity.storage."""
import sys

from marketlens.knowledge.identity import storage

sys.modules[__name__] = storage
