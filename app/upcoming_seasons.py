"""What the next scan could do with individual TV seasons. Read-only; an estimate that authorizes nothing."""
import time

from app import removal_marks
from app.bottleneck_report import STAGE_SECTIONS
from app.media_libraries import split_media_key
from app.season_skip_causes import cause_for, CAUSES
from app.tv_season_holding import CHECK_REASONS
from app.tv_season_policy import ARCHIVE

LIMIT = 40
SECONDS = 20


def local_candidates(state):
    """TV shows the scan will look at for season work, known from saved state alone: staged or marked."""
    titles = set()
    archive = state.get(ARCHIVE, {})
    for key in (archive if isinstance(archive, dict) else ()):
        parts = key.split('/') if isinstance(key, str) else ()
        if len(parts) == 3 and parts[0] == 'TV':
            titles.add(parts[1])
    try:
        entries = removal_marks.entries()
    except removal_marks.MarksUnavailable:
        entries = ()  # An unreadable list can only make the scan do less.
    titles.update(entry['title'] for entry in entries if entry['library'] == 'TV' and entry['season'] is not None)
    return titles


def all_tv_titles(state):
    """TV shows the scan treats as Waiting or Keep, for the thorough check that looks for the one-season tag."""
    titles = set()
    for stage, section in STAGE_SECTIONS:
        records = state.get(section, {})
        if stage not in ('Waiting', 'Keep') or not isinstance(records, dict):
            continue
        for key in records:
            try:
                library, title = split_media_key(key)
            except (ValueError, TypeError, AttributeError):
                continue
            if library == 'TV':
                titles.add(title)
    return titles


def _rows(plan, title):
    rows = []
    for action, numbers, text in (('Stage', plan.stage, 'Moves to Leaving Soon'),
                                  ('Return', plan.restore, 'Moves back to the show')):
        for number in numbers:
            rows.append({'title': title, 'season': number, 'action': action, 'detail': text})
    return rows


def season_preview(titles, *, settings, load_state, review=None, clock=time.monotonic):
    """(rows, idle, unverified, skipped): per-season actions the next live scan could take.

    Each show is checked with the same read-only planner as Tracking Review. A show that cannot be
    verified is listed as unverified, never guessed. Stops at the time limit and reports what was left.
    """
    if review is None:
        from app.tv_season_review import inspect_show as review
    rows, idle, unverified = [], [], []
    deadline = clock() + SECONDS
    ordered = sorted(titles, key=lambda title: (title.casefold(), title))
    for index, title in enumerate(ordered):
        if clock() > deadline or index >= LIMIT:
            return rows, idle, unverified, ordered[index:]
        try:
            inspected = review(title, settings, load_state)
        except (OSError, RuntimeError, ValueError, StopIteration, KeyError, TypeError) as error:
            unverified.append({'title': title, 'detail': CAUSES.get(cause_for(error), CHECK_REASONS['season_preflight_error'])})
            continue
        plan = inspected['plan']
        if plan.blocked:
            unverified.append({'title': title, 'detail': CHECK_REASONS['season_plan_blocked']})
        elif plan.stage or plan.restore:
            rows.extend(_rows(plan, title))
        else:
            tags = {str(tag).casefold() for tag in inspected.get('tags') or ()}
            reason = ('keep_all_tag' if tags & {'keep-all', 'keep-all-seasons', 'keep-forever'}
                      else 'seasons_in_holding' if inspected.get('staged')
                      else 'only_latest_season' if 'one-season' in tags and plan.latest is not None
                      else 'no_season_choices')
            idle.append({'title': title, 'detail': CHECK_REASONS[reason]})
    return rows, idle, unverified, []
