"""Compatibility import for marketlens.knowledge.identity.service."""
import sys

from marketlens.knowledge.identity import service

sys.modules[__name__] = service
