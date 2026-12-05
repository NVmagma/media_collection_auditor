"""Step 3 roadmap #2: read-only integration/API representation of individual staged seasons."""
import json
import os
from pathlib import Path
import sys

import pytest

os.environ.setdefault('WEB_SESSION_SECRET', 'test-only-integration-session-secret')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import web  # noqa: E402

TOKEN = 'disposable_integration_token_0123456789'
AUTH = {'Authorization': 'Bearer ' + TOKEN}
KEY = 'json_worker_control'
ARCHIVE = 'tv_leaving_soon_seasons'


def _state(archive):
    return {
        KEY: {'schema_version': 1, 'last_started_at': '2024-01-01T00:00:00+00:00',
              'last_result': 'completed', 'trigger': 'manual', 'journal': None},
        'first_seen': {}, 'queued': {}, 'in_removal': {}, 'keep_seen': {}, 'arr_sync_pending': {},
        ARCHIVE: archive,
    }


@pytest.fixture
def api(tmp_path, monkeypatch):
    state = tmp_path / 'state.json'
    monkeypatch.setattr(web, 'STATE_FILE', str(state))
    monkeypatch.setenv('INTEGRATION_API_TOKEN', TOKEN)
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    monkeypatch.setattr(web, 'current_user', lambda: None)
    monkeypatch.setattr(web.requests.sessions.Session, 'request',
                        lambda *a, **kw: pytest.fail('No network collection permitted'))
    return web.app.test_client(), state


def test_staged_seasons_lists_individual_seasons_read_only(api):
    client, state = api
    state.write_text(json.dumps(_state({
        'TV/Show/1': {'name': 'Season 01', 'staged_at': '2024-01-01T00:00:00+00:00'},
        'TV/Show/2': {'name': 'Season 02', 'staged_at': '2024-01-02T00:00:00+00:00'},
    })))
    r = client.get('/api/v1/staged-seasons', headers=AUTH)
    assert r.status_code == 200
    body = r.json
    assert body['schema_version'] == 1 and body['status'] == 'advisory_only'
    assert body['read_only'] is True and body['media_actions_authorized'] is False
    assert body['total'] == 2 and body['incomplete'] is False
    seasons = {(row['title'], row['season']) for row in body['items']}
    assert seasons == {('Show', 1), ('Show', 2)}
    # per-season, not whole-title; no private paths/secrets in output
    blob = json.dumps(body)
    assert 'holding_parent' not in blob and 'active_parent' not in blob
    assert 'token' not in blob.lower()


def test_staged_seasons_invalid_query_rejected(api):
    client, state = api
    state.write_text(json.dumps(_state({})))
    assert client.get('/api/v1/staged-seasons?x=1', headers=AUTH).status_code == 400


def test_staged_seasons_requires_title_details(api, monkeypatch):
    client, state = api
    state.write_text(json.dumps(_state({})))
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'false')
    assert client.get('/api/v1/staged-seasons', headers=AUTH).status_code == 404


def test_staged_seasons_unknown_state_blocks(api):
    client, state = api
    state.write_text('{not json')
    assert client.get('/api/v1/staged-seasons', headers=AUTH).status_code == 503


def test_staged_seasons_requires_read_only_token(api):
    client, state = api
    state.write_text(json.dumps(_state({})))
    assert client.get('/api/v1/staged-seasons').status_code == 401
