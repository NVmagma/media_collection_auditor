"""The action API only creates requests; live scans and record removals need an administrator's approval."""
import json
import os
import stat
from datetime import timedelta

import pytest

import web
from app import action_requests as store
from app.action_requests import ActionRefused
from tests.test_integration_api import api, AUTH, TOKEN  # noqa: F401  (api is a fixture)

ACTION_TOKEN = 'disposable_action_token_abcdefghij0123456789'
ACTION = {'Authorization': 'Bearer ' + ACTION_TOKEN}
ADMIN = {'name': 'Test Admin', 'admin': True}
ORIGIN = {'Origin': 'http://localhost'}


class FakeWorker:
    def __init__(self):
        self.dry_run = True
        self.calls = []
        self.forced_preview_calls = []
        self.result = {'status': 'queued'}

    def load_settings(self):
        return {'DRY_RUN': 'true' if self.dry_run else 'false'}

    def report(self):
        return {'status': 'advisory_only', 'running': False, 'queued': False}

    def request(self, *, expected_dry_run=None, force_preview=False):
        if not force_preview:
            self.calls.append(expected_dry_run)
        self.forced_preview_calls.append(force_preview)
        return self.result


@pytest.fixture
def actions(api, monkeypatch, tmp_path):  # noqa: F811
    client, state = api
    state.write_text(json.dumps({'queued': {'Gone Movie': '2024-01-01T00:00:00'}, 'first_seen': {'Other': '2024-02-01T00:00:00'}}))
    monkeypatch.setenv('ACTION_API_TOKEN', ACTION_TOKEN)
    monkeypatch.setenv('AUDITOR_WORKER_MODE', 'json_serialized')
    monkeypatch.setattr(store, 'REQUESTS_FILE', tmp_path / 'requests.json')
    monkeypatch.setattr(store, 'AUDIT_FILE', tmp_path / 'audit.jsonl')
    worker = FakeWorker()
    import app.json_worker_service as service
    monkeypatch.setattr(service, 'SERVICE', worker)
    forgotten = []
    import app.json_forget_missing as forget_module
    monkeypatch.setattr(forget_module, 'forget', lambda **kw: forgotten.append(kw) or {'status': 'record_forgotten'})
    return client, worker, forgotten, tmp_path


def post(client, path, body=None, headers=ACTION):
    return client.post('/api/v1/actions/' + path, headers=headers, data=json.dumps(body or {}),
                       content_type='application/json')


def audit_lines(tmp_path):
    return [json.loads(line) for line in (tmp_path / 'audit.jsonl').read_text().splitlines()]


# Credentials

def test_action_routes_are_disabled_without_a_token(actions, monkeypatch):
    client, *_ = actions
    monkeypatch.setenv('ACTION_API_TOKEN', '')
    response = post(client, 'scan')
    assert response.status_code == 404 and response.json == {'status': 'disabled'}


@pytest.mark.parametrize('header', [None, 'Bearer wrong', 'Bearer ' + TOKEN])
def test_action_routes_reject_missing_wrong_and_read_only_tokens(actions, header):
    client, worker, *_ = actions
    headers = {} if header is None else {'Authorization': header}
    assert post(client, 'scan', headers=headers).status_code == 401
    assert client.get('/api/v1/actions/requests', headers=headers).status_code == 401
    assert worker.calls == []


def test_action_token_cannot_read_and_cannot_be_the_read_token(actions, monkeypatch):
    client, *_ = actions
    assert client.get('/api/v1/summary', headers=ACTION).status_code == 401
    monkeypatch.setenv('INTEGRATION_API_TOKEN', ACTION_TOKEN)
    assert post(client, 'scan').status_code == 404


def test_readiness_reports_the_action_api_without_claiming_authority(actions):
    client, *_ = actions
    body = client.get('/api/v1/readiness', headers=AUTH).json
    assert body['action_api_enabled'] is True and body['media_actions_authorized'] is False


# Scan: preview runs directly, live waits for approval

