"""Release tests use synthetic inputs and forbid live socket connections."""
from importlib.abc import MetaPathFinder
import sys

import pytest


def _offline_audit(event, _):
    if event not in ('socket.connect', 'socket.getaddrinfo'):
        return
    frame = sys._getframe(1)
    while frame:
        if frame.f_code.co_name == 'socketpair' and frame.f_globals.get('__name__') == 'socket':
            return  # Python's Windows asyncio self-pipe.
        frame = frame.f_back
    raise AssertionError('Release tests may not use an external service')


sys.addaudithook(_offline_audit)


class _NoLegacyImports(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition(".")[0] in {"experiments", "scripts"}:
            raise AssertionError(f"Unexpected legacy source import: {fullname}")
        return None


@pytest.fixture
def forbid_legacy_imports(monkeypatch):
    assert all(name.partition(".")[0] not in {"experiments", "scripts"} for name in sys.modules)
    monkeypatch.setattr(sys, "meta_path", [_NoLegacyImports(), *sys.meta_path])
