"""Human-only Stage B semantics; no model predictions or UI dependencies."""

from .schema import SCHEMA_VERSION, StageBError, empty_annotations
from .service import StageBService

__all__ = ['SCHEMA_VERSION', 'StageBError', 'StageBService', 'empty_annotations']
