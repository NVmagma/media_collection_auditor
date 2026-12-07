"""Look up individual tracked titles from saved observations.

Like the bottleneck report, this reads only the saved tracking state and the recorded scan
history. It never reads media folders, calls Jellyfin/Radarr/Sonarr, scans, or changes state,
and nothing it returns authorizes an action.
"""
from app.bottleneck_report import STAGE_SECTIONS, _age_days, _thresholds, blockers
from app.media_libraries import configured_media_libraries, media_key_for, split_media_key
from app.scan_details import REASONS

LIMIT = 20
# Current stage when a key is saved in more than one section (first_seen is never cleared).
PRECEDENCE = ('Removal', 'Holding', 'Keep', 'Waiting')
NEXT_STAGE = {'Waiting': 'Holding', 'Holding': 'Removal', 'Removal': 'Deletion eligibility', 'Keep': None}
# Recorded reason codes that mean Jellyfin protection applied to the title in the latest scan.
PROTECTION_REASONS = {'protected', 'keep_tag', 'favorite', 'deletion_protected'}


def find_titles(*, state, history, settings, now, title=None, query=None, library=None, stage=None, protected=None):
    """Return tracked titles matching an exact folder name or a case-insensitive substring.

    protected is the set of (library, folder) pairs on the local protection list, or None if it could not be read.
    """
    if (title is None) == (query is None):
        raise ValueError('Give exactly one of title or query')
    libraries = {lib.name: lib for lib in configured_media_libraries(settings, allow_none=True)}
    needle = query.casefold() if query is not None else None
    records = {}
    for stage_name, section in STAGE_SECTIONS:
        values = state.get(section, {})
        if not isinstance(values, dict):
            continue
        for key, since in values.items():
            try:
                name, folder = split_media_key(key)
            except ValueError:
                continue
            if name not in libraries or (library is not None and name != library):
                continue
            if title is not None and folder != title:
                continue
            if needle is not None and needle not in folder.casefold():
                continue
            records.setdefault((name, folder), {})[stage_name] = since
    latest = blockers(history, set(libraries))
    decisions = {(row['library'], row['title']): row for row in latest['rows']}
    items = []
    for (name, folder), by_stage in sorted(records.items()):
        current = next(candidate for candidate in PRECEDENCE if candidate in by_stage)
        if stage is not None and current != stage:
            continue
        items.append(_entry(name, folder, current, by_stage, libraries[name], settings, now,
                            decisions.get((name, folder)), latest['attempt'],
                            None if protected is None else (name, folder) in protected))
    return {'status': 'advisory_only', 'read_only': True, 'media_actions_authorized': False,
            'freshness_verified': False, 'basis': 'saved_tracking_and_latest_recorded_scan',
            'total_matching': len(items), 'limit': LIMIT, 'truncated': len(items) > LIMIT,
            'items': items[:LIMIT]}


def decision_history(history, library, title, limit=10):
    """What recorded scans decided for one title, newest first."""
    key = media_key_for(library, title)
    rows = []
    for record in history:
        if not isinstance(record, dict) or record.get('worker_mode') != 'json_serialized':
            continue
        for row in record.get('json_decisions') or ():
            if isinstance(row, dict) and row.get('media_key') == key:
                code = row.get('reason') if row.get('reason') in REASONS else 'policy_review'
                dry = record.get('dry_run')
                rows.append({'started_at': record.get('started_at'),
                             'mode': 'preview' if dry is True else 'live' if dry is False else 'unknown',
                             'stage': row.get('stage'), 'outcome': row.get('outcome'),
                             'reason_code': code, 'reason': REASONS.get(code, 'Needs review.')})
                break
        if len(rows) == limit:
            break
    return rows


def _entry(library, folder, current, by_stage, lib, settings, now, decision, attempt, protected_locally):
    wait_days = _thresholds(settings, lib)[current]
    age = _age_days(by_stage[current], now)
    remaining = None if wait_days is None or age is None else max(0, wait_days - age)
    return {
        'library': library, 'title': folder, 'stage': current, 'protected_locally': protected_locally,
        'tracked_in': {name: {'since': by_stage[name], 'age_days': _age_days(by_stage[name], now)}
                       for name in PRECEDENCE if name in by_stage},
        'next_step': {'to': NEXT_STAGE[current], 'after_days': wait_days, 'days_remaining': remaining,
                      'past_due': None if remaining is None or wait_days is None else remaining == 0,
                      'transition_authorized': False},
        'latest_decision': None if decision is None else {
            'scan': attempt,
            **{key: decision[key] for key in ('stage', 'destination', 'reason_code', 'outcome', 'reason')}},
        'protection_signal': None if decision is None or decision['reason_code'] not in PROTECTION_REASONS
                             else decision['reason_code'],
    }
