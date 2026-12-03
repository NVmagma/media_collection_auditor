"""Summarize where titles are stuck in the lifecycle, using only saved observations.

This module never reads media folders, calls Jellyfin/Radarr/Sonarr, or changes state.
It combines saved tracking dates, the latest recorded per-title decisions, and the
non-secret safety gates into one bounded report. The result describes what the last
scan recorded; it does not authorize any action.
"""
from collections import Counter
from datetime import datetime
from statistics import median

from app.media_libraries import (configured_media_libraries, is_tv_library, library_of_key,
                                 valid_library_name)
from app.scan_details import REASONS
from app.scan_results import recorded_details

TITLE_LIMIT = 20
HISTORY_LIMIT = 20
STAGE_SECTIONS = (('Waiting', 'first_seen'), ('Holding', 'queued'),
                  ('Removal', 'in_removal'), ('Keep', 'keep_seen'))
# Reason codes that mean a title is waiting on time rather than blocked.
TIME_REASONS = {'waiting_period', 'holding_period', 'removal_period'}
# Reason codes that point at a configuration gate rather than a title problem.
# Reason codes that mean a whole library's Jellyfin or Arr data could not be trusted.
INTEGRATION_REASONS = {'jellyfin_collection_incomplete', 'arr_catalog_unavailable', 'jellyfin_unavailable',
                       'deletion_protection_unavailable'}
GATE_REASONS = {'deletion_not_authorized', 'action_cap', 'discovery_checkpoint_required',
                'unresolved_operation'}
PER_LIBRARY_ACTION_LIMIT = 5
PER_LIBRARY_DELETION_LIMIT = 1


def _flag(settings, key, default):
    value = settings.get(key, default)
    if isinstance(value, str):
        value = value.strip().lower()
    return value == 'true' if value in ('true', 'false') else None


def _int(settings, key, default):
    raw = settings.get(key, default)
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if 0 <= value <= 100000 else None


