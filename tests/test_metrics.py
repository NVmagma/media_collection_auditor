from app.media_libraries import media_key_for
from app.metrics import render


def test_counts_current_stage_once_without_titles():
    key = media_key_for('Movies', 'Secret Title (2001)')
    text = render(state={'first_seen': {key: 'x'}, 'queued': {key: 'y'}}, libraries=['Movies'],
                  run={'execution_blocked': True}, revision=None,
                  history=[{'finished_at': '2026-01-01T00:00:00+00:00', 'result': 'failed', 'deletions_completed': 0}])
    assert 'auditor_titles{library="Movies",stage="Holding"} 1' in text
    assert 'auditor_titles{library="Movies",stage="Waiting"} 0' in text
    assert 'auditor_execution_blocked 1' in text and 'auditor_last_scan_success 0' in text
    assert 'Secret' not in text


def test_endpoint_needs_the_read_only_token(monkeypatch):
    from app import web
    from app.web import app
    token = 'a' * 40
    monkeypatch.setitem(web.authorize_summary.__globals__, 'setting', lambda key, *_: token if key == 'INTEGRATION_API_TOKEN' else '')
    client = app.test_client()
    assert client.get('/metrics').status_code == 401
    assert client.get('/metrics', headers={'Authorization': 'Bearer ' + 'b' * 40}).status_code == 401
    assert client.get('/metrics', headers={'Authorization': 'Bearer ' + token}).status_code in (200, 503)