def test_scan_in_dry_run_runs_directly_as_a_preview(actions):
    client, worker, _, tmp_path = actions
    response = post(client, 'scan', {'note': 'check the backlog'})
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    request = response.json['request']
    assert (request['kind'], request['tier'], request['status']) == ('scan', 'direct', 'executed')
    assert request['result'] == {'code': 'scan_queued'} and request['params'] == {'live': False}
    assert worker.calls == [True]
    assert [line['event'] for line in audit_lines(tmp_path)] == ['auto_started', 'executed']


def test_live_scan_only_creates_a_pending_request(actions):
    client, worker, _, tmp_path = actions
    worker.dry_run = False
    response = post(client, 'scan')
    assert response.status_code == 202
    assert response.json['request']['status'] == 'pending' and response.json['request']['tier'] == 'approval'
    assert 'Nothing has run yet' in response.json['message'] and worker.calls == []
    assert [line['event'] for line in audit_lines(tmp_path)] == ['requested']


def test_identical_pending_requests_are_not_duplicated(actions):
    client, worker, *_ = actions
    worker.dry_run = False
    first, second = post(client, 'scan').json, post(client, 'scan').json
    assert first['request']['id'] == second['request']['id'] and second['duplicate_of_pending_request']
    assert len(client.get('/api/v1/actions/requests', headers=ACTION).json['requests']) == 1


def test_forced_preview_on_live_runs_directly_and_never_moves_or_deletes(actions):
    client, worker, _, tmp_path = actions
    worker.dry_run = False  # live install; saved Dry Run untouched
    response = post(client, 'scan', {'preview': True, 'note': 'forced preview check'})
    assert response.status_code == 200  # not 202 approval
    request = response.json['request']
    assert (request['kind'], request['tier'], request['status']) == ('scan', 'direct', 'executed')
    assert request['params'] == {'live': False, 'preview': True} and request['result'] == {'code': 'scan_queued'}
    assert worker.calls == []  # no saved-DRY_RUN matching, no live admission request path
    assert worker.forced_preview_calls == [True]
    assert [line['event'] for line in audit_lines(tmp_path)] == ['auto_started', 'executed']
    # saved Dry Run setting is not modified by a forced preview
    assert worker.dry_run is False


def test_forced_preview_rejects_non_boolean_and_unknown_params(actions):
    client, worker, *_ = actions
    worker.dry_run = False
    assert post(client, 'scan', {'preview': 'true'}).status_code == 400
    assert post(client, 'scan', {'preview': True, 'live': True}).status_code == 400
    assert worker.calls == [] and worker.forced_preview_calls == []


def test_forced_preview_refusal_is_recorded_and_reported(actions):
    client, worker, *_ = actions
    worker.dry_run = False
    worker.result = {'status': 'busy'}
    response = post(client, 'scan', {'preview': True})
    assert response.status_code == 409 and response.json['request']['status'] == 'refused'
    assert response.json['request']['result'] == {'code': 'scan_busy'}


def test_direct_scan_refusal_is_recorded_and_reported(actions):
    client, worker, *_ = actions
    worker.result = {'status': 'busy'}
    response = post(client, 'scan')
    assert response.status_code == 409 and response.json['request']['status'] == 'refused'
    assert response.json['request']['result'] == {'code': 'scan_busy'}


def test_scan_needs_the_serialized_worker(actions, monkeypatch):
    client, *_ = actions
    monkeypatch.delenv('AUDITOR_WORKER_MODE')
    response = post(client, 'scan')
    assert response.status_code == 409 and response.json['code'] == 'worker_unavailable'


# Forget record: always approval, validated up front

def test_forget_request_waits_for_approval_and_runs_nothing(actions):
    client, worker, forgotten, _ = actions
    worker.dry_run = False
    response = post(client, 'forget-record', {'library': 'Movies', 'title': 'Gone Movie', 'stage': 'Holding'})
    assert response.status_code == 202 and forgotten == []
    assert response.json['request']['params'] == {'library': 'Movies', 'title': 'Gone Movie', 'stage': 'Holding'}


