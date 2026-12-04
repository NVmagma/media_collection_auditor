"""A local list of titles the lifecycle must never delete, kept by the auditor itself.

A listed title is treated exactly like one carrying the Jellyfin keep-forever tag: it is selected for
Keep, never deleted, and its TV seasons are preserved. Nothing is written to Jellyfin, Radarr or Sonarr.
Protecting only ever makes the lifecycle more cautious, so an assistant may add titles; removing one is
an administrator action in the dashboard.

A missing file means nothing is protected. An unreadable or damaged file raises ProtectionUnavailable,
and callers must then refuse to move or delete anything rather than guess.
"""
import fcntl
import hashlib
import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.media_libraries import split_media_key, valid_library_name

PROTECTED_FILE = Path(os.environ.get('PROTECTED_TITLES_FILE', '/app/logs/protected_titles.json'))
MAX_TITLES = 2000
NOTE_LIMIT = 200

_thread_lock = threading.Lock()
_cache = {'identity': None, 'entries': {}}


class ProtectionUnavailable(Exception):
    """The protection list exists but cannot be trusted."""


class ProtectionRefused(Exception):
    """args[0] is a stable reason code."""


def entry_id(pair):
    return hashlib.sha256('\0'.join(pair).encode('utf-8')).hexdigest()[:16]


def _identity():
    info = PROTECTED_FILE.stat()
    return (info.st_ino, info.st_size, info.st_mtime_ns)


def _read():
    try:
        identity = _identity()
    except FileNotFoundError:
        return {}
    except OSError:
        raise ProtectionUnavailable() from None
    if _cache['identity'] == identity:
        return _cache['entries']
    try:
        data = json.loads(PROTECTED_FILE.read_text(encoding='utf-8'))
        rows = data['titles']
        if data.get('version') != 1 or not isinstance(rows, list) or len(rows) > MAX_TITLES:
            raise ValueError
        entries = {}
        for row in rows:
            library, title = row['library'], row['title']
            if (not valid_library_name(library) or not isinstance(title, str) or not title
                    or title != title.strip() or '/' in title or any(ord(c) < 32 or ord(c) == 127 for c in title)):
                raise ValueError
            key = (library, title)
            if key in entries:
                raise ValueError
            entries[key] = {'library': library, 'title': title, 'added_at': str(row['added_at']),
                            'added_by': str(row['added_by'])[:80], 'note': str(row.get('note', ''))[:NOTE_LIMIT]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ProtectionUnavailable() from None
    _cache.update(identity=identity, entries=entries)
    return entries


def protected_pairs():
    """(library, title folder) pairs currently protected. Raises ProtectionUnavailable if the list cannot be trusted."""
    with _thread_lock:
        return frozenset(_read())


def is_protected(media_key):
    """True if a tracking key (bare folder, TV/folder or Name/folder) names a protected title."""
    try:
        pair = split_media_key(media_key)
    except ValueError:
        pair = None
    with _thread_lock:
        entries = _read()  # Always read, so a damaged list is reported even for an odd key.
        return pair in entries


def entries():
    """Protected titles, oldest first, each with an opaque id."""
    with _thread_lock:
        rows = [{'id': entry_id(key), **row} for key, row in _read().items()]
    return sorted(rows, key=lambda row: (row['added_at'], row['library'], row['title']))


@contextmanager
def _locked():
    with _thread_lock:
        try:
            PROTECTED_FILE.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(PROTECTED_FILE) + '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError:
            raise ProtectionRefused('store_unavailable') from None
        try:
            yield
        finally:
            os.close(fd)


def _write(current):
    rows = [{'library': row['library'], 'title': row['title'], 'added_at': row['added_at'],
             'added_by': row['added_by'], 'note': row['note']} for row in current.values()]
    tmp = PROTECTED_FILE.with_name(PROTECTED_FILE.name + '.tmp')
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump({'version': 1, 'titles': rows}, handle, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, PROTECTED_FILE)
    except OSError:
        raise ProtectionRefused('store_unavailable') from None


def _current_for_update():
    try:
        return dict(_read())
    except ProtectionUnavailable:
        raise ProtectionRefused('protection_list_unreadable') from None


def add(library, title, *, by, note=''):
    """Protect a title. Returns True if it was newly added, False if it was already protected."""
    if not valid_library_name(library) or not isinstance(title, str) or not title or title != title.strip() \
            or '/' in title or any(ord(c) < 32 or ord(c) == 127 for c in title) or len(title) > 255:
        raise ProtectionRefused('invalid_params')
    key = (library, title)
    with _locked():
        current = _current_for_update()
        if key in current:
            return False
        if len(current) >= MAX_TITLES:
            raise ProtectionRefused('protection_list_full')
        current[key] = {'library': library, 'title': title, 'added_at': datetime.now(timezone.utc).isoformat(),
                        'added_by': str(by)[:80], 'note': ' '.join(str(note or '').split())[:NOTE_LIMIT]}
        _write(current)
        return True


def remove(identifier):
    """Remove protection by entry id. Returns the removed entry, or None if there was none."""
    with _locked():
        current = _current_for_update()
        key = next((key for key in current if entry_id(key) == identifier), None)
        if key is None:
            return None
        removed = current.pop(key)
        _write(current)
        return removed
