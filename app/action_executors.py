"""What each kind of assistant request does, and which kinds need a person's approval.

Executors call the same guarded code the dashboard uses (the scan worker's own admission checks
and the Forget record guards), so cooldowns, caps, dry-run refusal and pending-operation checks
still apply. Nothing here widens what the auditor allows; it only decides who may ask.
"""
import os

from app.action_requests import ActionRefused
from app.media_libraries import valid_library_name

STAGES = ('Waiting', 'Holding', 'Keep', 'Removal')
SCAN_CODES = {'busy': 'scan_busy', 'settings_changed': 'settings_changed', 'review_required': 'review_required',
              'cooldown': 'cooldown'}


def _control(char):
    return ord(char) < 32 or ord(char) == 127


def _worker():
    if os.environ.get('AUDITOR_WORKER_MODE') != 'json_serialized':
        raise ActionRefused('worker_unavailable')
    from app.json_worker_service import SERVICE
    return SERVICE


def _dry_run():
    """The saved Dry Run setting, which decides whether a scan is a preview or live."""
    from app.json_readonly_scan import _bool
    try:
        return _bool(_worker().load_settings(), 'DRY_RUN', 'true')
    except ActionRefused:
        raise
    except Exception:
        raise ActionRefused('settings_unavailable') from None


def prepare(kind, body, *, read_state):
    """Validate a request body. Returns (params, tier); raises ActionRefused with a reason code.

    read_state returns the saved tracking state (one read, no scan).
    """
    if kind == 'scan':
        if set(body) - {'note'}:
            raise ActionRefused('invalid_params')
        # A scan runs in whatever mode is saved. Preview runs directly; a live scan needs a person.
        dry = _dry_run()
        return {'live': not dry}, 'direct' if dry else 'approval'
    if kind == 'forget_record':
        if set(body) - {'note', 'library', 'title', 'stage'} or {'library', 'title', 'stage'} - set(body):
            raise ActionRefused('invalid_params')
        library, title, stage = body['library'], body['title'], body['stage']
        if (not valid_library_name(library) or stage not in STAGES or not isinstance(title, str)
                or not 0 < len(title) <= 255 or title != title.strip() or any(_control(c) for c in title)
                or '/' in title or '\\' in title):
            raise ActionRefused('invalid_params')
        if _dry_run():
            raise ActionRefused('dry_run')
        _require_record(read_state, library, title, stage)
        return {'library': library, 'title': title, 'stage': stage}, 'approval'
    raise ActionRefused('unknown_kind')


def _require_record(read_state, library, title, stage):
    """Refuse requests for records that are not saved, so approvers only see real ones."""
    from app.json_forget_missing import SECTIONS
    from app.media_libraries import split_media_key
    try:
        state = read_state()
    except Exception:
        raise ActionRefused('state_unavailable') from None
    for key in state.get(SECTIONS[stage], {}):
        try:
            if split_media_key(key) == (library, title):
                return
        except ValueError:
            continue
    raise ActionRefused('record_not_found')


def execute(kind, params):
    """Run a request that is allowed to run. Returns (ok, reason_code)."""
    try:
        if kind == 'scan':
            return _scan(params)
        if kind == 'forget_record':
            return _forget(params)
    except ActionRefused as error:
        return False, error.args[0]
    except Exception:
        return False, 'failed'
    return False, 'unknown_kind'


def _scan(params):
    expected_dry_run = not params['live']
    result = _worker().request(expected_dry_run=expected_dry_run)
    status = result.get('status')
    if status == 'queued':
        return True, 'scan_queued'
    return False, SCAN_CODES.get(status, 'not_ready')


def _forget(params):
    from app.json_forget_missing import ForgetRefused, forget
    from app.state_lock import StateLockBusy
    try:
        forget(library=params['library'], title=params['title'], stage=params['stage'])
    except ForgetRefused as error:
        return False, str(error.args[0]) if error.args else 'refused'
    except StateLockBusy:
        return False, 'lock_busy'
    except Exception:
        return False, 'failed'
    return True, 'record_forgotten'
