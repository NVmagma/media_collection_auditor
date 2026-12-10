from datetime import datetime, timedelta

from flask import Flask

from app import protected_titles
from app.media_libraries import media_key_for
from app.upcoming import due_titles, folder_size
from app.upcoming_web import create_blueprint

NOW = datetime(2026, 1, 31, 10)


def key(title):
    return media_key_for('Movies', title)


def test_due_titles_split_by_outcome():
    old, new = (NOW - timedelta(days=40)).isoformat(), (NOW - timedelta(days=1)).isoformat()
    state = {'first_seen': {key('Fresh'): new, key('Old'): old}, 'in_removal': {key('Gone'): old, key('Saved'): old}}
    groups = due_titles(state=state, history=[], settings={'ENABLE_MOVIES': 'true'}, at=NOW,
                        protected={('Movies', 'Saved')})
    assert [row['title'] for row in groups['holding']] == ['Old']
    assert [row['title'] for row in groups['delete']] == ['Gone']
    assert [row['title'] for row in groups['protected']] == ['Saved']


def test_folder_size_is_complete_or_unknown(tmp_path):
    (tmp_path / 'sub').mkdir()
    (tmp_path / 'sub' / 'a.mkv').write_bytes(b'12345')
    assert folder_size(str(tmp_path), float('inf')) == 5
    assert folder_size(str(tmp_path), -1) is None
    assert folder_size(str(tmp_path / 'missing'), float('inf')) is None


def test_protect_requires_admin_origin_and_token(monkeypatch, tmp_path):
    monkeypatch.setattr(protected_titles, 'PROTECTED_FILE', tmp_path / 'protected.json')
    admin = [False]
    app = Flask(__name__)
    app.secret_key = 'synthetic'
    app.register_blueprint(create_blueprint(is_admin=lambda: admin[0], observations=lambda: None))
    client = app.test_client()
    with client.session_transaction() as saved:
        saved['upcoming_csrf'] = 'token'
    def post(token='token', origin='http://localhost'):
        return client.post('/api/protect-title', headers={'Origin': origin},
                           json={'csrf': token, 'library': 'Movies', 'title': 'Old'}).status_code
    assert post() == 403
    admin[0] = True
    assert post(token='no') == 403 and post(origin='http://elsewhere') == 403
    assert protected_titles.protected_pairs() == frozenset()
    assert post() == 200
    assert protected_titles.protected_pairs() == {('Movies', 'Old')}


def test_title_skipped_by_last_scan_is_listed_as_held():
    old = (NOW - timedelta(days=40)).isoformat()
    record = {'worker_mode': 'json_serialized', 'result': 'completed', 'title_details': {
        'schema_version': 1, 'total_records': 1, 'items': [{'library': 'Movies', 'title': 'Stuck', 'stage': 'Waiting',
            'destination': None, 'reason_code': 'jellyfin_unavailable', 'outcome': 'skipped'}]}}
    groups = due_titles(state={'first_seen': {key('Stuck'): old}}, history=[record],
                        settings={'ENABLE_MOVIES': 'true'}, at=NOW, protected=set())
    assert [row['title'] for row in groups['held']] == ['Stuck'] and not groups['holding']
    assert 'Jellyfin' in groups['held'][0]['note']


def test_staged_seasons_show_when_deletion_is_on(monkeypatch):
    from zoneinfo import ZoneInfo
    from app import upcoming

    state = {'tv_leaving_soon_seasons': {'TV/Show/1': {'staged_at': '2026-01-20T10:00:00+00:00'},
                                         'TV/Later/2': {'staged_at': '2026-01-30T10:00:00+00:00'}}}
    args = dict(state=state, settings={'HOLDING_DAYS': '7'}, at=NOW, zone=ZoneInfo('UTC'),
                protected={('TV', 'Later')})
    monkeypatch.setattr(upcoming, 'validate_season_deletion', lambda settings: False)
    assert upcoming.staged_season_deletions(**args) is None
    monkeypatch.setattr(upcoming, 'validate_season_deletion', lambda settings: True)
    rows = upcoming.staged_season_deletions(**args)
    assert [(r['title'], r['due'], r['protected']) for r in rows] == [('Show', True, False), ('Later', False, True)]


def test_leaving_soon_lists_holding_titles_soonest_first(monkeypatch, tmp_path):
    monkeypatch.setattr(protected_titles, 'PROTECTED_FILE', tmp_path / 'protected.json')
    state = {'queued': {key('Later'): datetime.now().isoformat(), key('Sooner'): (datetime.now() - timedelta(days=60)).isoformat()}}
    app = Flask(__name__, template_folder='../app/templates')
    app.secret_key = 'synthetic'
    app.add_url_rule('/title', 'title_page', lambda: '')
    app.context_processor(lambda: {'viewer': {'admin': False}})
    app.register_blueprint(create_blueprint(is_admin=lambda: False,
                                            observations=lambda: ({'ENABLE_MOVIES': 'true'}, NOW, state, {'execution_mode': 'scheduled_live_moves', 'permanent_deletion_authorized': True}, [])))
    html = app.test_client().get('/leaving-soon').get_data(as_text=True)
    assert 'whole titles <span class="state-on">on' in html and 'TV seasons <span class="state-off">off' in html
    assert html.index('Sooner') < html.index('Later') and 'Any day now' in html and 'protect-title' not in html


