"""Requests an assistant can make, and the audit trail of what happened to each.

A request is stored first and acted on only by the module that owns its kind. Direct requests run
immediately; the rest stay pending until an administrator approves or denies them in the dashboard.
The store is a small bounded JSON file. Every state change is also appended to a JSON Lines audit
log that never records credentials.
"""
import fcntl
import json
import os
import re
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

REQUESTS_FILE = Path(os.environ.get('ACTION_REQUESTS_FILE', '/app/logs/action_requests.json'))
AUDIT_FILE = Path(os.environ.get('ACTION_AUDIT_FILE', '/app/logs/action_audit.jsonl'))

PENDING_TTL = timedelta(hours=12)
EXECUTING_TTL = timedelta(minutes=10)
MAX_RECORDS = 200
MAX_PENDING = 10
MAX_PER_HOUR = 30
NOTE_LIMIT = 200
STATUSES = ('pending', 'executing', 'executed', 'refused', 'denied', 'expired', 'unknown')
ID_PATTERN = re.compile(r'[0-9a-f]{32}')

_thread_lock = threading.Lock()


class ActionRefused(Exception):
    """args[0] is a stable reason code."""


def _now():
    return datetime.now(timezone.utc)


def clean_note(value):
    """A short single-line note for the approver. Never trusted as markup."""
    if value is None:
        return ''
    if not isinstance(value, str):
        raise ActionRefused('invalid_params')
    return ' '.join(''.join(char if ord(char) >= 32 and ord(char) != 127 else ' ' for char in value).split())[:NOTE_LIMIT]


@contextmanager
def _locked():
    """Serialize readers and writers across threads and processes."""
    with _thread_lock:
        try:
            REQUESTS_FILE.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(REQUESTS_FILE) + '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError:
            raise ActionRefused('store_unavailable') from None
        try:
            yield
        finally:
            os.close(fd)


def _load():
    try:
        data = json.loads(REQUESTS_FILE.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        raise ActionRefused('store_unavailable') from None
    if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
        raise ActionRefused('store_unavailable')
    return data


def _save(rows):
    # Keep every pending request; drop the oldest finished ones past the limit.
    if len(rows) > MAX_RECORDS:
        finished = [row for row in rows if row['status'] not in ('pending', 'executing')]
        drop = {row['id'] for row in finished[:len(rows) - MAX_RECORDS]}
        rows = [row for row in rows if row['id'] not in drop]
    tmp = REQUESTS_FILE.with_name(REQUESTS_FILE.name + '.tmp')
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(rows, handle, indent=1)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, REQUESTS_FILE)
    except OSError:
        raise ActionRefused('store_unavailable') from None


def audit(event, record, *, by, code=None):
    """Append one audit line. Fixed fields only: no tokens, notes or free-text service output."""
    line = {'at': _now().isoformat(), 'event': event, 'id': record['id'], 'kind': record['kind'],
            'tier': record['tier'], 'params': record['params'], 'by': by, 'code': code}
    try:
        AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(AUDIT_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(line, ensure_ascii=True) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        raise ActionRefused('store_unavailable') from None


def _sweep(rows, now):
    """Expire stale pending requests and flag executions that never finished."""
    changed = []
    for row in rows:
        created = datetime.fromisoformat(row['created_at'])
        if row['status'] == 'pending' and now - created > PENDING_TTL:
            row.update(status='expired', decided_at=now.isoformat(), result={'code': 'expired'})
            changed.append(('expired', row, 'system'))
        elif row['status'] == 'executing' and now - datetime.fromisoformat(row['decided_at']) > EXECUTING_TTL:
            row.update(status='unknown', result={'code': 'outcome_unknown'})
            changed.append(('unknown', row, 'system'))
    return changed


def _read_swept(now):
    rows = _load()
    changed = _sweep(rows, now)
    if changed:
        _save(rows)
        for event, row, by in changed:
            audit(event, row, by=by, code=row['result']['code'])
    return rows


def create(kind, params, *, note, tier, requester='assistant'):
    """Store a request. Returns (record, created); an identical pending request is returned, not duplicated."""
    now = _now()
    with _locked():
        rows = _read_swept(now)
        for row in rows:
            if row['status'] == 'pending' and row['kind'] == kind and row['params'] == params:
                return row, False
        recent = sum(1 for row in rows if now - datetime.fromisoformat(row['created_at']) < timedelta(hours=1))
        if recent >= MAX_PER_HOUR:
            raise ActionRefused('rate_limited')
        if tier == 'approval' and sum(1 for row in rows if row['status'] == 'pending') >= MAX_PENDING:
            raise ActionRefused('too_many_pending')
        record = {'id': secrets.token_hex(16), 'kind': kind, 'params': params, 'note': clean_note(note),
                  'tier': tier, 'status': 'pending' if tier == 'approval' else 'executing',
                  'created_at': now.isoformat(), 'expires_at': (now + PENDING_TTL).isoformat(),
                  'decided_at': now.isoformat() if tier != 'approval' else None, 'result': None}
        rows.append(record)
        _save(rows)
        audit('requested' if tier == 'approval' else 'auto_started', record, by=requester)
        return dict(record), True


def get(request_id):
    if not isinstance(request_id, str) or not ID_PATTERN.fullmatch(request_id):
        return None
    with _locked():
        return next((dict(row) for row in _read_swept(_now()) if row['id'] == request_id), None)


def list_recent(limit=20, status=None):
    if status is not None and status not in STATUSES:
        raise ActionRefused('invalid_params')
    with _locked():
        rows = _read_swept(_now())
    rows = [dict(row) for row in reversed(rows) if status is None or row['status'] == status]
    return rows[:limit]


def pending_count():
    with _locked():
        return sum(1 for row in _read_swept(_now()) if row['status'] == 'pending')


def claim(request_id, *, by):
    """Move one pending request to executing so only one click can run it. Raises not_pending."""
    now = _now()
    with _locked():
        rows = _read_swept(now)
        row = next((row for row in rows if row['id'] == request_id), None)
        if row is None:
            raise ActionRefused('not_found')
        if row['status'] != 'pending':
            raise ActionRefused('not_pending')
        row.update(status='executing', decided_at=now.isoformat(), decided_by=by)
        _save(rows)
        audit('approved', row, by=by)
        return dict(row)


def deny(request_id, *, by):
    now = _now()
    with _locked():
        rows = _read_swept(now)
        row = next((row for row in rows if row['id'] == request_id), None)
        if row is None:
            raise ActionRefused('not_found')
        if row['status'] != 'pending':
            raise ActionRefused('not_pending')
        row.update(status='denied', decided_at=now.isoformat(), decided_by=by, result={'code': 'denied'})
        _save(rows)
        audit('denied', row, by=by)
        return dict(row)


def finish(request_id, *, ok, code, by):
    """Record the outcome of an execution that was started with create() or claim()."""
    with _locked():
        rows = _load()
        row = next((row for row in rows if row['id'] == request_id), None)
        if row is None or row['status'] != 'executing':
            raise ActionRefused('not_executing')
        row.update(status='executed' if ok else 'refused', result={'code': code})
        _save(rows)
        audit('executed' if ok else 'refused', row, by=by, code=code)
        return dict(row)


def public(record):
    """The fields an assistant may see. Leaves out who decided and any internal detail."""
    return {key: record.get(key) for key in ('id', 'kind', 'params', 'tier', 'status', 'created_at',
                                              'expires_at', 'decided_at', 'result')}
