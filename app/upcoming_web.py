"""The Next scan page, with a one-click way to protect a title before it runs."""
import hmac
import secrets
import time
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from flask import Blueprint, g, render_template, request, session

from app import protected_titles, removal_marks
from app.leaving_soon_message import leaving_titles
from app.json_worker_cycle import stage_paths
from app.tv_season_deletion_policy import validate_season_deletion
from app.upcoming import due_titles, folder_size, freed_total, scan_time, staged_season_deletions
from app.upcoming_seasons import all_tv_titles, local_candidates, season_preview

LIMIT = 100
ADOPT_MESSAGES = {
    'selection_invalid': 'Invalid request.', 'dry_run': 'Turn off Dry Run before adopting a season folder.',
    'season_retention_off': 'Turn on TV season retention first.',
    'library_unavailable': 'The TV library or season Holding folder is not configured.',
    'pending_operation': 'An operation is pending. Resolve it first.',
    'already_tracked': 'That season is already tracked.',
    'show_unverified': 'The show folder could not be verified, so nothing was changed.',
    'season_in_show': 'The show folder already has that season, so nothing was changed.',
    'folder_missing': 'The folder was not found in season Holding.',
    'season_ambiguous': 'More than one folder in Holding has that season number.',
    'sonarr_unverified': 'Sonarr could not be verified for this show, so nothing was changed.',
}
SIZE_LIMIT = 20


def _season_plans(settings, state, *, thorough):
    """Seasons the next live scan could stage or return, or None while season retention is off."""
    if settings.get('ENABLE_TV_SEASON_RETENTION', 'false') != 'true' or settings.get('ENABLE_TV') != 'true':
        return None
    from app.json_worker_service import settings_snapshot
    titles = all_tv_titles(state) | local_candidates(state) if thorough else local_candidates(state)
    rows, idle, unverified, left = season_preview(titles, settings=settings_snapshot, load_state=lambda: state)
    return {'rows': rows, 'idle': idle, 'unverified': unverified, 'left': len(left), 'thorough': thorough,
            'checked': len(titles) - len(left)}