@pytest.mark.parametrize('body,status,code', [
    ({'library': 'Movies', 'title': 'Gone Movie', 'stage': 'Waiting'}, 409, 'record_not_found'),
    ({'library': 'Movies', 'title': 'Nope', 'stage': 'Holding'}, 409, 'record_not_found'),
    ({'library': 'Movies', 'title': 'Gone Movie'}, 400, 'invalid_params'),
    ({'library': 'Movies', 'title': 'Gone Movie', 'stage': 'Bad'}, 400, 'invalid_params'),
    ({'library': 'Movies', 'title': 'Gone Movie', 'stage': 'Holding', 'extra': 1}, 400, 'invalid_params'),
    ({'library': 'Movies', 'title': 'a/b', 'stage': 'Holding'}, 400, 'invalid_params'),
    ({'library': 'Movies', 'title': 'a\x00b', 'stage': 'Holding'}, 400, 'invalid_params'),
    ({'library': 'Movies', 'title': ' Gone Movie', 'stage': 'Holding'}, 400, 'invalid_params'),
    ({'library': 'Movies', 'title': 5, 'stage': 'Holding'}, 400, 'invalid_params'),
    ({'library': '../x', 'title': 'Gone Movie', 'stage': 'Holding'}, 400, 'invalid_params')])
def test_forget_request_validation(actions, body, status, code):
    client, worker, forgotten, _ = actions
    worker.dry_run = False
    response = post(client, 'forget-record', body)
    assert response.status_code == status and response.json['code'] == code
    assert forgotten == [] and client.get('/api/v1/actions/requests', headers=ACTION).json['requests'] == []


def test_forget_is_refused_up_front_in_dry_run(actions):
    client, *_ = actions
    response = post(client, 'forget-record', {'library': 'Movies', 'title': 'Gone Movie', 'stage': 'Holding'})
    assert response.status_code == 409 and response.json['code'] == 'dry_run'


@pytest.mark.parametrize('data,content_type', [('[]', 'application/json'), ('not json', 'application/json'),
                                               ('{"note": "x"}', 'text/plain'), ('{"note": "' + 'x' * 5000 + '"}', 'application/json')])
def test_bad_bodies_are_rejected(actions, data, content_type):
    client, worker, *_ = actions
    response = client.post('/api/v1/actions/scan', headers=ACTION, data=data, content_type=content_type)
    assert response.status_code == 400 and worker.calls == []


def test_unknown_action_route_is_not_found(actions):
    client, *_ = actions
    assert post(client, 'delete-title').status_code == 404


# Reading requests back

def test_requests_can_be_listed_and_fetched_without_admin_names(actions):
    client, worker, *_ = actions
    worker.dry_run = False
    request_id = post(client, 'scan', {'note': 'n' * 500}).json['request']['id']
    listed = client.get('/api/v1/actions/requests?status=pending', headers=ACTION).json['requests']
    assert [row['id'] for row in listed] == [request_id]
    fetched = client.get('/api/v1/actions/requests/' + request_id, headers=ACTION)
    assert fetched.status_code == 200 and 'decided_by' not in fetched.json['request'] and 'note' not in fetched.json['request']
    assert client.get('/api/v1/actions/requests/' + 'f' * 32, headers=ACTION).status_code == 404
    assert client.get('/api/v1/actions/requests/not-an-id', headers=ACTION).status_code == 404
    assert client.get('/api/v1/actions/requests?status=bogus', headers=ACTION).status_code == 400
    assert client.get('/api/v1/actions/requests?other=1', headers=ACTION).status_code == 400


# Approval in the dashboard

@pytest.fixture
def admin(actions, monkeypatch):
    client, worker, forgotten, tmp_path = actions
    monkeypatch.setattr(web, 'current_user', lambda: ADMIN)
    worker.dry_run = False
    return client, worker, forgotten, tmp_path


def csrf(client):
    assert client.get('/action-requests').status_code == 200
    with client.session_transaction() as session:
        return session['action_requests_csrf']


def decide(client, request_id, decision, token=None, headers=ORIGIN):
    return client.post('/action-requests/' + request_id, headers=headers,
                       data={'decision': decision, 'csrf': csrf(client) if token is None else token})


def forget_request(client):
    return post(client, 'forget-record', {'library': 'Movies', 'title': 'Gone Movie', 'stage': 'Holding'}).json['request']['id']


