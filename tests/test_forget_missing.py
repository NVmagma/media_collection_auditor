"""Forgetting a missing title removes only its tracking record, and only when safe."""
import json

import pytest

from app.json_forget_missing import ForgetRefused, forget
from app.json_scan_control import initialize_control
from app.json_tracking_store import JsonTrackingStore
from datetime import datetime, timedelta, timezone
import web
from app.orphan_inventory import VIDEO_SUFFIXES


def test_mk3d_is_a_video_suffix():
    assert '.mk3d' in VIDEO_SUFFIXES


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('AUDITOR_WORKER_MODE', 'json_serialized')
    values = {'DRY_RUN': 'false', 'ENABLE_MOVIES': 'true', 'ENABLE_TV': 'false',
              'STATE_FILE': str(tmp_path / 'state.json')}
    roots = {}
    for name, field, suffix in (('Waiting', 'TRANSIENT', ''), ('Holding', 'HOLDING', '_hold'),
                                ('Keep', 'KEEP', '_keep'), ('Removal', 'REMOVAL', '_removal')):
        path = tmp_path / ('Movies' + suffix); path.mkdir(); roots[name] = path
        values['RADARR_' + field + '_PATH'] = str(path)
    state = {key: {} for key in ('first_seen', 'queued', 'keep_seen', 'in_removal', 'arr_sync_pending')}
    state['first_seen'] = {'Gone': '2026-01-01T01:02:03', 'Here': '2026-01-01T01:02:03'}
    state['queued'] = {'Gone': '2026-01-02T01:02:03'}
    store = JsonTrackingStore(values['STATE_FILE']); store.path.write_text(json.dumps(state))
    with store.session() as session:
        initialize_control(session, previous_started_at=datetime(2026, 1, 20, tzinfo=timezone.utc) - timedelta(minutes=30))
    (roots['Waiting'] / 'Here').mkdir()
    return values, roots, store


def saved(store):
    return json.loads(store.path.read_text())


def test_forgets_only_the_requested_stage_record(env):
    values, _, store = env
    result = forget(library='Movies', title='Gone', stage='Waiting', settings=values)
    assert result['status'] == 'record_forgotten' and result['media_actions_performed'] is False
    state = saved(store)
    assert 'Gone' not in state['first_seen'] and 'Here' in state['first_seen'] and 'Gone' in state['queued']


@pytest.mark.parametrize('where', ['Waiting', 'Holding', 'Removal'])
def test_refuses_when_folder_exists_in_any_stage(env, where):
    values, roots, store = env
    (roots[where] / 'gone').mkdir()  # case variant still counts
    before = store.path.read_bytes()
    with pytest.raises(ForgetRefused) as error:
        forget(library='Movies', title='Gone', stage='Waiting', settings=values)
    assert error.value.args[0] == 'folder_exists' and store.path.read_bytes() == before


def test_refuses_in_dry_run_unknown_record_and_unreadable_root(env):
    values, roots, store = env
    with pytest.raises(ForgetRefused) as error:
        forget(library='Movies', title='Gone', stage='Waiting', settings={**values, 'DRY_RUN': 'true'})
    assert error.value.args[0] == 'dry_run'
    with pytest.raises(ForgetRefused) as error:
        forget(library='Movies', title='Nope', stage='Waiting', settings=values)
    assert error.value.args[0] == 'record_not_found'
    roots['Keep'].rmdir()
    with pytest.raises(ForgetRefused) as error:
        forget(library='Movies', title='Gone', stage='Waiting', settings=values)
    assert error.value.args[0] == 'library_unreadable'
    assert 'Gone' in saved(store)['first_seen']


def test_refuses_with_pending_sync(env):
    values, _, store = env
    state = saved(store); state['arr_sync_pending'] = {'Other': {'stage': 'holding', 'root': '/x'}}
    store.path.write_text(json.dumps(state))
    with pytest.raises(ForgetRefused) as error:
        forget(library='Movies', title='Gone', stage='Waiting', settings=values)
    assert error.value.args[0] == 'pending_operation'


def test_health_issue_offers_forget_only_for_missing_folder():
    stages = {'Waiting': [], 'Holding': [], 'Removal': [], 'Keep': []}
    state = {'first_seen': {'Film': 'x'}, 'queued': {}, 'in_removal': {}, 'keep_seen': {}}
    issues = web.collection_health(state, stages, [])
    assert issues[0]['forget_stage'] == 'Waiting'
    stages['Holding'] = [{'library': 'Movies', 'title': 'Film', 'since': 'x'}]
    assert all('forget_stage' not in issue for issue in web.collection_health(state, stages, []))


def test_route_requires_admin_and_csrf(monkeypatch):
    client = web.app.test_client()
    monkeypatch.setattr(web, 'admin_authorized', lambda: False)
    assert client.post('/api/forget-missing', json={}).status_code in (401, 403)


def signed_in_admin(monkeypatch, values):
    from app import json_forget_missing
    monkeypatch.setattr(web, 'current_user', lambda: {'name': 'Synthetic admin', 'admin': True})
    monkeypatch.setattr(json_forget_missing, 'policy_values', lambda settings: values)
    client = web.app.test_client()
    with client.session_transaction() as session:
        session['forget_missing_csrf'] = 'synthetic-token'
    return client


def post(client, title='Gone', **extra):
    body = {'csrf': 'synthetic-token', 'library': 'Movies', 'title': title, 'stage': 'Waiting', **extra}
    return client.post('/api/forget-missing', json=body, headers={'Origin': 'http://localhost'})


def test_route_forgets_the_record_and_leaves_media_alone(env, monkeypatch):
    values, roots, store = env
    client = signed_in_admin(monkeypatch, values)
    response = post(client)
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    assert response.get_json() == {'ok': True, 'status': 'record_forgotten', 'library': 'Movies', 'title': 'Gone',
                                   'stage': 'Waiting', 'removed_records': 1, 'media_actions_performed': False}
    state = saved(store)
    assert 'Gone' not in state['first_seen'] and 'Gone' in state['queued']
    assert (roots['Waiting'] / 'Here').is_dir()
    repeat = post(client)
    assert repeat.status_code == 409 and 'no longer exists' in repeat.get_json()['message']


def test_route_refusals_change_nothing(env, monkeypatch):
    values, _, store = env
    client = signed_in_admin(monkeypatch, values)
    before = store.path.read_bytes()
    kept = post(client, title='Here')
    assert kept.status_code == 409 and 'record was kept' in kept.get_json()['message']
    assert post(client, path='/anywhere').status_code == 400
    assert post(client, csrf='wrong').status_code == 403
    body = {'csrf': 'synthetic-token', 'library': 'Movies', 'title': 'Gone', 'stage': 'Waiting'}
    assert client.post('/api/forget-missing', json=body).status_code == 403
    assert store.path.read_bytes() == before
