"""Adopting an untracked season folder records it and unmonitors the season; it moves nothing."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import tv_season_adopt
from app.json_scan_control import initialize_control
from app.json_tracking_store import JsonTrackingStore
from app.json_worker_cycle import stage_paths
from app.tv_season_adopt import AdoptRefused, adopt_season


pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux /proc mount information required')


@pytest.fixture
def case(tmp_path, monkeypatch):
    values = {'MEDIA_PATH': str(tmp_path), 'ENABLE_TV': 'true', 'DRY_RUN': 'false', 'ENABLE_TV_SEASON_RETENTION': 'true',
              'STATE_FILE': str(tmp_path / 'state.json'), 'SONARR_URL': 'http://sonarr.invalid', 'SONARR_API_KEY': 'k'}
    local, remote = stage_paths(values, 'TV')
    for root in local.values():
        Path(root).mkdir(parents=True, exist_ok=True)
    show = Path(local['Waiting']) / 'Daredevil'
    (show / 'Season 01').mkdir(parents=True)
    (show / 'Season 01' / 'e.mkv').write_bytes(b'x')
    held = tmp_path / 'TV_seasons_leaving_soon' / 'Daredevil' / 'Season 02'
    held.mkdir(parents=True)
    (held / 'e.mkv').write_bytes(b'held')
    state = {key: {} for key in ('first_seen', 'queued', 'keep_seen', 'in_removal', 'arr_sync_pending')}
    store = JsonTrackingStore(values['STATE_FILE'])
    store.path.write_text(json.dumps(state))
    with store.session() as session:
        initialize_control(session, previous_started_at=datetime.now(timezone.utc) - timedelta(hours=2))
    expected = remote['Waiting'] + '/Daredevil'
    monkeypatch.setattr(tv_season_adopt, 'ArrCatalogGET', lambda **kw: lambda: [{'id': 5, 'monitored': True, 'path': expected}])
    monitored, updates = [True], []

    def factory(**kw):
        def set_value(value, *, expected):
            assert monitored[0] is expected
            monitored[0] = value
            updates.append(value)
        return SimpleNamespace(season=kw['season'], series_id=kw['series_id'], source_path=kw['source_path'],
                               endpoint_identity='a' * 64, read=lambda: monitored[0], set=set_value)
    return values, store, held, updates, factory


def test_adopt_records_the_folder_and_unmonitors_without_moving(case):
    values, store, held, updates, factory = case
    result = adopt_season(title='Daredevil', name='Season 02', settings=values, monitoring_factory=factory)
    assert result['media_moved'] is False and updates == [False]
    record = json.loads(store.path.read_text())['tv_leaving_soon_seasons']['TV/Daredevil/2']
    assert record['name'] == 'Season 02' and record['previous_monitoring'] is True and record['sonarr_series_id'] == 5
    assert record['media_files'] == 1 and record['staged_at']
    assert (held / 'e.mkv').read_bytes() == b'held'
    with pytest.raises(AdoptRefused) as error:
        adopt_season(title='Daredevil', name='Season 02', settings=values, monitoring_factory=factory)
    assert error.value.args[0] == 'already_tracked'


@pytest.mark.parametrize('change,code', [
    ({'DRY_RUN': 'true'}, 'dry_run'), ({'ENABLE_TV_SEASON_RETENTION': 'false'}, 'season_retention_off')])
def test_refused_settings_change_nothing(case, change, code):
    values, store, _, updates, factory = case
    before = store.path.read_bytes()
    with pytest.raises(AdoptRefused) as error:
        adopt_season(title='Daredevil', name='Season 02', settings={**values, **change}, monitoring_factory=factory)
    assert error.value.args[0] == code and store.path.read_bytes() == before and updates == []


def test_season_already_in_the_show_and_bad_names_are_refused(case):
    values, store, held, updates, factory = case
    (held.parent / 'Season 01').mkdir()
    before = store.path.read_bytes()
    with pytest.raises(AdoptRefused) as error:
        adopt_season(title='Daredevil', name='Season 01', settings=values, monitoring_factory=factory)
    assert error.value.args[0] == 'season_in_show'
    for bad in ('../Season 02', 'Extras', 'Season 00'):
        with pytest.raises(AdoptRefused):
            adopt_season(title='Daredevil', name=bad, settings=values, monitoring_factory=factory)
    assert store.path.read_bytes() == before and updates == []
