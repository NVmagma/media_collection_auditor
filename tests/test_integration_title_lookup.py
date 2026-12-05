"""Title lookup and per-scan title details are read-only and hidden unless title details are enabled."""
import json
from datetime import datetime, timezone, timedelta

import pytest

import web
from scripts.scan_observations_fixture import ScheduledRunObservations
from tests.test_integration_api import api, AUTH, TOKEN  # noqa: F401  (api is a fixture)
from tests.test_integration_bottlenecks import report  # noqa: F401  (fixture)


def get(client, path, query=''):
    return client.get('/api/v1/titles/' + path + query, headers=AUTH)


@pytest.fixture
def enabled(report, monkeypatch):  # noqa: F811
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    return report


@pytest.mark.parametrize('path,query', [('lookup', '?title=Doomed'), ('search', '?q=Doom')])
def test_requires_token_and_opt_in(report, path, query):  # noqa: F811
    client, _ = report
    assert client.get('/api/v1/titles/' + path + query).status_code == 401
    response = get(client, path, query)
    assert response.status_code == 404 and response.json['status'] == 'title_details_disabled'
    assert 'Doomed' not in response.text


def test_lookup_reports_stage_dates_and_latest_decision(enabled):
    client, state = enabled
    before = state.read_bytes()
    response = get(client, 'lookup', '?title=Doomed')
    assert response.status_code == 200
    body = response.json
    assert body['read_only'] and not body['media_actions_authorized'] and not body['freshness_verified']
    assert response.headers['Cache-Control'] == 'no-store'
    assert body['total_matching'] == 1
    item = body['items'][0]
    assert (item['library'], item['title'], item['stage']) == ('Movies', 'Doomed', 'Removal')
    assert item['tracked_in']['Removal']['age_days'] == 10
    assert item['next_step'] == {'to': 'Deletion eligibility', 'after_days': 7, 'days_remaining': 0,
                                 'past_due': True, 'transition_authorized': False}
    assert item['latest_decision']['reason_code'] == 'deletion_not_authorized'
    assert item['latest_decision']['scan']['mode'] == 'live'
    assert item['protection_signal'] is None
    assert state.read_bytes() == before


def test_lookup_counts_down_and_flags_protection(enabled):
    client, _ = enabled
    soon = get(client, 'lookup', '?title=Soon').json['items'][0]
    assert soon['next_step']['days_remaining'] == 6 and soon['next_step']['past_due'] is False
    protected = get(client, 'lookup', '?title=Protected One').json['items'][0]
    assert protected['protection_signal'] == 'deletion_protected'
    kept = get(client, 'lookup', '?title=Kept').json['items'][0]
    assert kept['stage'] == 'Keep' and kept['next_step']['to'] is None
    assert kept['next_step']['days_remaining'] is None and kept['latest_decision'] is None


def test_lookup_is_exact_and_library_scoped(enabled):
    client, _ = enabled
    assert get(client, 'lookup', '?title=Doom').json['total_matching'] == 0
    assert get(client, 'lookup', '?title=Old%20Show&library=TV').json['total_matching'] == 1
    assert get(client, 'lookup', '?title=Old%20Show&library=Movies').json['total_matching'] == 0


def test_search_matches_substrings_across_stages(enabled):
    client, _ = enabled
    body = get(client, 'search', '?q=o').json
    names = [(item['library'], item['title']) for item in body['items']]
    assert names == sorted(names) and ('Movies', 'Doomed') in names and ('TV', 'Old Show') in names
    assert get(client, 'search', '?q=OLD').json['total_matching'] == 2
    assert [i['title'] for i in get(client, 'search', '?q=o&stage=Keep').json['items']] == []
    assert [i['title'] for i in get(client, 'search', '?q=kept&stage=Keep').json['items']] == ['Kept']


def test_search_is_capped(enabled):
    client, state = enabled
    data = json.loads(state.read_text())
    data['first_seen'].update({f'Bulk {n:03d}': data['first_seen']['Fresh'] for n in range(30)})
    state.write_text(json.dumps(data))
    body = get(client, 'search', '?q=bulk').json
    assert body['total_matching'] == 30 and body['truncated'] and len(body['items']) == 20