def test_title_page_offers_keep_only_to_admins_for_unprotected_non_keep_titles():
    app = Flask(__name__, template_folder='../app/templates')
    app.add_url_rule('/title', 'title_page', lambda: '')
    app.context_processor(lambda: {'viewer': {'admin': False}})
    item = {'stage': 'Holding', 'tracked_in': {}, 'next_step': {'to': None}, 'protected_locally': False}
    def page(csrf, **changes):
        with app.test_request_context():
            from flask import render_template
            return render_template('title.html', library='Movies', title='A', item={**item, **changes}, decisions=[],
                                   error=None, csrf=csrf)
    assert 'Keep this title' in page('t')
    assert 'Keep this title' not in page(None)
    assert 'Keep this title' not in page('t', protected_locally=True)
    assert 'Keep this title' not in page('t', stage='Keep')


def _review(plans, tags=()):
    from app.tv_season_policy import SeasonPlan

    def review(title, settings, load_state):
        plan = plans[title]
        if isinstance(plan, Exception):
            raise plan
        return {'plan': plan, 'tags': set(tags), 'staged': {}}
    return review


def test_season_preview_lists_stage_and_return_and_flags_unverified():
    from app.tv_season_policy import SeasonPlan
    from app.upcoming_seasons import season_preview
    plans = {'Alpha': SeasonPlan(latest=3, stage=(1, 2)), 'Beta': SeasonPlan(latest=2, restore=(1,)),
             'Gamma': SeasonPlan(blocked=True), 'Delta': RuntimeError('Sonarr show path could not be verified'),
             'Epsilon': SeasonPlan(latest=1)}
    rows, idle, unverified, left = season_preview(plans, settings=dict, load_state=dict, review=_review(plans))
    assert [(r['title'], r['season'], r['action']) for r in rows] == [
        ('Alpha', 1, 'Stage'), ('Alpha', 2, 'Stage'), ('Beta', 1, 'Return')]
    assert [row['title'] for row in unverified] == ['Delta', 'Gamma'] and left == []
    from app.season_skip_causes import CAUSES
    assert unverified[0]['detail'] == CAUSES['sonarr_unverified'] and 'Open the show' not in unverified[0]['detail']
    assert [row['title'] for row in idle] == ['Epsilon']


def test_season_preview_stops_at_the_time_limit():
    from app.tv_season_policy import SeasonPlan
    from app.upcoming_seasons import season_preview
    plans = {name: SeasonPlan(latest=2, stage=(1,)) for name in ('A', 'B', 'C')}
    ticks = iter([0, 0, 1000, 1000])
    rows, _, _, left = season_preview(plans, settings=dict, load_state=dict, review=_review(plans),
                                      clock=lambda: next(ticks))
    assert [row['title'] for row in rows] == ['A'] and left == ['B', 'C']


def test_local_candidates_are_staged_or_marked_tv_shows(monkeypatch, tmp_path):
    from app import removal_marks
    from app.tv_season_policy import ARCHIVE
    from app.upcoming_seasons import all_tv_titles, local_candidates
    monkeypatch.setattr(removal_marks, 'MARKS_FILE', tmp_path / 'marks.json')
    removal_marks.add('TV', 'Marked', by='test', season=2)
    removal_marks.add('TV', 'Whole Show', by='test')
    state = {ARCHIVE: {'TV/Staged/1': {}}, 'first_seen': {media_key_for('TV', 'Waiting Show'): 'x'},
             'in_removal': {media_key_for('TV', 'Leaving'): 'x'}}
    assert local_candidates(state) == {'Staged', 'Marked'}
    assert all_tv_titles(state) == {'Waiting Show'}


def test_next_scan_season_section_needs_retention_and_never_raises(monkeypatch):
    from app import upcoming_web
    assert upcoming_web._season_plans({'ENABLE_TV': 'true'}, {}, thorough=False) is None
    monkeypatch.setattr(upcoming_web, 'local_candidates', lambda state: {'Show'})
    monkeypatch.setattr(upcoming_web, 'season_preview', lambda titles, **kw: ([], [], [{'title': 'Show', 'detail': 'why'}], []))
    plans = upcoming_web._season_plans({'ENABLE_TV': 'true', 'ENABLE_TV_SEASON_RETENTION': 'true'}, {}, thorough=False)
    assert plans['unverified'][0]['title'] == 'Show' and plans['checked'] == 1 and not plans['thorough']
