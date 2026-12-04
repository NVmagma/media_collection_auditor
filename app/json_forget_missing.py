"""Forget one tracking record whose title folder no longer exists anywhere.

Only the saved lifecycle record is removed. No media, Arr or Jellyfin data is
touched. Every check runs again under the worker lock, so a folder that
reappeared or a pending operation stops the action.
"""
from copy import deepcopy
import os
import unicodedata

from app.filesystem_paths import _open_directory
from app.json_readonly_scan import _bool
from app.json_scan_control import _control
from app.json_tracking_store import JsonTrackingStore
from app.json_worker_cycle import validate_policy
from app.json_arr_import_service import values as policy_values
from app.media_libraries import split_media_key
from app.tracking_schema import has_pending_extension

SECTIONS = {'Waiting': 'first_seen', 'Holding': 'queued', 'Removal': 'in_removal', 'Keep': 'keep_seen'}


class ForgetRefused(Exception):
    """args[0] is a stable reason code."""


def _same(a, b):
    fold = lambda text: unicodedata.normalize('NFC', text).casefold()
    return fold(a) == fold(b)


def forget(*, library, title, stage, settings=None):
    if stage not in SECTIONS or not isinstance(library, str) or not isinstance(title, str) or not title:
        raise ForgetRefused('selection_invalid')
    values = policy_values(settings)
    if _bool(values, 'DRY_RUN', 'true'):
        raise ForgetRefused('dry_run')
    from app.arr_import_service import library_config
    try:
        config = library_config(values, library)
    except Exception:
        raise ForgetRefused('library_unavailable') from None
    store = JsonTrackingStore(values.get('STATE_FILE', '/app/logs/auditor_state.json'))
    with store.session() as session:
        state = session.state
        if (_control(state)['journal'] is not None or state.get('arr_sync_pending')
                or has_pending_extension(state)):
            raise ForgetRefused('pending_operation')
        section = SECTIONS[stage]
        keys = []
        for key in state.get(section, {}):
            try:
                if split_media_key(key) == (library, title): keys.append(key)
            except ValueError:
                continue
        if len(keys) != 1:
            raise ForgetRefused('record_not_found')
        for _, path in config.roots:
            try:
                fd = _open_directory(path)
            except OSError:
                raise ForgetRefused('library_unreadable') from None
            try:
                names = os.listdir(fd)
            except OSError:
                raise ForgetRefused('library_unreadable') from None
            finally:
                os.close(fd)
            if any(_same(name, title) for name in names):
                raise ForgetRefused('folder_exists')
        session.verify()
        before = deepcopy(state)
        del state[section][keys[0]]
        session.checkpoint()
        session.verify()
        return {'status': 'record_forgotten', 'library': library, 'title': title, 'stage': stage,
                'removed_records': len(before[section]) - len(state[section]),
                'media_actions_performed': False}
