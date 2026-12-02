"""Report progress for this process. Progress updates never approve actions or retries."""
from contextlib import contextmanager
from contextvars import ContextVar

from app.media_libraries import valid_library_name

PHASES = {
    'starting': 'Starting scan',
    'inventory': 'Inspecting media folders',
    'jellyfin': 'Checking Jellyfin protection',
    'arr': 'Checking Radarr / Sonarr records',
    'planning': 'Evaluating lifecycle decisions',
    'revalidation': 'Rechecking inventory',
    'execution': 'Applying verified actions',
    'saving': 'Saving recorded results',
}
_sink = ContextVar('scan_progress_sink', default=None)


@contextmanager
def observe(callback):
    token = _sink.set(callback)
    try:
        yield
    finally:
        _sink.reset(token)


def emit(phase, *, checked=None, total=None, library=None):
    if phase not in PHASES or (library is not None and not valid_library_name(library)):
        return
    if any(value is not None and (type(value) is not int or not 0 <= value <= 100000)
           for value in (checked, total)):
        return
    if checked is not None and total is not None and checked > total:
        return
    callback = _sink.get()
    if callback is not None:
        try:
            callback(dict(phase=phase, label=PHASES[phase], checked=checked, total=total, library=library))
        except Exception:
            pass  # Progress reporting must not change the scan result.
