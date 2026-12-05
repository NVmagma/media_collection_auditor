"""Step 3 roadmap #3: read-only review of an interrupted season-deletion journal; never repeat."""
import json

import pytest

from app.json_scan_control import KEY, OPERATION_KINDS
from app.json_tracking_store import JsonTrackingStore
from app.tv_season_recovery import tv_season_deletion_review

ARCHIVE = 'tv_leaving_soon_seasons'


def _state(journal):
    return {
        KEY: {'schema_version': 1, 'last_started_at': '2024-01-01T00:00:00+00:00',
              'last_result': 'completed', 'trigger': 'manual', 'journal': journal},
        'first_seen': {}, 'queued': {}, 'in_removal': {}, 'keep_seen': {}, 'arr_sync_pending': {},
        ARCHIVE: {'TV/Show/1': {'name': 'Season 01'}},
    }


def _journal(kind='tv_season_delete', **details):
    base = {'key': 'TV/Show/1', 'record': {'name': 'Season 01'}, 'isolation_folder': '.season-delete-abc'}
    base.update(details)
    return {'id': '0' * 32, 'kind': kind, 'library': 'TV', 'title': 'Show',
            'details': base, 'phase': 'intent_recorded'}


def _store(tmp_path, journal):
    p = tmp_path / 'state.json'
    p.write_text(json.dumps(_state(journal)))
    return JsonTrackingStore(str(p.resolve()))


def test_tv_season_delete_is_known_kind():
    assert 'tv_season_delete' in OPERATION_KINDS


def test_review_reads_interrupted_season_deletion_without_repeating(tmp_path):
    store = _store(tmp_path, _journal())
    before = store.path.read_bytes()
    view = tv_season_deletion_review(store)
    assert view['schema_version'] == 1 and view['status'] == 'manual_review'
    assert view['read_only'] is True and view['media_actions_performed'] is False
    assert view['kind'] == 'tv_season_delete' and view['library'] == 'TV'
    assert view['title'] == 'Show' and view['season'] == 1 and view['name'] == 'Season 01'
    assert view['key'] == 'TV/Show/1' and view['isolation_folder'] == '.season-delete-abc'
    assert view['phase'] == 'intent_recorded'
    # no private paths/secrets leaked
    blob = json.dumps(view)
    assert 'holding_parent' not in blob and 'active_parent' not in blob and 'token' not in blob.lower()
    # nothing written; journal unchanged; not repeated
    assert store.path.read_bytes() == before
    assert json.loads(store.path.read_bytes())[KEY]['journal']['kind'] == 'tv_season_delete'


def test_review_rejects_wrong_kind(tmp_path):
    store = _store(tmp_path, _journal(kind='tv_season_move'))
    with pytest.raises(RuntimeError):
        tv_season_deletion_review(store)


def test_review_rejects_no_journal(tmp_path):
    store = _store(tmp_path, None)
    with pytest.raises(RuntimeError):
        tv_season_deletion_review(store)


def test_review_rejects_bad_isolation_and_key(tmp_path):
    for j in (_journal(isolation_folder='not-isolated'), _journal(key='TV/Show/2'),
              _journal(isolation_folder='.season-delete-x/y'), _journal(isolation_folder='.season-delete-x\\y')):
        store = _store(tmp_path, j)
        with pytest.raises(RuntimeError):
            tv_season_deletion_review(store)
