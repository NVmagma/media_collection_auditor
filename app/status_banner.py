"""One plain answer for Overview: can scans run, if not why, and where to go. Authorizes nothing."""
from app.tv_season_deletion_policy import validate_season_deletion

BLOCKED = {
    'settings': ('Saved settings could not be validated.', 'Open Settings', '/settings'),
    'protection_list': ('The protection list could not be read, so live scans are paused.',
                        'Open Action requests', '/action-requests'),
    'operation': ('An earlier move or deletion was interrupted and needs review.',
                  'Review the operation', '/operation-recovery'),
    'unknown': ('The cause could not be determined.', 'Open Activity Logs', '/logs'),
}


def status_banner(*, run, settings, state_error, blocked_reason, findings, admin):
    def banner(level, headline, detail='', label=None, href=None, admin_only=False):
        link = {'label': label, 'href': href} if href and (admin or not admin_only) else None
        live = run.get('execution_mode') == 'scheduled_live_moves'
        try:
            seasons = live and validate_season_deletion(settings)
        except (ValueError, TypeError, RuntimeError):
            seasons = False
        # Matches the order the browser reads /api/run-status in, so it can tell when to redraw.
        state = next((name for name, key in (('running', 'running'), ('queued', 'queued'),
                      ('blocked', 'execution_blocked')) if run.get(key)), 'idle')
        return {'scan_state': state, 'level': level, 'headline': headline, 'detail': detail, 'link': link,
                'titles_deletion': run.get('permanent_deletion_authorized') is True, 'season_deletion': seasons}

    if run.get('execution_blocked'):
        detail, label, href = BLOCKED.get(blocked_reason, BLOCKED['unknown'])
        return banner('blocked', 'Scans are blocked', detail, label, href, admin_only=True)
    if state_error:
        return banner('blocked', 'Tracking cannot be read', 'Lifecycle information below may be wrong.',
                      'Open Activity Logs', '/logs')
    if run.get('status') == 'unavailable':
        return banner('unknown', 'Scan status is unavailable')
    if run.get('running') or run.get('queued'):
        return banner('info', 'A scan is running' if run.get('running') else 'A scan is queued')
    result = run.get('last_result')
    if result and result != 'completed':
        return banner('blocked', 'The last scan did not complete', 'History shows what was recorded.',
                      'Open History', '/#History')
    if not result:
        return banner('unknown', 'No scan result recorded yet')
    detail, label, href = '', None, None
    if findings:
        detail = f'{findings} finding{"" if findings == 1 else "s"} to review.'
        label, href = 'Review findings', '/review#health-findings'
    if run.get('execution_mode') != 'scheduled_live_moves':
        return banner('info', 'Preview mode: nothing is moved or deleted', detail, label, href)
    return banner('warning' if findings else 'healthy', 'The last scan completed', detail, label, href)