def create_blueprint(*, is_admin, observations):
    bp = Blueprint('upcoming', __name__)

    @bp.get('/next-scan')
    def page():
        data, error = None, None
        try:
            protected = protected_titles.protected_pairs()
            settings, now, state, run, history = observations()
            run = run or {}
            zone = ZoneInfo(settings.get('DAILY_RUN_TIMEZONE') or settings.get('TZ') or 'UTC')
            at = scan_time(run.get('next_run'), now, zone)
            groups = due_titles(state=state, history=history, settings=settings, at=at, protected=protected)
            totals = {name: len(rows) for name, rows in groups.items()}
            deadline = time.monotonic() + 3
            for row in groups['delete'][:SIZE_LIMIT]:
                try:
                    path = stage_paths(settings, row['library'])[0]['Removal'] + '/' + row['title']
                    size = folder_size(path, deadline)
                except (OSError, RuntimeError, ValueError, KeyError):
                    size = None
                row['size'] = None if size is None else f'{size / 1e9:.1f} GB'
            seasons = staged_season_deletions(state=state, settings=settings, at=at, zone=zone, protected=protected)
            plans = _season_plans(settings, state, thorough=request.args.get('check') == 'all')
            freed, deleted = freed_total(history)
            data = {'plans': plans, 'seasons': None if seasons is None else seasons[:LIMIT], 'freed': f'{freed / 1e9:.1f} GB from {deleted} deletion(s)' if freed else None,
                    'at': at.strftime('%Y-%m-%d %H:%M'), 'totals': totals,
                    'groups': {name: rows[:LIMIT] for name, rows in groups.items()},
                    'preview': run.get('execution_mode') != 'scheduled_live_moves',
                    'deletion': run.get('permanent_deletion_authorized') is True,
                    'moves': run.get('maximum_actions'), 'deletions': run.get('per_library_deletion_limit', 1)}
        except protected_titles.ProtectionUnavailable:
            error = 'The protection list could not be read, so live scans are paused and nothing is listed.'
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
            error = 'Saved tracking or settings could not be read, so nothing is listed.'
        token = session.setdefault('upcoming_csrf', secrets.token_urlsafe(32)) if is_admin() else None
        return render_template('upcoming.html', data=data, error=error, csrf=token), (503 if error else 200), \
            {'Cache-Control': 'no-store'}

    @bp.get('/leaving-soon')
    def leaving_soon():
        rows, error = [], None
        try:
            protected = protected_titles.protected_pairs()
            settings, now, state, run, history = observations()
            zone = ZoneInfo(settings.get('DAILY_RUN_TIMEZONE') or settings.get('TZ') or 'UTC')
            today = datetime.now(zone).date()
            for leaves, library, title in leaving_titles(state, settings, protected):
                rows.append({'date': leaves, 'kind': 'Title', 'library': library, 'title': title, 'label': title})
            seasons = staged_season_deletions(state=state, settings=settings, at=datetime.now(zone).replace(tzinfo=None),
                                              zone=zone, protected=protected)
            for row in seasons or ():
                if not row['protected']:
                    rows.append({'date': row['eligible'].date(), 'kind': 'Season', 'library': row['library'],
                                 'title': row['title'], 'label': f"{row['title']}, Season {row['season']}"})
            rows.sort(key=lambda row: (row['date'], row['label']))
            for row in rows:
                days = (row['date'] - today).days
                row['when'] = 'Any day now' if days <= 0 else f"{row['date']:%a %b} {row['date'].day} ({days} day{'s' if days != 1 else ''})"
            total = len(rows)
            rows = rows[:LIMIT]
            preview = (run or {}).get('execution_mode') != 'scheduled_live_moves'
            titles_on = (run or {}).get('permanent_deletion_authorized') is True
            try:
                seasons_on = bool(validate_season_deletion(settings))
            except (ValueError, TypeError, RuntimeError):
                seasons_on = False
        except protected_titles.ProtectionUnavailable:
            error, total, preview, titles_on, seasons_on = 'The protection list could not be read, so nothing is listed.', 0, True, False, False
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
            error, total, preview, titles_on, seasons_on = 'Saved tracking or settings could not be read, so nothing is listed.', 0, True, False, False
        token = session.setdefault('upcoming_csrf', secrets.token_urlsafe(32)) if is_admin() else None
        return render_template('leaving_soon.html', rows=rows, total=total, preview=preview, titles_on=titles_on,
                                                     seasons_on=seasons_on, error=error, csrf=token), \
            (503 if error else 200), {'Cache-Control': 'no-store'}

    @bp.post('/api/protect-title')
    def protect():
        if not is_admin():
            return {'ok': False, 'message': 'Administrator access required.'}, 403
        body = request.get_json(silent=True)
        token = body.get('csrf') if isinstance(body, dict) else None
        origin = request.headers.get('Origin')
        if (not origin or urlsplit(origin).netloc != request.host or not isinstance(token, str)
                or not session.get('upcoming_csrf')
                or not hmac.compare_digest(token.encode(), session['upcoming_csrf'].encode())):
            return {'ok': False, 'message': 'Invalid request. Reload the page.'}, 403
        try:
            user = getattr(g, 'user', None) or {}
            protected_titles.add(body.get('library'), body.get('title'), by=user.get('name') or 'administrator',
                                 note='Protected from the dashboard')
        except protected_titles.ProtectionRefused:
            return {'ok': False, 'message': 'Could not protect the title; nothing was changed.'}, 409
        return {'ok': True, 'message': 'Protected.'}

    @bp.post('/api/remove-title')
    def mark_for_removal():
        if not is_admin():
            return {'ok': False, 'message': 'Administrator access required.'}, 403
        body = request.get_json(silent=True)
        token = body.get('csrf') if isinstance(body, dict) else None
        origin = request.headers.get('Origin')
        if (not origin or urlsplit(origin).netloc != request.host or not isinstance(token, str)
                or not session.get('upcoming_csrf')
                or not hmac.compare_digest(token.encode(), session['upcoming_csrf'].encode())):
            return {'ok': False, 'message': 'Invalid request. Reload the page.'}, 403
        try:
            if (body.get('library'), body.get('title')) in protected_titles.protected_pairs():
                return {'ok': False, 'message': 'That title is protected. Remove its protection first.'}, 409
            user = getattr(g, 'user', None) or {}
            season = body.get('season')
            if season is not None and (type(season) is not int or not 1 <= season <= 99 or body.get('library') != 'TV'):
                return {'ok': False, 'message': 'Enter a season number from 1 to 99 for a TV show.'}, 400
            added = removal_marks.add(body.get('library'), body.get('title'), by=user.get('name') or 'administrator',
                                      note='Marked for removal from the dashboard', season=season)
        except (protected_titles.ProtectionUnavailable, removal_marks.MarksRefused, removal_marks.MarksUnavailable):
            return {'ok': False, 'message': 'Could not mark the title; nothing was changed.'}, 409
        return {'ok': True, 'message': 'Marked.' if added else 'Already marked.'}

    @bp.post('/api/adopt-season')
    def adopt():
        from app.state_lock import StateLockBusy
        from app.tv_season_adopt import AdoptRefused, adopt_season
        if not is_admin():
            return {'ok': False, 'message': 'Administrator access required.'}, 403
        body = request.get_json(silent=True)
        token = body.get('csrf') if isinstance(body, dict) else None
        origin = request.headers.get('Origin')
        if (not origin or urlsplit(origin).netloc != request.host or not isinstance(token, str)
                or not session.get('upcoming_csrf')
                or not hmac.compare_digest(token.encode(), session['upcoming_csrf'].encode())):
            return {'ok': False, 'message': 'Invalid request. Reload the page.'}, 403
        if set(body) != {'csrf', 'title', 'name'}:
            return {'ok': False, 'message': 'Invalid request.'}, 400
        try:
            result = adopt_season(title=body['title'], name=body['name'])
        except AdoptRefused as error:
            return {'ok': False, 'message': ADOPT_MESSAGES.get(error.args[0], 'Refused; nothing was changed.')}, 409
        except StateLockBusy:
            return {'ok': False, 'message': 'A scan or settings operation holds the lock. Try again shortly.'}, 409
        except Exception:
            return {'ok': False, 'message': 'Could not adopt the folder. Sonarr may have been changed; check the season.'}, 409
        return {'ok': True, **result}

    @bp.post('/api/return-season')
    def return_season():
        from re import fullmatch
        from app.state_lock import StateLockBusy
        from app.tv_season_adopt import AdoptRefused, adopt_season
        if not is_admin():
            return {'ok': False, 'message': 'Administrator access required.'}, 403
        body = request.get_json(silent=True)
        token = body.get('csrf') if isinstance(body, dict) else None
        origin = request.headers.get('Origin')
        if (not origin or urlsplit(origin).netloc != request.host or not isinstance(token, str)
                or not session.get('upcoming_csrf')
                or not hmac.compare_digest(token.encode(), session['upcoming_csrf'].encode())):
            return {'ok': False, 'message': 'Invalid request. Reload the page.'}, 403
        if set(body) != {'csrf', 'title', 'name'}:
            return {'ok': False, 'message': 'Invalid request.'}, 400
        found = fullmatch(r'Season ([0-9]{1,4})', body['name']) if isinstance(body['name'], str) else None
        if not found or not 1 <= int(found[1]) <= 99:
            return {'ok': False, 'message': 'Invalid request.'}, 400
        try:
            try:
                adopt_season(title=body['title'], name=body['name'])
            except AdoptRefused as error:
                if error.args[0] != 'already_tracked':
                    raise
            user = getattr(g, 'user', None) or {}
            removal_marks.add('TV', body['title'], by=user.get('name') or 'administrator', season=int(found[1]),
                              note='Return to the show requested from the dashboard', action='restore')
        except AdoptRefused as error:
            return {'ok': False, 'message': ADOPT_MESSAGES.get(error.args[0], 'Refused; nothing was changed.')}, 409
        except StateLockBusy:
            return {'ok': False, 'message': 'A scan or settings operation holds the lock. Try again shortly.'}, 409
        except (removal_marks.MarksRefused, removal_marks.MarksUnavailable):
            return {'ok': False, 'message': 'The folder was adopted but the return request could not be saved. Try Return again.'}, 409
        except Exception:
            return {'ok': False, 'message': 'Could not complete the request. Sonarr may have been changed; check the season.'}, 409
        return {'ok': True, 'message': 'Return requested.'}

    return bp
