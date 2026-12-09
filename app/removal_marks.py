"""A local list of titles the administrator chose to remove, kept by the auditor itself.

A marked title is treated exactly like one tagged `not-at-all` in Jellyfin: the next live scan selects a
Waiting title for Holding (Leaving Soon). The normal Holding and Removal timers, every protection (keep tag,
favorite, protection list) and the separate deletion consent still apply, and a protected title always
wins. Nothing is written to Jellyfin, Radarr or Sonarr, and marking moves and deletes nothing itself.

A missing file means nothing is marked. An unreadable or damaged file raises MarksUnavailable; callers
treat that as "nothing is marked", which can only make the lifecycle do less.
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

MARKS_FILE = Path(os.environ.get('REMOVAL_MARKS_FILE', '/app/logs/removal_marks.json'))
MAX_TITLES = 2000
NOTE_LIMIT = 200

_thread_lock = threading.Lock()
_cache = {'identity': None, 'entries': {}}


class MarksUnavailable(Exception):
    """The removal list exists but cannot be trusted."""


class MarksRefused(Exception):
    """args[0] is a stable reason code."""


def entry_id(pair):
    return hashlib.sha256('\0'.join(str(part) for part in pair).encode('utf-8')).hexdigest()[:16]


def _identity():
    info = MARKS_FILE.stat()
    return (info.st_ino, info.st_size, info.st_mtime_ns)


def _read():
    try:
        identity = _identity()
    except FileNotFoundError:
        return {}
    except OSError:
        raise MarksUnavailable() from None
    if _cache['identity'] == identity:
        return _cache['entries']
    try:
        data = json.loads(MARKS_FILE.read_text(encoding='utf-8'))
        rows = data['titles']
        if data.get('version') != 1 or not isinstance(rows, list) or len(rows) > MAX_TITLES:
            raise ValueError
        entries = {}
        for row in rows:
            library, title = row['library'], row['title']
            if (not valid_library_name(library) or not isinstance(title, str) or not title
                    or title != title.strip() or '/' in title or any(ord(c) < 32 or ord(c) == 127 for c in title)):
                raise ValueError
            season = row.get('season')
            if season is not None and (type(season) is not int or not 1 <= season <= 99):
                raise ValueError
            action = row.get('action', 'remove')
            if action not in ('remove', 'restore') or (action == 'restore' and season is None):
                raise ValueError
            key = (library, title, season)
            if key in entries:
                raise ValueError
            entries[key] = {'library': library, 'title': title, 'season': season, 'action': action, 'added_at': str(row['added_at']),
                            'added_by': str(row['added_by'])[:80], 'note': str(row.get('note', ''))[:NOTE_LIMIT]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise MarksUnavailable() from None
    _cache.update(identity=identity, entries=entries)
    return entries


def marked_pairs():
    """(library, title folder) pairs currently marked. Raises MarksUnavailable if the list cannot be trusted."""
    with _thread_lock:
        return frozenset((library, title) for library, title, season in _read() if season is None)


def marked_seasons(library, title):
    """Season numbers marked for removal in one show. Raises MarksUnavailable if the list cannot be trusted."""
    with _thread_lock:
        return frozenset(season for (lib, name, season), row in _read().items()
                         if season is not None and (lib, name) == (library, title) and row['action'] == 'remove')


def restore_seasons(library, title):
    """Season numbers the administrator asked to return to the show. Raises MarksUnavailable if untrusted."""
    with _thread_lock:
        return frozenset(season for (lib, name, season), row in _read().items()
                         if season is not None and (lib, name) == (library, title) and row['action'] == 'restore')


def any_season_marks(library, title):
    """True if any season of the show has a remove or restore mark."""
    with _thread_lock:
        return any(season is not None and (lib, name) == (library, title) for (lib, name, season) in _read())


def is_marked(media_key):
    """True if a tracking key (bare folder, TV/folder or Name/folder) names a marked title."""
    try:
        pair = split_media_key(media_key)
    except ValueError:
        pair = None
    with _thread_lock:
        entries = _read()  # Always read, so a damaged list is reported even for an odd key.
        return pair is not None and (*pair, None) in entries


def entries():
    """Marked titles, oldest first, each with an opaque id."""
    with _thread_lock:
        rows = [{'id': entry_id(key), **row} for key, row in _read().items()]
    return sorted(rows, key=lambda row: (row['added_at'], row['library'], row['title']))


@contextmanager
def _locked():
    with _thread_lock:
        try:
            MARKS_FILE.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(MARKS_FILE) + '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError:
            raise MarksRefused('store_unavailable') from None
        try:
            yield
        finally:
            os.close(fd)


def _write(current):
    rows = [{'library': row['library'], 'title': row['title'], 'season': row['season'], 'action': row['action'], 'added_at': row['added_at'],
             'added_by': row['added_by'], 'note': row['note']} for row in current.values()]
    tmp = MARKS_FILE.with_name(MARKS_FILE.name + '.tmp')
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump({'version': 1, 'titles': rows}, handle, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, MARKS_FILE)
    except OSError:
        raise MarksRefused('store_unavailable') from None


def _current_for_update():
    try:
        return dict(_read())
    except MarksUnavailable:
        raise MarksRefused('mark_list_unreadable') from None


def add(library, title, *, by, note='', season=None, action='remove'):
    """Mark a title (or, with `season`, one TV season) for removal. Returns True if it was newly added, False if it was already marked."""
    if not valid_library_name(library) or not isinstance(title, str) or not title or title != title.strip() \
            or '/' in title or any(ord(c) < 32 or ord(c) == 127 for c in title) or len(title) > 255:
        raise MarksRefused('invalid_params')
    if season is not None and (type(season) is not int or not 1 <= season <= 99):
        raise MarksRefused('invalid_params')
    if action not in ('remove', 'restore') or (action == 'restore' and season is None):
        raise MarksRefused('invalid_params')
    key = (library, title, season)
    with _locked():
        current = _current_for_update()
        if key in current and current[key]['action'] == action:
            return False
        current.pop(key, None)  # The latest choice for a season replaces the earlier one.
        if len(current) >= MAX_TITLES:
            raise MarksRefused('mark_list_full')
        current[key] = {'library': library, 'title': title, 'season': season, 'action': action, 'added_at': datetime.now(timezone.utc).isoformat(),
                        'added_by': str(by)[:80], 'note': ' '.join(str(note or '').split())[:NOTE_LIMIT]}
        _write(current)
        return True


def clear_season(library, title, season, action):
    """Drop one season mark once it has been acted on. Returns True if there was one."""
    with _thread_lock:
        row = _read().get((library, title, season))
    if row is None or row['action'] != action:
        return False  # Nothing to clear: do not touch the lock or the file.
    with _locked():
        current = _current_for_update()
        row = current.get((library, title, season))
        if row is None or row['action'] != action:
            return False
        del current[(library, title, season)]
        _write(current)
        return True


def remove(identifier):
    """Unmark by entry id. Returns the removed entry, or None if there was none."""
    with _locked():
        current = _current_for_update()
        key = next((key for key in current if entry_id(key) == identifier), None)
        if key is None:
            return None
        removed = current.pop(key)
        _write(current)
        return removed