def test_page_lists_pending_requests_and_escapes_notes(admin):
    client, *_ = admin
    post(client, 'forget-record', {'library': 'Movies', 'title': 'Gone Movie', 'stage': 'Holding', 'note': '<script>alert(1)</script>'})
    page = client.get('/action-requests')
    assert page.status_code == 200 and 'Gone Movie' in page.text and 'Approve' in page.text
    assert '<script>alert(1)</script>' not in page.text and '&lt;script&gt;' in page.text
    assert page.headers['Cache-Control'] == 'no-store'


def test_non_administrators_cannot_view_or_decide(admin, monkeypatch):
    client, _, forgotten, _ = admin
    request_id = forget_request(client)
    monkeypatch.setattr(web, 'current_user', lambda: {'name': 'Viewer', 'admin': False})
    assert client.get('/action-requests').status_code == 403
    assert client.post('/action-requests/' + request_id, headers=ORIGIN, data={'decision': 'approve', 'csrf': 'x'}).status_code == 403
    assert forgotten == []


def test_approving_forget_runs_the_guarded_action_once(admin):
    client, _, forgotten, tmp_path = admin
    request_id = forget_request(client)
    assert decide(client, request_id, 'approve').status_code == 302
    assert forgotten == [{'library': 'Movies', 'title': 'Gone Movie', 'stage': 'Holding'}]
    row = client.get('/api/v1/actions/requests/' + request_id, headers=ACTION).json['request']
    assert row['status'] == 'executed' and row['result'] == {'code': 'record_forgotten'}
    decide(client, request_id, 'approve')  # A second click must not run it again.
    assert len(forgotten) == 1
    events = [(line['event'], line['by']) for line in audit_lines(tmp_path)]
    assert events == [('requested', 'assistant'), ('approved', 'Test Admin'), ('executed', 'Test Admin')]


def test_denying_runs_nothing(admin):
    client, worker, forgotten, _ = admin
    request_id = forget_request(client)
    assert decide(client, request_id, 'deny').status_code == 302
    row = client.get('/api/v1/actions/requests/' + request_id, headers=ACTION).json['request']
    assert row['status'] == 'denied' and forgotten == [] and worker.calls == []
    assert decide(client, request_id, 'approve').status_code == 302 and forgotten == []


def test_approving_a_live_scan_queues_it_as_live(admin):
    client, worker, *_ = admin
    request_id = post(client, 'scan').json['request']['id']
    decide(client, request_id, 'approve')
    assert worker.calls == [False]
    assert client.get('/api/v1/actions/requests/' + request_id, headers=ACTION).json['request']['status'] == 'executed'


def test_a_live_scan_is_refused_if_dry_run_changed_after_the_request(admin):
    client, worker, *_ = admin
    request_id = post(client, 'scan').json['request']['id']
    worker.result = {'status': 'settings_changed'}
    decide(client, request_id, 'approve')
    row = client.get('/api/v1/actions/requests/' + request_id, headers=ACTION).json['request']
    assert row['status'] == 'refused' and row['result'] == {'code': 'settings_changed'}


def test_refused_forget_is_reported_not_hidden(admin, monkeypatch):
    client, _, forgotten, _ = admin
    import app.json_forget_missing as forget_module

    def refuse(**kw):
        raise forget_module.ForgetRefused('folder_exists')
    monkeypatch.setattr(forget_module, 'forget', refuse)
    request_id = forget_request(client)
    decide(client, request_id, 'approve')
    row = client.get('/api/v1/actions/requests/' + request_id, headers=ACTION).json['request']
    assert row['status'] == 'refused' and row['result'] == {'code': 'folder_exists'}


@pytest.mark.parametrize('token,headers', [('wrong', ORIGIN), (None, {}), (None, {'Origin': 'http://evil.example'})])
def test_decisions_need_csrf_and_same_origin(admin, token, headers):
    client, _, forgotten, _ = admin
    request_id = forget_request(client)
    assert decide(client, request_id, 'approve', token=token, headers=headers).status_code == 403
    assert forgotten == []
    assert client.get('/api/v1/actions/requests/' + request_id, headers=ACTION).json['request']['status'] == 'pending'


def test_action_token_cannot_approve(admin):
    client, _, forgotten, _ = admin
    request_id = forget_request(client)
    response = client.post('/action-requests/' + request_id, headers={**ORIGIN, **ACTION},
                           data={'decision': 'approve', 'csrf': 'x'})
    assert response.status_code == 403 and forgotten == []


