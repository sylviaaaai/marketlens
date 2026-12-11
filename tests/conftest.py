"""Release tests use synthetic inputs and forbid live socket connections."""
import sys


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
