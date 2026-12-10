"""The adopt endpoint needs an administrator, the same origin and a token, and only the expected fields."""
from flask import Flask

from app import tv_season_adopt
from app.upcoming_web import create_blueprint


def test_adopt_endpoint_checks_before_acting(monkeypatch):
    calls = []
    monkeypatch.setattr(tv_season_adopt, 'adopt_season', lambda **kw: calls.append(kw) or {'status': 'season_adopted'})
    admin = [False]
    app = Flask(__name__)
    app.secret_key = 'synthetic'
    app.register_blueprint(create_blueprint(is_admin=lambda: admin[0], observations=lambda: None))
    client = app.test_client()
    with client.session_transaction() as saved:
        saved['upcoming_csrf'] = 'token'

    def post(origin='http://localhost', **fields):
        body = {'csrf': 'token', 'title': 'Show', 'name': 'Season 02', **fields}
        return client.post('/api/adopt-season', headers={'Origin': origin}, json=body).status_code
    assert post() == 403
    admin[0] = True
    assert post(csrf='no') == 403 and post(origin='http://elsewhere') == 403 and post(extra=1) == 400
    assert calls == []
    assert post() == 200 and calls == [{'title': 'Show', 'name': 'Season 02'}]


def test_return_endpoint_adopts_then_marks_a_restore(monkeypatch, tmp_path):
    from app import removal_marks
    monkeypatch.setattr(removal_marks, 'MARKS_FILE', tmp_path / 'marks.json')
    removal_marks._cache.update(identity=None, entries={})
    calls = []
    monkeypatch.setattr(tv_season_adopt, 'adopt_season', lambda **kw: calls.append(kw) or {'status': 'season_adopted'})
    app = Flask(__name__)
    app.secret_key = 'synthetic'
    app.register_blueprint(create_blueprint(is_admin=lambda: True, observations=lambda: None))
    client = app.test_client()
    with client.session_transaction() as saved:
        saved['upcoming_csrf'] = 'token'

    def post(**fields):
        body = {'csrf': 'token', 'title': 'Show', 'name': 'Season 02', **fields}
        return client.post('/api/return-season', headers={'Origin': 'http://localhost'}, json=body).status_code
    assert post(name='Extras') == 400 and post(name='Season 00') == 400 and post(csrf='no') == 403 and calls == []
    assert post() == 200 and calls == [{'title': 'Show', 'name': 'Season 02'}]
    assert removal_marks.restore_seasons('TV', 'Show') == {2}


def test_return_for_an_already_staged_season_still_saves_the_restore_mark(monkeypatch, tmp_path):
    from app import removal_marks
    monkeypatch.setattr(removal_marks, 'MARKS_FILE', tmp_path / 'marks.json')
    removal_marks._cache.update(identity=None, entries={})

    def tracked(**kw):
        raise tv_season_adopt.AdoptRefused('already_tracked')
    monkeypatch.setattr(tv_season_adopt, 'adopt_season', tracked)
    app = Flask(__name__)
    app.secret_key = 'synthetic'
    app.register_blueprint(create_blueprint(is_admin=lambda: True, observations=lambda: None))
    client = app.test_client()
    with client.session_transaction() as saved:
        saved['upcoming_csrf'] = 'token'
    response = client.post('/api/return-season', headers={'Origin': 'http://localhost'},
                           json={'csrf': 'token', 'title': 'Show', 'name': 'Season 3'})
    assert response.status_code == 200 and removal_marks.restore_seasons('TV', 'Show') == {3}
