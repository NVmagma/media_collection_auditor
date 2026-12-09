from datetime import datetime, timezone

from app.tv_season_holding import holding_seasons
from app.tv_season_move import ARCHIVE


def test_staged_dates_use_current_grace_period_without_exposing_paths():
    now = datetime(2026, 11, 9, tzinfo=timezone.utc)
    state = {ARCHIVE: {'TV/Example/1': {'name': 'Season 01', 'staged_at': '2026-11-01T00:00:00+00:00',
                                       'active_parent': '/private/show'},
                       'TV/Example/2': {'name': 'Season 2', 'staged_at': '2026-11-08T00:00:00+00:00'}}}
    view = holding_seasons(state, holding_days=7, display_zone='America/Los_Angeles', now=now)
    assert not view['incomplete']
    assert [row['grace_ended'] for row in view['rows']] == [True, False]
    assert view['rows'][0]['grace_ends_display'] == '11/07/2026 16:00 America/Los_Angeles'
    assert '/private' not in str(view)
    assert state[ARCHIVE]['TV/Example/1']['active_parent'] == '/private/show'
    assert holding_seasons(state, holding_days=None, now=now)['rows'][0]['grace_ends_display'] is None


def test_invalid_special_and_future_records_do_not_get_deadlines():
    now = datetime(2026, 11, 9, tzinfo=timezone.utc)
    state = {ARCHIVE: {'TV/Example/0': {'name': 'Season 0', 'staged_at': '2026-11-01T00:00:00+00:00'},
                       'TV/Example/2': {'name': 'Season 2', 'staged_at': '2026-12-01T00:00:00+00:00'}}}
    assert holding_seasons(state, holding_days=7, now=now) == {'rows': [], 'incomplete': True}


def test_show_season_status_merges_staged_and_last_check():
    from app.tv_season_holding import show_season_status
    check = {'rows': [{'title': 'B Show', 'detail': 'kept', 'reason': 'keep_all_tag'},
                      {'title': 'A Show', 'detail': 'blocked', 'reason': 'season_preflight_error'},
                      {'title': 'C Show', 'detail': 'x', 'reason': 'seasons_in_holding'}]}
    staged = [{'title': 'C Show', 'season': 2, 'grace_ends_display': '2026-12-20'},
              {'title': 'C Show', 'season': 1, 'grace_ends_display': '2026-12-19'}]
    rows = show_season_status(staged, check)
    assert [(row['title'], row['status']) for row in rows] == [('C Show', 'Staged'), ('A Show', 'Skipped'), ('B Show', 'Kept')]
    assert 'Seasons 1, 2' in rows[0]['detail'] and show_season_status([], None) == []


def test_untracked_folders_in_season_holding_are_reported_read_only(tmp_path):
    from app.tv_season_holding import untracked_folders
    (tmp_path / 'Tracked Show' / 'Season 01').mkdir(parents=True)
    (tmp_path / 'Daredevil' / 'Season 02').mkdir(parents=True)
    (tmp_path / 'Daredevil' / 'extras').mkdir()
    (tmp_path / '.hidden').mkdir()
    (tmp_path / 'stray.txt').write_text('x')
    state = {'tv_leaving_soon_seasons': {'TV/Tracked Show/1': {'name': 'Season 01'}}}
    result = untracked_folders(tmp_path, state)
    got = {(row['show'], row['name'], row['kind']) for row in result['rows']}
    assert got == {('Daredevil', 'Season 02', 'season'), ('Daredevil', 'extras', 'other'), ('stray.txt', '', 'other')}
    assert result['incomplete'] is False
    assert untracked_folders(tmp_path / 'missing', state) == {'rows': [], 'incomplete': False}
    assert (tmp_path / 'Daredevil' / 'Season 02').is_dir()