# Store behaviour

def test_pending_requests_expire(actions, monkeypatch):
    client, worker, *_ = actions
    worker.dry_run = False
    request_id = post(client, 'scan').json['request']['id']
    real_now = store._now
    monkeypatch.setattr(store, '_now', lambda: real_now() + store.PENDING_TTL + timedelta(minutes=1))
    row = client.get('/api/v1/actions/requests/' + request_id, headers=ACTION).json['request']
    assert row['status'] == 'expired'
    with pytest.raises(ActionRefused):
        store.claim(request_id, by='Test Admin')


def test_an_execution_that_never_finished_is_flagged_unknown(actions, monkeypatch):
    client, *_ = actions
    record, _ = store.create('scan', {'live': False}, note='', tier='direct')
    real_now = store._now
    monkeypatch.setattr(store, '_now', lambda: real_now() + store.EXECUTING_TTL + timedelta(minutes=1))
    assert store.get(record['id'])['status'] == 'unknown'


def test_limits_on_pending_and_hourly_requests(actions, monkeypatch):
    for n in range(store.MAX_PENDING):
        store.create('forget_record', {'library': 'Movies', 'title': f'T{n}', 'stage': 'Holding'}, note='', tier='approval')
    with pytest.raises(ActionRefused) as error:
        store.create('forget_record', {'library': 'Movies', 'title': 'extra', 'stage': 'Holding'}, note='', tier='approval')
    assert error.value.args[0] == 'too_many_pending'
    monkeypatch.setattr(store, 'MAX_PER_HOUR', store.MAX_PENDING)
    with pytest.raises(ActionRefused) as error:
        store.create('scan', {'live': False}, note='', tier='direct')
    assert error.value.args[0] == 'rate_limited'


def test_store_is_private_and_audit_has_no_notes_or_tokens(actions):
    _, _, _, tmp_path = actions
    record, _ = store.create('scan', {'live': False}, note='secret note ' + ACTION_TOKEN, tier='direct')
    store.finish(record['id'], ok=True, code='scan_queued', by='assistant')
    assert stat.S_IMODE(os.stat(store.REQUESTS_FILE).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(store.AUDIT_FILE).st_mode) == 0o600
    audit_text = (tmp_path / 'audit.jsonl').read_text()
    assert 'secret note' not in audit_text and ACTION_TOKEN not in audit_text


def test_the_oldest_finished_requests_are_dropped_past_the_limit(actions, monkeypatch):
    monkeypatch.setattr(store, 'MAX_RECORDS', 5)
    monkeypatch.setattr(store, 'MAX_PER_HOUR', 1000)
    ids = []
    for n in range(8):
        record, _ = store.create('scan', {'live': False, 'n': n}, note='', tier='direct')
        store.finish(record['id'], ok=True, code='scan_queued', by='assistant')
        ids.append(record['id'])
    kept = {row['id'] for row in store.list_recent(50)}
    assert len(kept) == 5 and kept == set(ids[-5:])


def test_note_is_one_short_clean_line():
    assert store.clean_note('a\nb\x00c   d') == 'a b c d'
    assert len(store.clean_note('x' * 1000)) == store.NOTE_LIMIT
    with pytest.raises(ActionRefused):
        store.clean_note(['x'])


def test_a_damaged_store_fails_closed(actions):
    client, *_ = actions
    store.REQUESTS_FILE.write_text('not json')
    response = post(client, 'scan')
    assert response.status_code == 503 and response.json['code'] == 'store_unavailable'


def test_an_unwritable_store_fails_closed_without_running_anything(actions, monkeypatch):
    client, worker, forgotten, tmp_path = actions
    (tmp_path / 'blocker').write_text('a file, not a directory')
    monkeypatch.setattr(store, 'REQUESTS_FILE', tmp_path / 'blocker' / 'requests.json')
    response = post(client, 'scan')
    assert response.status_code == 503 and response.json['code'] == 'store_unavailable'
    assert worker.calls == [] and forgotten == []
    monkeypatch.setattr(web, 'current_user', lambda: ADMIN)
    page = client.get('/action-requests')
    assert page.status_code == 200 and 'could not be read' in page.text
