"""Per-show season results are explained from the newest completed live scan."""
from app.tv_season_holding import last_season_check
from app.tv_season_policy import SeasonPlan
from app.tv_season_worker import _idle_reason


def test_idle_reasons():
    def review(tags, staged=(), latest=2):
        return {'tags': tags, 'staged': dict.fromkeys(staged), 'plan': SeasonPlan(latest=latest)}
    assert _idle_reason(review({'one-season', 'keep-all'})) == 'keep_all_tag'
    assert _idle_reason(review({'one-season'}, staged=(1,))) == 'seasons_in_holding'
    assert _idle_reason(review({'one-season'})) == 'only_latest_season'
    assert _idle_reason(review(set(), latest=None)) == 'no_season_choices'


def test_newest_completed_live_scan_is_used_and_unknown_reasons_dropped():
    def record(reason, **extra):
        return {'dry_run': False, 'result': 'completed', 'finished_at': '2026-12-08T10:03:00+00:00',
                'skipped_season_actions': [{'title': 'Show', 'season': None, 'reason': reason}], **extra}
    history = [record('keep_all_tag', dry_run=True), record('keep_all_tag', result='failed'),
               record('only_latest_season'), record('keep_all_tag')]
    check = last_season_check(history)
    assert check['rows'][0]['title'] == 'Show' and 'No older season' in check['rows'][0]['detail']
    assert check['checked']
    assert last_season_check([record('<unknown>')]) is None
    assert last_season_check([]) is None
