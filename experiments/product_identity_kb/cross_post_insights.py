"""Compatibility import for marketlens.batch.cross_post_insights."""
import sys

from marketlens.batch import cross_post_insights

sys.modules[__name__] = cross_post_insights
