"""The weekly family message reads Holding records and goes only to the family webhook."""
import json
from datetime import date, datetime
from unittest.mock import Mock

from app.leaving_soon_message import after_scheduled_scan, compose, leaving_titles, send

FRIDAY = datetime(2026, 12, 11, 6, 0)


def settings(tmp_path, queued=None, **extra):
    state = {key: {} for key in ('first_seen', 'queued', 'keep_seen', 'in_removal', 'arr_sync_pending')}
    state['queued'] = {'Film (2020)': '2026-12-07T05:00:00', 'TV/Show': '2026-12-06T05:00:00'} if queued is None else queued
    path = tmp_path / 'state.json'
    path.write_text(json.dumps(state))
    return {'STATE_FILE': str(path), 'ENABLE_MOVIES': 'true', 'ENABLE_TV': 'true', 'HOLDING_DAYS': '7',
            'NOTIFY_FAMILY_LEAVING_SOON': 'true', 'DRY_RUN': 'false',
            'NOTIFY_FAMILY_DISCORD_WEBHOOK_URL': 'https://family.invalid/hook',
            'NOTIFY_DISCORD_WEBHOOK_URL': 'https://admin.invalid/hook', **extra}


def record(**extra):
    return {'trigger': 'scheduled', 'dry_run': False, 'result': 'completed', **extra}


def test_friday_live_scan_sends_titles_and_dates_to_the_family_webhook_only(tmp_path):
    values = settings(tmp_path)
    before = (tmp_path / 'state.json').read_bytes()
    deliver = Mock(return_value=True)
    assert after_scheduled_scan(record(), values, now=FRIDAY, deliver=deliver) == 'sent'
    kind, url, _, payload = deliver.call_args.args
    assert (kind, url, deliver.call_count) == ('discord', 'https://family.invalid/hook', 1)
    assert 'Film \\(2020\\): Mon Dec 14' in payload['message'] and 'Show: Sun Dec 13' in payload['message']
    assert 'favorite' in payload['message']
    assert (tmp_path / 'state.json').read_bytes() == before


def test_nothing_is_sent_off_friday_in_preview_manual_failed_disabled_or_empty(tmp_path):
    values, deliver = settings(tmp_path), Mock()
    assert after_scheduled_scan(record(), values, now=datetime(2026, 12, 10), deliver=deliver) is None
    for change in ({'dry_run': True}, {'trigger': 'manual'}, {'result': 'failed'}):
        assert after_scheduled_scan(record(**change), values, now=FRIDAY, deliver=deliver) is None
    off = {**values, 'NOTIFY_FAMILY_LEAVING_SOON': 'false'}
    assert after_scheduled_scan(record(), off, now=FRIDAY, deliver=deliver) is None
    assert send(settings(tmp_path, queued={}), now=FRIDAY, deliver=deliver) == 'empty'
    assert not deliver.called


def test_protected_titles_are_left_out_and_unreadable_state_sends_nothing(tmp_path):
    values = settings(tmp_path)
    state = json.loads((tmp_path / 'state.json').read_text())
    rows = leaving_titles(state, values, {('Movies', 'Film (2020)')})
    assert [title for _, _, title in rows] == ['Show']
    (tmp_path / 'state.json').write_text('{broken')
    deliver = Mock()
    assert send(values, now=FRIDAY, deliver=deliver) == 'failed' and not deliver.called


def test_long_lists_fit_discord_and_names_are_not_formatting():
    rows = [(date(2026, 12, 14), 'Movies', f'A very long movie title number {n:03} **bold**') for n in range(100)]
    message = compose(rows, today=date(2026, 12, 11), favorites_keep=False)
    assert len(message) <= 2000 and 'more in Leaving Soon' in message and 'admin' in message
    assert '\\*\\*bold' in message


def test_staged_seasons_are_listed_only_while_season_deletion_is_on(monkeypatch):
    from zoneinfo import ZoneInfo
    from app import leaving_soon_message as message

    state = {'tv_leaving_soon_seasons': {
        'TV/Show/1': {'staged_at': '2026-12-09T05:00:00+00:00'},
        'TV/Kept/1': {'staged_at': '2026-12-09T05:00:00+00:00'},
        'TV/Broken/1': {}}}
    zone = ZoneInfo('America/Los_Angeles')
    monkeypatch.setattr(message, 'validate_season_deletion', lambda settings: False)
    assert message.leaving_seasons(state, {}, set(), zone=zone) == []
    monkeypatch.setattr(message, 'validate_season_deletion', lambda settings: True)
    rows = message.leaving_seasons(state, {'HOLDING_DAYS': '7'}, {('TV', 'Kept')}, zone=zone)
    assert rows == [(date(2026, 12, 15), 'TV Seasons', 'Show, Season 1')]
    text = message.compose(rows, today=date(2026, 12, 11), favorites_keep=True)
    assert 'Show, Season 1: Tue Dec 15' in text and 'not the Leaving Soon copy' in text


def test_preview_returns_the_message_without_sending_or_changing_state(tmp_path):
    from app.leaving_soon_message import preview
    values = settings(tmp_path)
    before = (tmp_path / 'state.json').read_bytes()
    text = preview(values, now=FRIDAY)
    assert 'Leaving Soon on Jellyfin' in text and 'Film \\(2020\\)' in text
    assert (tmp_path / 'state.json').read_bytes() == before
    assert preview(settings(tmp_path, queued={}), now=FRIDAY) is None
