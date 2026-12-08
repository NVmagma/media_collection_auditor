"""Interrupted season deletions can be settled without deleting any media."""
import json
import os
import sys

import pytest

from app.arr_import_service import media_fingerprint
from app.json_scan_control import KEY
from app.json_tracking_store import JsonTrackingStore
from app.tv_season_recovery import recover_season_deletion

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux atomic rename required')
ARCHIVE = 'tv_leaving_soon_seasons'
PRIVATE = '.season-delete-abc'


@pytest.fixture
def case(tmp_path):
    media = tmp_path / 'media'
    holding = media / 'TV_seasons_leaving_soon' / 'Show'
    active = media / 'TV' / 'Show'
    season = holding / 'Season 1'
    for folder in (season, holding / PRIVATE, active):
        folder.mkdir(parents=True)
    for name in ('one.mkv', 'two.mkv', 'one.nfo'):
        (season / name).write_bytes(b'fixture')
    fd = os.open(season, os.O_RDONLY)
    digest, count = media_fingerprint(fd)
    os.close(fd)
    info = season.stat()
    record = {'name': 'Season 1', 'identity': [info.st_dev, info.st_ino], 'holding_parent': str(holding),
              'active_parent': str(active), 'media_fingerprint': digest, 'media_files': count}
    state = {KEY: {'schema_version': 1, 'last_started_at': '2024-01-01T00:00:00+00:00',
                   'last_result': 'failed', 'trigger': 'manual',
                   'journal': {'id': '0' * 32, 'kind': 'tv_season_delete', 'library': 'TV', 'title': 'Show',
                               'details': {'key': 'TV/Show/1', 'record': record, 'isolation_folder': PRIVATE},
                               'phase': 'intent_recorded'}},
             'first_seen': {}, 'queued': {}, 'in_removal': {}, 'keep_seen': {}, 'arr_sync_pending': {},
             ARCHIVE: {'TV/Show/1': record}}
    path = tmp_path / 'state.json'
    path.write_text(json.dumps(state))
    settings = {'MEDIA_PATH': str(media), 'ENABLE_MOVIES': 'false', 'ENABLE_TV': 'true'}
    return holding, JsonTrackingStore(str(path)), settings


def settle(store, settings, action):
    before = store.path.read_bytes()
    review = recover_season_deletion(store, settings=settings)
    assert review['required_action'] == action and store.path.read_bytes() == before
    with pytest.raises(RuntimeError):
        recover_season_deletion(store, settings=settings, expected='0' * 64)
    result = recover_season_deletion(store, settings=settings, expected=review['review_fingerprint'])
    saved = json.loads(store.path.read_bytes())
    assert saved[KEY]['journal'] is None
    return result, saved


def test_untouched_season_cancels_and_keeps_its_record(case):
    holding, store, settings = case
    _, saved = settle(store, settings, 'cancel_unperformed_season_delete')
    assert 'TV/Show/1' in saved[ARCHIVE] and not (holding / PRIVATE).exists()
    assert (holding / 'Season 1' / 'one.mkv').exists()


@pytest.mark.parametrize('lost', [False, True])
def test_isolated_season_is_moved_back(case, lost):
    holding, store, settings = case
    (holding / 'Season 1').rename(holding / PRIVATE / 'Season 1')
    if lost:
        (holding / PRIVATE / 'Season 1' / 'two.mkv').unlink()
    result, saved = settle(store, settings, 'restore_isolated_season')
    assert result['intact'] is not lost and 'TV/Show/1' in saved[ARCHIVE]
    assert (holding / 'Season 1' / 'one.mkv').read_bytes() == b'fixture' and not (holding / PRIVATE).exists()


def test_leftovers_are_never_deleted_and_a_gone_season_is_recorded(case):
    holding, store, settings = case
    left = holding / PRIVATE / 'Season 1'
    (holding / 'Season 1').rename(left)
    for name in ('one.mkv', 'two.mkv'):
        (left / name).unlink()
    review = recover_season_deletion(store, settings=settings)
    assert review['required_action'] == 'remove_remaining_by_hand'
    with pytest.raises(RuntimeError):
        recover_season_deletion(store, settings=settings, expected=review['review_fingerprint'])
    assert (left / 'one.nfo').exists()
    (left / 'one.nfo').unlink()
    left.rmdir()
    _, saved = settle(store, settings, 'record_season_deletion')
    assert saved[ARCHIVE] == {} and not (holding / PRIVATE).exists()


def test_season_moved_back_by_hand_is_not_recorded_as_deleted(case):
    holding, store, settings = case
    (holding / 'Season 1').rename(holding.parent.parent / 'TV' / 'Show' / 'Season 1')
    with pytest.raises(RuntimeError, match='back in the show folder'):
        recover_season_deletion(store, settings=settings)
