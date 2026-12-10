"""Step 3 roadmap #1: surface skipped season actions without changing behavior.

A skipped season is recorded (title, season, stable reason, error_type + app-internal
failure_sites only); no exception message or private path is stored; control flow,
session re-verification and journal safety are unchanged.
"""
import json

from app.json_scan_control import KEY
from app.tv_season_policy import ARCHIVE, SeasonPlan
from app.tv_season_worker import apply_season_plans


class _Session:
    def __init__(self):
        self.state = {KEY: {'journal': None}, ARCHIVE: {}}
        self.verified = 0
    def verify(self):
        self.verified += 1


class _Attempt:
    def __init__(self, session):
        self.session = session


def _settings():
    return {'ENABLE_TV_SEASON_RETENTION': 'true', 'HOLDING_DAYS': '7'}


def _run(monkeypatch, *, inspect_show, settings=None, skipped):
    settings = settings or _settings()
    session = _Session()
    monkeypatch.setattr('app.tv_season_worker.inspect_show', inspect_show)
    completed, deleted = [], []
    apply_season_plans(_Attempt(session), titles=['Show'], slots=1, settings=settings,
        read_settings=lambda: settings, completed=completed, deleted=deleted, now=None, skipped=skipped)
    return session, completed, deleted


def test_season_plan_blocked_is_recorded_and_nothing_moves(monkeypatch):
    skipped = []
    session, completed, deleted = _run(monkeypatch, skipped=skipped, inspect_show=lambda *a, **k: {
        'plan': SeasonPlan(blocked=True), 'staged': {}, 'active': {}})
    assert skipped == [{'title': 'Show', 'season': None, 'reason': 'season_plan_blocked'}]
    assert completed == [] and deleted == []


def test_no_season_choices_is_recorded(monkeypatch):
    skipped = []
    _run(monkeypatch, skipped=skipped, inspect_show=lambda *a, **k: {
        'plan': SeasonPlan(blocked=False), 'staged': {}, 'active': {}})
    assert skipped == [{'title': 'Show', 'season': None, 'reason': 'no_season_choices'}]


def test_preflight_error_is_recorded_without_message_or_paths(monkeypatch):
    skipped = []
    def boom(*a, **k):
        raise RuntimeError('mount mismatch at /private/movies/TV/Show/Season 1 secret-token-value')
    session, completed, deleted = _run(monkeypatch, skipped=skipped, inspect_show=boom)
    assert len(skipped) == 1
    entry = skipped[0]
    assert entry['title'] == 'Show' and entry['reason'] == 'season_preflight_error'
    assert entry['error_type'] == 'RuntimeError' and entry['failure_stage'] == 'tv_season_retention'
    blob = json.dumps(skipped)
    assert 'mount mismatch' not in blob and '/private/movies' not in blob and 'secret-token-value' not in blob
    assert completed == [] and deleted == []
    assert session.verified >= 1  # session re-verified before skipping; journal checked
    assert session.state[KEY]['journal'] is None


def test_journal_pending_rethrows_and_is_not_recorded_as_skipped(monkeypatch):
    import pytest
    skipped = []
    session = _Session()
    session.state[KEY]['journal'] = {'kind': 'tv_season_move'}
    def boom(*a, **k):
        raise RuntimeError('preflight')
    monkeypatch.setattr('app.tv_season_worker.inspect_show', boom)
    settings = _settings()
    with pytest.raises(RuntimeError):
        apply_season_plans(_Attempt(session), titles=['Show'], slots=1, settings=settings,
            read_settings=lambda: settings, completed=[], deleted=[], now=None, skipped=skipped)
    assert skipped == []


def test_skipped_none_keeps_prior_behavior(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError('x')
    session = _Session()
    monkeypatch.setattr('app.tv_season_worker.inspect_show', boom)
    settings = _settings()
    # skipped=None (default) must not error and must still continue
    apply_season_plans(_Attempt(session), titles=['Show'], slots=1, settings=settings,
        read_settings=lambda: settings, completed=[], deleted=[], now=None)


def test_recognised_failure_records_a_fixed_cause_but_still_no_message(monkeypatch):
    skipped = []
    def boom(*a, **k):
        raise RuntimeError('Sonarr show path could not be verified')
    _run(monkeypatch, skipped=skipped, inspect_show=boom)
    assert skipped[0]['cause'] == 'sonarr_unverified' and 'could not be verified' not in json.dumps(skipped)
