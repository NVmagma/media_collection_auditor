"""Opt-in weekly Discord message listing Holding titles for household members. Reads only."""
from datetime import datetime, timedelta

from app.bottleneck_report import _thresholds
from app.json_tracking_store import JsonTrackingStore
from app.media_libraries import configured_media_libraries, split_media_key
from app.operational_notifications import _deliver
from app.protected_titles import protected_pairs
from app.tv_season_deletion_policy import validate_season_deletion
from app.tv_season_policy import ARCHIVE

WEBHOOK = 'NOTIFY_FAMILY_DISCORD_WEBHOOK_URL'
ENABLED = 'NOTIFY_FAMILY_LEAVING_SOON'
FRIDAY = 4
LIMIT = 1900  # Discord refuses messages over 2000 characters.
SEASONS = 'TV Seasons'


def _on(settings, key, default='false'):
    return str(settings.get(key, default)).strip().lower() == 'true'


def leaving_titles(state, settings, protected):
    """(date, library, title) for Holding records, soonest first. Unreadable records are left out."""
    libraries = {lib.name: lib for lib in configured_media_libraries(settings, allow_none=True)}
    rows = []
    for key, since in state.get('queued', {}).items():
        try:
            library, title = split_media_key(key)
            if library not in libraries or (library, title) in protected:
                continue
            days = _thresholds(settings, libraries[library])['Holding']
            leaves = (datetime.fromisoformat(since) + timedelta(days=days)).date()
        except (ValueError, TypeError, OverflowError):
            continue
        rows.append((leaves, library, title))
    return sorted(rows)


def leaving_seasons(state, settings, protected, *, zone):
    """Staged seasons with their dates, only while season deletion is on; otherwise they do not leave."""
    try:
        if not validate_season_deletion(settings):
            return []
        days = int(settings.get('HOLDING_DAYS', '7'))
    except (ValueError, TypeError, RuntimeError):
        return []
    rows = []
    archive = state.get(ARCHIVE, {})
    for key, record in (archive.items() if isinstance(archive, dict) else ()):
        try:
            library, title, season = key.split('/')
            if (library, title) in protected:
                continue
            staged = datetime.fromisoformat(record['staged_at'])
            if staged.tzinfo is None:
                continue
            leaves = (staged + timedelta(days=days)).astimezone(zone).date()
            rows.append((leaves, SEASONS, f'{title}, Season {int(season)}'))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            continue
    return sorted(rows)


def _plain(text):
    """Keep a folder name from being read as Discord formatting or a link."""
    text = ''.join(' ' if ord(c) < 32 else c for c in text)
    for mark in '\\*_~`|>[]()':
        text = text.replace(mark, '\\' + mark)
    return text.replace('://', ':​//')


def compose(rows, *, today, favorites_keep):
    """The message text, or None when nothing is leaving."""
    if not rows:
        return None
    footer = ('\nWant to keep one? Tap the heart (favorite) on it in Jellyfin.' if favorites_keep
              else '\nWant to keep one? Let your server admin know.')
    if any(row[1] == SEASONS for row in rows):
        footer += '\nTo keep a TV season, heart the show in TV Shows (not the Leaving Soon copy).'
    lines, library_shown, shown = ['**Leaving Soon on Jellyfin**'], None, 0
    for leaves, library, title in sorted(rows, key=lambda row: (row[1], row[0], row[2])):
        when = 'any day now' if leaves <= today else f'{leaves:%a %b} {leaves.day}'
        extra = ([f'\n__{_plain(library)}__'] if library != library_shown else []) + [f'• {_plain(title)}: {when}']
        if len('\n'.join(lines + extra + [footer])) > LIMIT - 40:
            lines.append(f'…and {len(rows) - shown} more in Leaving Soon.')
            break
        lines += extra
        library_shown, shown = library, shown + 1
    return '\n'.join(lines + [footer])


def preview(settings, *, now):
    """The message text the family would receive now, or None when nothing is leaving. Sends nothing."""
    with JsonTrackingStore(settings.get('STATE_FILE', '/app/logs/auditor_state.json')).session() as session:
        session.verify()
        protected = protected_pairs()
        rows = (leaving_titles(session.state, settings, protected)
                + leaving_seasons(session.state, settings, protected, zone=now.tzinfo))
    return compose(rows, today=now.date(), favorites_keep=_on(settings, 'FAVORITES_TRIGGER_KEEP', 'true'))


def send(settings, *, now, deliver=_deliver, test=False):
    """Return 'sent', 'empty', 'no_destination' or 'failed'. Never changes tracking or media."""
    url = settings.get(WEBHOOK) or ''
    if not url:
        return 'no_destination'
    try:
        with JsonTrackingStore(settings.get('STATE_FILE', '/app/logs/auditor_state.json')).session() as session:
            session.verify()
            protected = protected_pairs()
            rows = (leaving_titles(session.state, settings, protected)
                    + leaving_seasons(session.state, settings, protected, zone=now.tzinfo))
        message = compose(rows, today=now.date(), favorites_keep=_on(settings, 'FAVORITES_TRIGGER_KEEP', 'true'))
        if message is None:
            if not test:
                return 'empty'
            message = '**Leaving Soon on Jellyfin**\nNothing is leaving right now.'
        if test:
            message = '(Test) ' + message
        return 'sent' if deliver('discord', url, '', {'message': message}) else 'failed'
    except Exception:
        return 'failed'


def after_scheduled_scan(record, settings, *, now, deliver=_deliver):
    """Send on Fridays after a completed live daily scan. `now` is in the schedule's time zone."""
    if (not _on(settings, ENABLED) or record.get('trigger') != 'scheduled' or record.get('dry_run') is not False
            or record.get('result') != 'completed' or now.weekday() != FRIDAY):
        return None
    outcome = send(settings, now=now, deliver=deliver)
    print('[LEAVING SOON] ' + {'sent': 'Weekly message sent.', 'empty': 'Nothing leaving; no message sent.',
          'no_destination': 'No family webhook is saved.',
          'failed': 'The weekly message could not be confirmed; it is not retried.'}[outcome], flush=True)
    return outcome