def test_waiting_clock_is_not_the_stage_once_a_title_moved_on(enabled):
    client, state = enabled
    data = json.loads(state.read_text())
    data['first_seen']['Held'] = data['queued']['Held']
    state.write_text(json.dumps(data))
    item = get(client, 'lookup', '?title=Held').json['items'][0]
    assert item['stage'] == 'Holding' and set(item['tracked_in']) == {'Holding', 'Waiting'}


@pytest.mark.parametrize('path,query', [
    ('lookup', ''), ('lookup', '?title='), ('lookup', '?title=%20'), ('lookup', '?q=x'),
    ('lookup', '?title=a&title=b'), ('lookup', '?title=a%00b'), ('lookup', '?title=' + 'x' * 256),
    ('lookup', '?title=a&library=Nowhere'), ('lookup', '?title=a&stage=Bad'), ('lookup', '?title=a&bogus=1'),
    ('search', ''), ('search', '?title=x'), ('search', '?q=' + 'x' * 101), ('search', '?q=a&q=b'),
    ('search', '?q=a&stage=Bad')])
def test_invalid_queries_are_rejected(enabled, path, query):
    client, _ = enabled
    assert get(client, path, query).status_code == 400


def test_missing_state_fails_safely(enabled):
    client, state = enabled
    state.unlink()
    response = get(client, 'search', '?q=a')
    assert response.status_code == 503 and response.json['status'] == 'unavailable'


def test_routes_are_listed_in_readiness(report):  # noqa: F811
    client, _ = report
    routes = client.get('/api/v1/readiness', headers=AUTH).json['routes']
    assert '/api/v1/titles/lookup' in routes and '/api/v1/titles/search' in routes


# Per-scan title details in the scan history.

def scan_client(api, monkeypatch):
    client, _ = api
    ticks = iter(datetime(2026, 10, 27, tzinfo=timezone.utc) + timedelta(seconds=n) for n in range(1000))
    observer = ScheduledRunObservations(clock=lambda: next(ticks))
    observer.observe_cycle(next_run=datetime(2026, 10, 28, tzinfo=timezone.utc), status='waiting')
    monkeypatch.setattr(web, 'selected_scan_capture', observer.capture)
    details = {'schema_version': 1, 'total_records': 1, 'items': [
        {'library': 'Movies', 'stage': 'Removal', 'destination': None, 'reason_code': 'deletion_protected',
         'outcome': 'skipped', 'title': 'Private Title'}]}
    observer.run_attempt(scheduled_at=datetime(2026, 10, 27, tzinfo=timezone.utc), dry_run=True,
                         execute=lambda: {'status': 'scheduled_preview_complete', 'proposed_moves': (),
                                          'discovery_changes': 0, 'title_details': details})
    return client


def test_scan_history_hides_titles_by_default(api, monkeypatch):
    client = scan_client(api, monkeypatch)
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    response = client.get('/api/v1/scan-history', headers=AUTH)
    assert response.status_code == 200 and not response.json['per_title_details_available']
    assert response.json['items'][0]['title_details'] is None
    assert 'Private Title' not in response.text


def test_scan_history_returns_titles_when_requested_and_enabled(api, monkeypatch):
    client = scan_client(api, monkeypatch)
    path = '/api/v1/scan-history?include_titles=true'
    assert client.get(path, headers=AUTH).status_code == 404
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    response = client.get(path, headers=AUTH)
    assert response.status_code == 200 and response.json['per_title_details_available']
    details = response.json['items'][0]['title_details']
    assert details['items'][0]['title'] == 'Private Title'
    assert details['items'][0]['reason_code'] == 'deletion_protected' and not details['replay_authorized']
    assert TOKEN not in response.text


def test_proposals_never_list_titles(api, monkeypatch):
    client = scan_client(api, monkeypatch)
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    response = client.get('/api/v1/proposals', headers=AUTH)
    assert response.status_code == 200 and 'Private Title' not in response.text


@pytest.mark.parametrize('query', ['include_titles=maybe', 'include_titles=true&include_titles=true',
                                   'include_titles=true&page_size=6'])
def test_scan_history_title_options_are_validated(api, monkeypatch, query):
    client = scan_client(api, monkeypatch)
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    assert client.get('/api/v1/scan-history?' + query, headers=AUTH).status_code == 400