def _age_days(value, now):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(now.tzinfo) if now.tzinfo else parsed.replace(tzinfo=None)
    elif now.tzinfo is not None:
        parsed = parsed.replace(tzinfo=now.tzinfo)
    seconds = (now - parsed).total_seconds()
    return int(seconds // 86400) if seconds >= 0 else None


def _thresholds(settings, library):
    wait_key, wait_default = (('TV_WAIT_DAYS', '60') if is_tv_library(library.name, library.media_type)
                              else ('MOVIE_WAIT_DAYS', '30'))
    return {'Waiting': _int(settings, wait_key, wait_default),
            'Holding': _int(settings, 'HOLDING_DAYS', '7'),
            'Removal': _int(settings, 'REMOVAL_DAYS', '7'), 'Keep': None}


def stage_funnel(state, settings, now):
    """Count saved records per library and stage and how many are past their waiting period."""
    libraries = configured_media_libraries(settings, allow_none=True)
    known = {library.name: library for library in libraries}
    rows = {name: {stage: {'count': 0, 'ages': [], 'undated': 0} for stage, _ in STAGE_SECTIONS}
            for name in known}
    unknown_library = 0
    for stage, section in STAGE_SECTIONS:
        records = state.get(section, {})
        if not isinstance(records, dict):
            continue
        for key, value in records.items():
            name = library_of_key(key)
            if name not in rows:
                unknown_library += 1
                continue
            cell = rows[name][stage]
            cell['count'] += 1
            age = _age_days(value, now)
            if age is None:
                cell['undated'] += 1
            else:
                cell['ages'].append(age)
    result = []
    for name, stages in rows.items():
        limits = _thresholds(settings, known[name])
        entry = {'library': name, 'media_type': known[name].media_type, 'stages': {}}
        for stage, _ in STAGE_SECTIONS:
            cell, limit = stages[stage], limits[stage]
            ages = cell['ages']
            due = sum(age >= limit for age in ages) if limit is not None else None
            entry['stages'][stage] = {
                'count': cell['count'], 'wait_days': limit, 'due_count': due,
                'oldest_age_days': max(ages) if ages else None,
                'median_age_days': int(median(ages)) if ages else None,
                'undated_count': cell['undated']}
        result.append(entry)
    return result, unknown_library


def gates(settings, run, state):
    """Report non-secret settings and scheduler state that can hold work back."""
    deletion = _flag(settings, 'ALLOW_PERMANENT_DELETE', 'false')
    consent = settings.get('REMOVAL_DELETION_CONSENT') == 'arr-removal-v1'
    dry = _flag(settings, 'DRY_RUN', 'true')
    run = run if isinstance(run, dict) else {}
    pending = None
    if isinstance(state, dict):
        control = state.get('json_worker_control')
        pending = bool(state.get('arr_sync_pending')) or (
            isinstance(control, dict) and control.get('journal') is not None)
    return {
        'dry_run': dry,
        'permanent_deletion_enabled': deletion,
        'deletion_consent_saved': consent,
        'deletion_effective': (deletion is True and consent and dry is False),
        'max_actions_per_run': _int(settings, 'MAX_ACTIONS_PER_RUN', '2'),
        'per_library_action_limit': PER_LIBRARY_ACTION_LIMIT,
        'per_library_deletion_limit': PER_LIBRARY_DELETION_LIMIT,
        'minimum_live_scan_interval_seconds': 900,
        'unresolved_operation': pending,
        'scheduler': {key: run.get(key) for key in (
            'running', 'queued', 'execution_blocked', 'next_run', 'last_started', 'last_finished',
            'last_result', 'last_trigger')},
    }


def _record_rows(record):
    try:
        rows, partial = recorded_details(record)
    except (ValueError, TypeError, KeyError):
        return None, True
    if partial and not rows:
        return None, True
    return rows, bool(partial)


def library_checks(history):
    """Per-library Jellyfin/Arr completeness and the recorded reason, from the latest completed scan."""
    for record in history:
        if (isinstance(record, dict) and record.get('worker_mode') == 'json_serialized'
                and record.get('result') == 'completed' and isinstance(record.get('library_status'), list)):
            return record['library_status']
    return None


def _checks_for(history, names_allowed):
    """Library checks for the response. Entry names are folder or file names, so they follow title details."""
    checks = library_checks(history)
    if checks is None or names_allowed:
        return checks
    return [{**check, 'inventory_issues': [{key: value for key, value in issue.items() if key != 'entries'}
                                           for issue in check['inventory_issues']]}
            if isinstance(check, dict) and isinstance(check.get('inventory_issues'), list) else check
            for check in checks]


def blockers(history, libraries):
    """Group the latest recorded decisions by reason code."""
    latest = next((record for record in history if isinstance(record, dict)
                   and record.get('worker_mode') == 'json_serialized'
                   and record.get('result') == 'completed'
                   and _record_rows(record)[0] is not None), None)
    if latest is None:
        return {'status': 'unavailable', 'attempt': None, 'groups': [], 'rows': []}
    rows, partial = _record_rows(latest)
    counts = Counter((row['library'], row['stage'], row['reason_code']) for row in rows
                     if row['library'] in libraries)
    groups = [{'library': lib, 'stage': stage, 'reason_code': code, 'count': count,
               'explanation': REASONS.get(code, ''),
               'kind': 'time' if code in TIME_REASONS else 'gate' if code in GATE_REASONS
                       else 'integration' if code in INTEGRATION_REASONS else 'title'}
              for (lib, stage, code), count in counts.most_common()]
    dry = latest.get('dry_run')
    return {'status': 'recorded', 'partial': partial,
            'attempt': {'id': latest.get('id'), 'started_at': latest.get('started_at'),
                        'mode': 'preview' if dry is True else 'live' if dry is False else 'unknown',
                        'trigger': latest.get('trigger')},
            'groups': groups, 'rows': rows}


def throughput(history):
    """Recent scan counts, newest first, to show how fast backlog actually drains."""
    scans = []
    for record in history[:HISTORY_LIMIT]:
        if not isinstance(record, dict) or record.get('worker_mode') != 'json_serialized':
            continue
        dry = record.get('dry_run')
        scans.append({'started_at': record.get('started_at'), 'result': record.get('result'),
                      'mode': 'preview' if dry is True else 'live' if dry is False else 'unknown',
                      **{key: record.get(key) if type(record.get(key)) is int else None for key in (
                          'moves_proposed', 'moves_completed', 'deletions_proposed', 'deletions_completed',
                          'metadata_quarantines_completed')}})
    live = [scan for scan in scans if scan['mode'] == 'live' and scan['result'] == 'completed']
    return {'recent_scans': scans, 'live_completed_scans': len(live),
            'live_moves_completed': sum(scan['moves_completed'] or 0 for scan in live),
            'live_deletions_completed': sum(scan['deletions_completed'] or 0 for scan in live)}


def findings(funnel, gate, grouped, flow, checks=None, show_names=False):
    """Turn the numbers into short, plain statements ranked by likely impact."""
    items = []
    removal_due = sum(entry['stages']['Removal']['due_count'] or 0 for entry in funnel)
    removal_libraries = sum(1 for entry in funnel if (entry['stages']['Removal']['due_count'] or 0) > 0)
    holding_due = sum(entry['stages']['Holding']['due_count'] or 0 for entry in funnel)
    waiting_due = sum(entry['stages']['Waiting']['due_count'] or 0 for entry in funnel)
    if gate['unresolved_operation']:
        items.append(('unresolved_operation', 'high',
                      'An unresolved operation is pausing scans. Review it on the recovery page.'))
    if gate['scheduler'].get('execution_blocked'):
        items.append(('scheduler_blocked', 'high', 'The scheduler reports execution is blocked pending review.'))
    if removal_due and gate['dry_run'] is not False:
        items.append(('dry_run_blocks_deletion', 'high',
                      f'{removal_due} title(s) are past the Removal period, but DRY_RUN is on so nothing is deleted.'))
    elif removal_due and not gate['deletion_effective']:
        items.append(('deletion_not_authorized', 'high',
                      f'{removal_due} title(s) are past the Removal period, but permanent deletion is not enabled '
                      'with saved consent.'))
    elif removal_due:
        per_scan = max(1, removal_libraries) * PER_LIBRARY_DELETION_LIMIT
        items.append(('deletion_rate_limit', 'medium',
                      f'{removal_due} title(s) are ready for deletion, but at most {PER_LIBRARY_DELETION_LIMIT} '
                      f'per library per scan can be deleted (about {-(-removal_due // per_scan)} scans to drain).'))
    cap = gate['max_actions_per_run']
    capped = sum(group['count'] for group in grouped['groups'] if group['reason_code'] == 'action_cap')
    if capped:
        items.append(('action_cap', 'medium',
                      f'{capped} title(s) were excluded by action limits (MAX_ACTIONS_PER_RUN={cap}).'))
    if holding_due:
        items.append(('holding_overdue', 'medium',
                      f'{holding_due} title(s) are past the Holding period but have not moved to Removal.'))
    if waiting_due:
        items.append(('waiting_overdue', 'low',
                      f'{waiting_due} title(s) are past the Waiting period but have not moved to Holding.'))
    causes, local = {}, {}
    for check in checks or ():
        if isinstance(check, dict):
            causes[check.get('library')] = (check.get('jellyfin_failure'), check.get('arr_failure'))
            if check.get('inventory_complete') is False:
                local[check.get('library')] = check.get('inventory_issues') or []
    for group in grouped['groups']:
        if group['kind'] == 'integration' and group['count']:
            jellyfin, arr = causes.get(group['library'], (None, None))
            if group['library'] in local:
                issues = '; '.join(
                    f"{row['stage']}: {row['reason']}" + (
                        ' [' + ', '.join(row['entries']) + ']' if show_names and row.get('entries') else '')
                    for row in local[group['library']] if isinstance(row, dict)) or 'cause not recorded'
                items.append((group['reason_code'], 'high',
                              f"{group['count']} {group['library']} title(s) in {group['stage']} are held back because "
                              f"the local folder inventory for {group['library']} is incomplete ({issues}). "
                              'Jellyfin and Radarr/Sonarr were not checked for this library.'))
                continue
            detail = ''.join(f' {name} check failed: {text}.' for name, text in (('Jellyfin', jellyfin), ('Radarr/Sonarr', arr)) if text)
            items.append((group['reason_code'], 'high',
                          f"{group['count']} {group['library']} title(s) in {group['stage']} are held back: "
                          f"{group['explanation']}{detail or ' Check the Jellyfin/Radarr/Sonarr connection and mounts.'}"))
        elif group['kind'] == 'title' and group['count']:
            items.append((group['reason_code'], 'medium',
                          f"{group['count']} {group['library']} title(s) in {group['stage']}: {group['explanation']}"))
    if grouped['status'] == 'unavailable':
        items.append(('no_recorded_decisions', 'low', 'No completed scan with per-title decisions is recorded yet.'))
    elif grouped['attempt']['mode'] == 'preview' and flow['live_completed_scans'] == 0:
        items.append(('no_live_scans', 'medium', 'Only preview scans are recorded; no live scan has completed.'))
    order = {'high': 0, 'medium': 1, 'low': 2}
    seen, result = set(), []
    for code, severity, message in sorted(items, key=lambda item: order[item[1]]):
        if (code, message) not in seen:
            seen.add((code, message))
            result.append({'code': code, 'severity': severity, 'message': message})
    return result


def build_report(*, state, history, settings, run, now, include_titles=False, reason=None, library=None,
                 stage=None):
    """Assemble the report. Title names appear only when include_titles is true."""
    funnel, unknown = stage_funnel(state, settings, now)
    names_allowed = str(settings.get('INTEGRATION_API_TITLE_DETAILS', 'false')).strip().lower() == 'true'
    names = {entry['library'] for entry in funnel}
    grouped = blockers(history, names)
    gate = gates(settings, run, state)
    flow = throughput(history)
    report = {
        'schema_version': 1, 'status': 'advisory_only', 'read_only': True,
        'media_actions_authorized': False, 'freshness_verified': False,
        'basis': 'saved_tracking_and_latest_recorded_scan',
        'generated_at': now.isoformat(),
        'funnel': funnel, 'records_in_unconfigured_libraries': unknown,
        'gates': gate,
        'recorded_decisions': {key: grouped[key] for key in ('status', 'attempt', 'groups')}
                              | {'partial': grouped.get('partial')},
        'library_checks': _checks_for(history, names_allowed),
        'throughput': flow,
        'findings': findings(funnel, gate, grouped, flow, library_checks(history), names_allowed),
        'titles': None,
    }
    if include_titles:
        # A title lookup only needs the matching rows and the scan they came from.
        report = {key: report[key] for key in ('schema_version', 'status', 'read_only', 'media_actions_authorized',
                                               'freshness_verified', 'basis', 'generated_at')}
        report['scan'] = grouped['attempt']
        rows = [row for row in grouped['rows']
                if (reason is None or row['reason_code'] == reason)
                and (library is None or row['library'] == library)
                and (stage is None or row['stage'] == stage)]
        report['titles'] = {'total_matching': len(rows), 'limit': TITLE_LIMIT,
                            'items': [{key: row[key] for key in ('title', 'library', 'stage', 'destination',
                                                                'reason_code', 'outcome', 'reason')}
                                      for row in rows[:TITLE_LIMIT]]}
    return report


def valid_filter(reason=None, library=None, stage=None, libraries=()):
    """Check optional title filters; returns an error code or None."""
    if reason is not None and reason not in REASONS:
        return 'invalid_reason'
    if library is not None and (not valid_library_name(library) or library not in libraries):
        return 'invalid_library'
    if stage is not None and stage not in ('Waiting', 'Holding', 'Keep', 'Removal'):
        return 'invalid_stage'
    return None
