"""Compatibility import for marketlens.extraction.inputs."""
import sys

from marketlens.extraction import inputs

sys.modules[__name__] = inputs
