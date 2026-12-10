import json

from app.season_skip_causes import CAUSES, MESSAGES, cause_for
from app.tv_season_holding import last_season_check


def test_recognised_messages_map_to_a_known_cause():
    assert set(MESSAGES.values()) <= set(CAUSES) and set(CAUSES) == set(MESSAGES.values())
    assert cause_for(RuntimeError('Sonarr show path could not be verified')) == 'sonarr_unverified'
    assert cause_for(ValueError('Season Holding must be separate from whole-title stages')) == 'settings_unsafe'


def test_unrecognised_or_odd_errors_are_not_classified_and_never_echoed():
    assert cause_for(RuntimeError('mount mismatch at /private/movies/Show secret-token')) is None
    assert cause_for(RuntimeError()) is None and cause_for(OSError(13, 'denied')) is None and cause_for('text') is None
    assert not any('/' in text or 'secret' in text for text in CAUSES.values())


def test_every_raised_constant_message_in_the_season_code_is_classified():
    """A new safety check added later should get a cause, or be left generic on purpose."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / 'app'
    raised = set()
    for name in ('tv_season_review.py', 'tv_season_move.py', 'tv_season_delete.py', 'tv_season_worker.py'):
        raised |= set(re.findall(r"raise (?:RuntimeError|ValueError)\('([^']+)'\)", (root / name).read_text()))
    # Argument validation that cannot fail for a scanned show stays generic on purpose.
    assert raised - set(MESSAGES) <= {'Regular season required', 'Invalid TV show folder'}, sorted(raised - set(MESSAGES))


def test_history_row_shows_the_cause_for_preflight_errors_only():
    record = {'dry_run': False, 'result': 'completed', 'finished_at': None, 'skipped_season_actions': [
        {'title': 'A', 'season': None, 'reason': 'season_preflight_error', 'cause': 'sonarr_unverified'},
        {'title': 'B', 'season': None, 'reason': 'season_preflight_error'},
        {'title': 'C', 'season': None, 'reason': 'season_preflight_error', 'cause': 'not-a-cause'},
        {'title': 'D', 'season': None, 'reason': 'no_season_choices', 'cause': 'sonarr_unverified'}]}
    rows = {row['title']: row['detail'] for row in last_season_check([record])['rows']}
    assert rows['A'] == CAUSES['sonarr_unverified']
    assert rows['B'] == rows['C'] and 'safety check failed' in rows['B']
    assert 'Sonarr' not in rows['D']
