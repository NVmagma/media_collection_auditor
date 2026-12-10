"""Prepare the dashboard view from saved season-staging records."""
import os
from datetime import datetime, timedelta, timezone

from app.dashboard_tracking_snapshot import observation_datetime
from app.season_skip_causes import CAUSES
from app.title_identity import validate_title_folder
from app.tv_season_move import ARCHIVE, SEASON_FOLDER


CHECK_REASONS = {
    'keep_all_tag': 'A keep-all or keep-forever tag keeps every season. It overrides one-season.',
    'seasons_in_holding': 'Staged seasons are in Leaving Soon; nothing else to do yet.',
    'only_latest_season': 'No older season with video files to stage.',
    'no_season_choices': 'Nothing to stage or restore.',
    'season_plan_blocked': 'Skipped: the season layout could not be decided safely. Open the show in Tracking Review to see why.',
    'season_preflight_error': 'Skipped: a safety check failed. Check the show folder is readable, Sonarr has it monitored and its path matches, then preview it in Tracking Review.',
}


def last_season_check(history, *, display_zone=None):
    """Per-show season results from the newest completed live scan, or None."""
    for record in history:
        if not isinstance(record, dict) or record.get('dry_run') is not False or record.get('result') != 'completed':
            continue
        entries = record.get('skipped_season_actions')
        rows = [{'title': entry['title'], 'reason': entry['reason'],
                 'detail': CAUSES.get(entry.get('cause'), CHECK_REASONS[entry['reason']])
                           if entry['reason'] == 'season_preflight_error' else CHECK_REASONS[entry['reason']]}
                for entry in (entries if isinstance(entries, list) else ())
                if isinstance(entry, dict) and isinstance(entry.get('title'), str)
                and entry.get('reason') in CHECK_REASONS]
        if not rows:
            return None
        stamp = record.get('finished_at') or record.get('started_at')
        return {'rows': sorted(rows, key=lambda row: row['title'].casefold()),
                'checked': observation_datetime(stamp, display_zone) if stamp else None}
    return None


STATUS = {'keep_all_tag': 'Kept', 'only_latest_season': 'Kept', 'seasons_in_holding': 'Staged',
          'no_season_choices': 'Nothing to do', 'season_plan_blocked': 'Skipped', 'season_preflight_error': 'Skipped'}


def show_season_status(season_rows, season_check):
    """One row per show: Staged, Kept (why), Nothing to do or Skipped (why). Staged shows win."""
    shows = {}
    for row in season_check['rows'] if season_check else ():
        shows[row['title']] = {'title': row['title'], 'status': STATUS.get(row['reason'], 'Skipped'), 'detail': row['detail']}
    staged = {}
    for row in season_rows:
        staged.setdefault(row['title'], []).append(row)
    for title, seasons in staged.items():
        ends = [season['grace_ends_display'] for season in seasons if season.get('grace_ends_display')]
        numbers = ', '.join(str(season['season']) for season in sorted(seasons, key=lambda season: season['season']))
        shows[title] = {'title': title, 'status': 'Staged',
                        'detail': ('Season ' if len(seasons) == 1 else 'Seasons ') + numbers + ' in Leaving Soon'
                                  + (f'; grace period ends {ends[0]}' if ends else '') + '.'}
    return sorted(shows.values(), key=lambda row: (row['status'] != 'Staged', row['title'].casefold()))


LIMIT = 200


def untracked_folders(holding_root, state):
    """Folders in season Holding that the auditor has no record of. Read-only: nothing is opened for writing.

    Returns {'rows': [...], 'incomplete': bool}. Each row has show, name, kind ('season' or 'other') and
    an explanation. A missing Holding folder means there is nothing to report.
    """
    archive = state.get(ARCHIVE, {})
    known = set()
    for key, record in (archive.items() if isinstance(archive, dict) else ()):
        try:
            _, show, _ = key.split('/')
            known.add((show, record['name']))
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    rows, incomplete = [], False
    try:
        shows = sorted(os.scandir(holding_root), key=lambda entry: entry.name.casefold())
    except FileNotFoundError:
        return {'rows': [], 'incomplete': False}
    except OSError:
        return {'rows': [], 'incomplete': True}
    for show in shows:
        if show.name.startswith('.'):
            continue
        if not show.is_dir(follow_symlinks=False):
            rows.append({'show': show.name, 'name': '', 'kind': 'other',
                         'why': 'A file or link sits directly in season Holding; the auditor never touches it.'})
            continue
        try:
            children = sorted(os.scandir(show.path), key=lambda entry: entry.name.casefold())
        except OSError:
            incomplete = True
            continue
        for child in children:
            if child.name.startswith('.') or (show.name, child.name) in known:
                continue
            season = child.is_dir(follow_symlinks=False) and SEASON_FOLDER.fullmatch(child.name)
            rows.append({'show': show.name, 'name': child.name, 'kind': 'season' if season else 'other',
                         'why': ('Looks like a season, but no scan staged it, so it has no record and no timer.'
                                 if season else 'Not a season folder; the auditor never touches it.')})
            if len(rows) >= LIMIT:
                return {'rows': rows, 'incomplete': True}
    return {'rows': rows, 'incomplete': incomplete}


def holding_seasons(state, *, holding_days, display_zone=None, now=None):
    now = datetime.now(timezone.utc) if now is None else now
    archive = state.get(ARCHIVE, {})
    if not isinstance(archive, dict):
        return {'rows': [], 'incomplete': True}
    rows = []
    incomplete = False
    for key, record in archive.items():
        try:
            prefix, title, season_text = key.split('/')
            validate_title_folder(title)
            folder = SEASON_FOLDER.fullmatch(record['name'])
            if prefix != 'TV' or not folder or int(folder[1]) < 1 or str(int(folder[1])) != season_text:
                raise ValueError('Invalid staged season identity')
            stamp = datetime.fromisoformat(record['staged_at'])
            if stamp.tzinfo is None or stamp > now:
                raise ValueError('Invalid staging time')
            ends = stamp + timedelta(days=holding_days) if holding_days is not None else None
        except (AttributeError, ValueError, TypeError, KeyError, OverflowError):
            incomplete = True
            continue
        rows.append({'title': title, 'season': int(season_text), 'staged_at': stamp, 'ends_at': ends})
    rows.sort(key=lambda row: (row['staged_at'], row['title'].casefold(), row['title'], row['season']))
    for row in rows:
        ends = row.pop('ends_at')
        row['grace_ended'] = ends is not None and ends <= now
        row['grace_ends_display'] = observation_datetime(ends.isoformat(), display_zone) if ends else None
        row['staged_display'] = observation_datetime(row.pop('staged_at').isoformat(), display_zone)
    return {'rows': rows, 'incomplete': incomplete}
