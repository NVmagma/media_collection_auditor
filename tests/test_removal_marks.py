"""The local removal list acts like the not-at-all tag, never touches media, and cannot override protection."""
import pytest
from flask import Flask

from app import protected_titles, removal_marks
from app.jellyfin_collection import collect_title_observation
from app.upcoming_web import create_blueprint
from tests.test_jellyfin_collection import NOW, item, transport


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(removal_marks, 'MARKS_FILE', tmp_path / 'marks.json')
    monkeypatch.setattr(protected_titles, 'PROTECTED_FILE', tmp_path / 'protected.json')
    removal_marks._cache.update(identity=None, entries={})
    protected_titles._cache.update(identity=None, entries={})
    return tmp_path


def observe():
    pages = {'u1': [item(tags=[])], 'u2': [item(tags=[])]}
    return collect_title_observation(fetch=transport(pages), jellyfin_type='Movie', folder='Movie',
                                     media_key='Movies/Movie', now=NOW, page_size=10)


def test_marked_title_gets_the_disliked_signal_only():
    assert observe()['signals']['disliked'] is False
    assert removal_marks.add('Movies', 'Movie', by='t') is True
    assert removal_marks.add('Movies', 'Movie', by='t') is False
    signals = observe()['signals']
    assert signals['disliked'] is True and not signals['protected'] and not signals['keep']


def test_damaged_list_marks_nothing_and_does_not_block(files):
    (files / 'marks.json').write_text('not json')
    removal_marks._cache.update(identity=None, entries={})
    result = observe()
    assert result['status'] == 'shape_valid_untrusted' and result['signals']['disliked'] is False
    with pytest.raises(removal_marks.MarksUnavailable):
        removal_marks.marked_pairs()


def test_mark_endpoint_needs_admin_origin_token_and_refuses_protected_titles():
    admin = [False]
    app = Flask(__name__)
    app.secret_key = 'synthetic'
    app.register_blueprint(create_blueprint(is_admin=lambda: admin[0], observations=lambda: None))
    client = app.test_client()
    with client.session_transaction() as saved:
        saved['upcoming_csrf'] = 'token'

    def post(title='Old', token='token', origin='http://localhost'):
        return client.post('/api/remove-title', headers={'Origin': origin},
                           json={'csrf': token, 'library': 'Movies', 'title': title}).status_code
    assert post() == 403
    admin[0] = True
    assert post(token='no') == 403 and post(origin='http://elsewhere') == 403
    assert removal_marks.marked_pairs() == frozenset()
    protected_titles.add('Movies', 'Safe', by='t')
    assert post('Safe') == 409 and removal_marks.marked_pairs() == frozenset()
    assert post() == 200 and removal_marks.marked_pairs() == {('Movies', 'Old')}


def test_season_marks_are_separate_from_title_marks():
    assert removal_marks.add('TV', 'Show', by='t', season=2) is True
    assert removal_marks.add('TV', 'Show', by='t', season=2) is False
    assert removal_marks.marked_seasons('TV', 'Show') == {2}
    assert removal_marks.marked_pairs() == frozenset() and removal_marks.is_marked('TV/Show') is False
    with pytest.raises(removal_marks.MarksRefused):
        removal_marks.add('TV', 'Show', by='t', season=0)
    removal_marks.add('TV', 'Show', by='t')
    assert removal_marks.is_marked('TV/Show') is True and removal_marks.marked_seasons('TV', 'Show') == {2}


def test_marked_seasons_are_staged_but_keep_tags_and_missing_seasons_win():
    from app.tv_season_policy import plan_seasons
    args = dict(active=[1, 2, 3], leaving_soon=[], verified=True)
    assert plan_seasons(tags=[], marked=[2], **args).stage == (2,)
    assert plan_seasons(tags=[], marked=[9, 0], **args).stage == ()
    assert plan_seasons(tags=['keep-all-seasons'], marked=[2], **args).stage == ()
    assert plan_seasons(tags=['keep-forever'], marked=[2], **args).stage == ()
    assert plan_seasons(tags=['one-season'], marked=[3], **args).stage == (1, 2, 3)
    assert plan_seasons(tags=['one-season'], marked=[], active=[1, 2], leaving_soon=[3], verified=True).restore == (3,)
    assert plan_seasons(tags=['one-season'], marked=[3], active=[1, 2], leaving_soon=[3], verified=True).restore == ()
    assert plan_seasons(tags=[], marked=[2], active=[1, 2], leaving_soon=[], verified=False).blocked is True


def test_season_endpoint_validates_the_number_and_library():
    app = Flask(__name__)
    app.secret_key = 'synthetic'
    app.register_blueprint(create_blueprint(is_admin=lambda: True, observations=lambda: None))
    client = app.test_client()
    with client.session_transaction() as saved:
        saved['upcoming_csrf'] = 'token'

    def post(**fields):
        return client.post('/api/remove-title', headers={'Origin': 'http://localhost'},
                           json={'csrf': 'token', 'library': 'TV', 'title': 'Show', **fields}).status_code
    assert post(season=0) == 400 and post(season='2') == 400 and post(season=2, library='Movies') == 400
    assert post(season=2) == 200 and removal_marks.marked_seasons('TV', 'Show') == {2}


def test_return_marks_restore_a_staged_season_and_replace_a_remove_mark():
    from app.tv_season_policy import plan_seasons
    removal_marks.add('TV', 'Show', by='t', season=2)
    removal_marks.add('TV', 'Show', by='t', season=2, action='restore')
    assert removal_marks.marked_seasons('TV', 'Show') == frozenset() and removal_marks.restore_seasons('TV', 'Show') == {2}
    assert removal_marks.any_season_marks('TV', 'Show') is True
    with pytest.raises(removal_marks.MarksRefused):
        removal_marks.add('TV', 'Show', by='t', action='restore')
    args = dict(active=[1, 3], leaving_soon=[2], verified=True)
    assert plan_seasons(tags=[], restore_marked=[2], **args).restore == (2,)
    assert plan_seasons(tags=[], restore_marked=[], **args).restore == ()
    assert plan_seasons(tags=[], restore_marked=[7], **args).restore == ()
    assert plan_seasons(tags=['one-season'], restore_marked=[2], **args).restore == (2,)
    assert 2 not in plan_seasons(tags=['one-season'], restore_marked=[2], **args).stage
    assert plan_seasons(tags=[], restore_marked=[2], active=[1, 3], leaving_soon=[2], verified=False).blocked is True
    assert removal_marks.clear_season('TV', 'Show', 2, 'remove') is False
    assert removal_marks.clear_season('TV', 'Show', 2, 'restore') is True
    assert removal_marks.any_season_marks('TV', 'Show') is False
