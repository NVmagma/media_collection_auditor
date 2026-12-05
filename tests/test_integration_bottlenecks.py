"""The bottleneck report explains stuck titles from saved data and never acts."""
import json
from datetime import datetime, timedelta

import pytest

import web
from tests.test_integration_api import api, AUTH, TOKEN  # noqa: F401  (api is a fixture)

NOW = datetime(2026, 12, 3, 12, 0, 0)


def stamp(days):
    return (NOW - timedelta(days=days)).isoformat()


def detail(title, reason, stage='Removal', library='Movies', outcome='skipped', destination=None):
    return {'title': title, 'library': library, 'stage': stage, 'destination': destination,
            'reason_code': reason, 'outcome': outcome}


def record(items, *, dry_run=False, result='completed', **extra):
    page = {'schema_version': 1, 'total_records': len(items), 'items': items}
    return {'id': 'a' * 32, 'worker_mode': 'json_serialized', 'result': result, 'dry_run': dry_run,
            'trigger': 'scheduled', 'started_at': '2026-12-03T03:00:00+00:00',
            'title_details': page, **extra}


@pytest.fixture
def report(api, monkeypatch):
    client, state = api
    state.write_text(json.dumps({
        'first_seen': {'Old Movie': stamp(45), 'Fresh': stamp(2), 'TV/Old Show': stamp(70)},
        'queued': {'Held': stamp(9)},
        'in_removal': {'Doomed': stamp(10), 'Protected One': stamp(12), 'Soon': stamp(1)},
        'keep_seen': {'Kept': stamp(100)}}))
    monkeypatch.setenv('ENABLE_TV', 'true')
    monkeypatch.setenv('ALLOW_PERMANENT_DELETE', 'false')
    monkeypatch.setenv('DRY_RUN', 'false')
    monkeypatch.setattr(web, 'datetime', type('D', (datetime,), {'now': classmethod(lambda cls, tz=None: NOW)}))
    monkeypatch.setattr(web, 'selected_run_snapshot', lambda snapshot: {'running': False, 'queued': False})
    history = [record([
        detail('Doomed', 'deletion_not_authorized'),
        detail('Protected One', 'deletion_protected'),
        detail('Soon', 'removal_period'),
        detail('Old Movie', 'waiting_expired', stage='Waiting', outcome='planned', destination='Holding')])]
    monkeypatch.setattr(web, 'read_history', lambda limit=100: history)
    return client, state


def get(client, query=''):
    return client.get('/api/v1/bottlenecks' + query, headers=AUTH)


def test_requires_token(report):
    client, _ = report
    assert client.get('/api/v1/bottlenecks').status_code == 401


def test_funnel_gates_and_findings(report):
    client, state = report
    before = state.read_bytes()
    response = get(client)
    assert response.status_code == 200
    body = response.json
    assert body['read_only'] and not body['media_actions_authorized'] and not body['freshness_verified']
    assert response.headers['Cache-Control'] == 'no-store'
    movies = next(row for row in body['funnel'] if row['library'] == 'Movies')['stages']
    assert movies['Waiting']['count'] == 2
    assert movies['Waiting']['due_count'] == 1 and movies['Waiting']['wait_days'] == 30
    assert movies['Holding']['due_count'] == 1
    assert movies['Removal']['count'] == 3 and movies['Removal']['due_count'] == 2
    assert movies['Keep']['due_count'] is None
    tv = next(row for row in body['funnel'] if row['library'] == 'TV')['stages']
    assert tv['Waiting']['due_count'] == 1 and tv['Waiting']['wait_days'] == 60
    assert body['gates']['dry_run'] is False and body['gates']['deletion_effective'] is False
    codes = {item['code'] for item in body['findings']}
    assert {'deletion_not_authorized', 'holding_overdue', 'waiting_overdue', 'deletion_protected'} <= codes
    assert body['findings'][0]['severity'] == 'high'
    groups = {(g['reason_code'], g['kind']) for g in body['recorded_decisions']['groups']}
    assert ('removal_period', 'time') in groups and ('deletion_not_authorized', 'gate') in groups
    assert state.read_bytes() == before


