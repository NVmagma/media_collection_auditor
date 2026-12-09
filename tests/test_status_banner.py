"""The Overview banner names the cause and never reports health it cannot see."""
import pytest

from app.status_banner import status_banner

LIVE = {'execution_mode': 'scheduled_live_moves', 'last_result': 'completed'}


def build(run=LIVE, **changes):
    values = dict(run=run, settings={}, state_error=None, blocked_reason=None, findings=0, admin=True)
    return status_banner(**{**values, **changes})


@pytest.mark.parametrize('reason,href', [('settings', '/settings'), ('protection_list', '/action-requests'),
                                         ('operation', '/operation-recovery'), (None, '/logs')])
def test_blocked_links_to_the_fix_for_administrators_only(reason, href):
    run = {**LIVE, 'execution_blocked': True}
    assert build(run, blocked_reason=reason)['link']['href'] == href
    assert build(run, blocked_reason=reason, admin=False)['link'] is None


def test_only_a_completed_scan_with_readable_tracking_is_healthy():
    assert build()['level'] == 'healthy'
    assert build(findings=2)['level'] == 'warning'
    for run in ({}, {**LIVE, 'last_result': 'failed'}, {**LIVE, 'status': 'unavailable'}):
        assert build(run)['level'] != 'healthy'
    assert build(state_error='unreadable')['level'] == 'blocked'


def test_scan_state_matches_what_the_browser_compares():
    assert build()['scan_state'] == 'idle'
    assert build({**LIVE, 'running': True, 'execution_blocked': True})['scan_state'] == 'running'
    assert build({**LIVE, 'execution_blocked': True})['scan_state'] == 'blocked'


def test_deletion_settings_are_off_in_preview():
    settings = {'ALLOW_TV_SEASON_DELETE': 'true', 'ENABLE_TV_SEASON_RETENTION': 'true',
                'TV_SEASON_DELETION_CONSENT': 'tv-season-holding-v1'}
    assert build(settings=settings)['season_deletion'] is True
    preview = {'execution_mode': 'scheduled_preview', 'last_result': 'completed'}
    assert build(preview, settings=settings)['season_deletion'] is False
