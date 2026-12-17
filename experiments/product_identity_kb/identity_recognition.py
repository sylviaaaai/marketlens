"""Compatibility import for marketlens.knowledge.identity.identity_recognition."""
import sys

from marketlens.knowledge.identity import identity_recognition

sys.modules[__name__] = identity_recognition