def test_titles_hidden_unless_enabled_and_requested(report, monkeypatch):
    client, _ = report
    text = get(client).text
    assert body_free_of_titles(text)
    assert get(client).json['titles'] is None
    assert get(client, '?titles=true').status_code == 404
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    response = get(client, '?titles=true&reason=deletion_protected')
    assert response.status_code == 200
    items = response.json['titles']['items']
    assert [row['title'] for row in items] == ['Protected One']
    assert response.json['titles']['total_matching'] == 1


def body_free_of_titles(text):
    return all(name not in text for name in ('Doomed', 'Protected One', 'Old Movie'))


@pytest.mark.parametrize('query', ['?titles=maybe', '?bogus=1', '?titles=true&titles=true', '?reason=deletion_protected',
                                   '?titles=true&reason=nope', '?titles=true&library=Nowhere',
                                   '?titles=true&stage=Bad'])
def test_invalid_queries_are_rejected(report, monkeypatch, query):
    client, _ = report
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    assert get(client, query).status_code == 400


def test_dry_run_is_called_out(report, monkeypatch):
    client, _ = report
    monkeypatch.setenv('DRY_RUN', 'true')
    codes = {item['code'] for item in get(client).json['findings']}
    assert 'dry_run_blocks_deletion' in codes


def test_rate_limit_is_reported_when_deletion_is_enabled(report, monkeypatch):
    client, _ = report
    monkeypatch.setenv('ALLOW_PERMANENT_DELETE', 'true')
    monkeypatch.setenv('REMOVAL_DELETION_CONSENT', 'arr-removal-v1')
    body = get(client).json
    assert body['gates']['deletion_effective'] is True
    assert 'deletion_rate_limit' in {item['code'] for item in body['findings']}


def test_missing_history_and_state_fail_safely(report, monkeypatch):
    client, state = report
    monkeypatch.setattr(web, 'read_history', lambda limit=100: [])
    body = get(client).json
    assert body['recorded_decisions']['status'] == 'unavailable'
    assert 'no_recorded_decisions' in {item['code'] for item in body['findings']}
    state.unlink()
    response = get(client)
    assert response.status_code == 503 and response.json['status'] == 'unavailable'


def test_route_is_listed_in_readiness(report):
    client, _ = report
    assert '/api/v1/bottlenecks' in client.get('/api/v1/readiness', headers=AUTH).json['routes']
    assert TOKEN not in get(client).text


def test_title_lookup_returns_only_matching_rows(report, monkeypatch):
    client, _ = report
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    body = get(client, '?titles=true&stage=Removal').json
    assert set(body) == {'schema_version', 'status', 'read_only', 'media_actions_authorized',
                         'freshness_verified', 'basis', 'generated_at', 'scan', 'titles'}
    assert body['titles']['total_matching'] == 3 and body['scan']['mode'] == 'live'


def test_integration_failures_are_named_not_policy_review(report, monkeypatch):
    client, _ = report
    history = [record([detail('Held', 'jellyfin_collection_incomplete', stage='Holding'),
                       detail('Kept', 'arr_catalog_unavailable', stage='Keep')])]
    monkeypatch.setattr(web, 'read_history', lambda limit=100: history)
    body = get(client).json
    kinds = {g['reason_code']: g['kind'] for g in body['recorded_decisions']['groups']}
    assert kinds == {'jellyfin_collection_incomplete': 'integration', 'arr_catalog_unavailable': 'integration'}
    assert any(f['severity'] == 'high' and 'connection' in f['message'] for f in body['findings'])


def test_every_decision_reason_has_a_label():
    """Unlabelled reasons are shown as policy_review and hide the real cause."""
    import re
    from pathlib import Path
    from app.scan_details import REASONS
    source = (Path(__file__).resolve().parents[1] / 'app' / 'json_lifecycle_plan.py').read_text()
    emitted = set(re.findall(r"reason\s*=\s*'([a-z_]+)'", source))
    emitted |= set(re.findall(r"reason\s*=\s*\{[^}]*\}", source) and
                   re.findall(r":'(arr_[a-z_]+)'", source))
    emitted |= {'content_unavailable', 'no_video_unknown_files', 'future_content_timestamp'}
    assert emitted - set(REASONS) == set()


