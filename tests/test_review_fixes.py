from flask import Flask
from app.review_fixes_web import create_blueprint


def client(*, admin=True, running=False, fail=False, calls=None):
    calls = [] if calls is None else calls
    def send(values):
        calls.append(values)
        if fail: raise RuntimeError('private detail')
    app = Flask(__name__)
    app.secret_key = 'synthetic'
    app.register_blueprint(create_blueprint(is_admin=lambda: admin, load_settings=lambda: {'x': 'y'},
        scan_active=lambda: running, send=send))
    browser = app.test_client()
    with browser.session_transaction() as saved: saved['review_fix_csrf'] = 'token'
    return browser


def post(browser, token='token', origin='http://localhost'):
    return browser.post('/api/jellyfin-rescan', json={'csrf': token}, headers={'Origin': origin})


def test_rescan_is_sent_once_per_cooldown():
    calls = []
    browser = client(calls=calls)
    assert post(browser).status_code == 200
    assert post(browser).status_code == 429
    assert len(calls) == 1


def test_rescan_refusals_never_contact_jellyfin():
    calls = []
    assert post(client(admin=False, calls=calls)).status_code == 403
    assert post(client(calls=calls), token='wrong').status_code == 403
    assert post(client(calls=calls), origin='http://elsewhere').status_code == 403
    assert post(client(running=True, calls=calls)).status_code == 409
    assert calls == []


def test_rescan_failure_hides_details():
    response = post(client(fail=True))
    assert response.status_code == 502 and 'private' not in response.get_data(as_text=True)


def test_held_titles_come_from_latest_scan_only():
    from app.web import jellyfin_held_titles
    from app.media_libraries import media_key_for
    row = {'reason': 'jellyfin_unavailable', 'media_key': media_key_for('Movies', 'Held (2005)')}
    other = {'reason': 'waiting_period', 'media_key': media_key_for('Movies', 'Fine (2001)')}
    assert jellyfin_held_titles([{'json_decisions': [row, other]}]) == [('Movies', 'Held (2005)')]
    assert jellyfin_held_titles([{'json_decisions': [other]}, {'json_decisions': [row]}]) == []
    assert jellyfin_held_titles([]) == []