def test_library_failure_cause_is_reported(report, monkeypatch):
    client, _ = report
    status = [{'library': 'Movies', 'inventory_complete': True, 'jellyfin_complete': False, 'arr_complete': True,
               'titles': 465, 'jellyfin_failure': 'ValueError: Incomplete Jellyfin page', 'arr_failure': None}]
    history = [record([detail('Held', 'jellyfin_collection_incomplete', stage='Holding')], library_status=status)]
    monkeypatch.setattr(web, 'read_history', lambda limit=100: history)
    body = get(client).json
    assert body['library_checks'] == status
    assert any('Jellyfin check failed: ValueError: Incomplete Jellyfin page' in f['message'] for f in body['findings'])


def test_incomplete_local_inventory_is_named_as_the_cause(report, monkeypatch):
    client, _ = report
    status = [{'library': 'Movies', 'inventory_complete': False, 'jellyfin_complete': False, 'arr_complete': False,
               'titles': None, 'jellyfin_failure': 'inventory_incomplete', 'arr_failure': None,
               'inventory_issues': [{'stage': 'Keep', 'reason': 'ambiguous_title_stage'}]}]
    history = [record([detail('Held', 'jellyfin_collection_incomplete', stage='Holding')], library_status=status)]
    monkeypatch.setattr(web, 'read_history', lambda limit=100: history)
    messages = [f['message'] for f in get(client).json['findings']]
    assert any('local folder inventory' in m and 'Keep: ambiguous_title_stage' in m for m in messages)
    assert not any('Jellyfin check failed' in m for m in messages)


def test_entry_names_follow_the_title_details_setting(report, monkeypatch):
    client, _ = report
    status = [{'library': 'Movies', 'inventory_complete': False, 'jellyfin_complete': False, 'arr_complete': False,
               'titles': None, 'jellyfin_failure': 'inventory_incomplete', 'arr_failure': None,
               'inventory_issues': [{'stage': 'Waiting', 'reason': 'unsupported_stage_entry',
                                     'entries': ['.stfolder', 'notes.txt']}]}]
    history = [record([detail('Held', 'jellyfin_collection_incomplete', stage='Holding')], library_status=status)]
    monkeypatch.setattr(web, 'read_history', lambda limit=100: history)
    hidden = get(client)
    assert '.stfolder' not in hidden.text and 'notes.txt' not in hidden.text
    assert hidden.json['library_checks'][0]['inventory_issues'] == [
        {'stage': 'Waiting', 'reason': 'unsupported_stage_entry'}]
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    shown = get(client)
    assert shown.json['library_checks'][0]['inventory_issues'][0]['entries'] == ['.stfolder', 'notes.txt']
    assert any('[.stfolder, notes.txt]' in f['message'] for f in shown.json['findings'])


def test_saved_deletion_consent_is_read_from_the_settings_file(report, monkeypatch):
    """The Settings page does not list the consent key, so the usual config reader drops it."""
    client, _ = report
    import json_worker_service
    monkeypatch.setenv('ALLOW_PERMANENT_DELETE', 'true')
    monkeypatch.setattr(json_worker_service, 'read_saved_settings',
                        lambda: {'REMOVAL_DELETION_CONSENT': 'arr-removal-v1'}, raising=False)
    monkeypatch.setattr('app.json_worker_service.read_saved_settings',
                        lambda: {'REMOVAL_DELETION_CONSENT': 'arr-removal-v1'})
    gates = get(client).json['gates']
    assert gates['deletion_consent_saved'] is True and gates['deletion_effective'] is True
    monkeypatch.setattr('app.json_worker_service.read_saved_settings', lambda: {})
    monkeypatch.delenv('REMOVAL_DELETION_CONSENT', raising=False)
    assert get(client).json['gates']['deletion_consent_saved'] is False


def test_readiness_reports_the_build_revision(report, monkeypatch):
    client, _ = report
    monkeypatch.setenv('AUDITOR_BUILD_REVISION', 'A' * 40)
    build = client.get('/api/v1/readiness', headers=AUTH).json['build']
    assert build == {'revision': 'a' * 40, 'short': 'a' * 7, 'candidate_tag': 'json-candidate-' + 'a' * 40}
    monkeypatch.setenv('AUDITOR_BUILD_REVISION', 'not a revision; <script>')
    assert client.get('/api/v1/readiness', headers=AUTH).json['build']['revision'] is None
    monkeypatch.delenv('AUDITOR_BUILD_REVISION')
    assert client.get('/api/v1/readiness', headers=AUTH).json['build']['short'] is None
