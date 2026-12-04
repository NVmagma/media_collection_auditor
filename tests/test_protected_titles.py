"""The local protection list: stored privately, honored like keep-forever everywhere, failing closed."""
import json
import os
import stat
from datetime import datetime

import pytest

import web
from app import protected_titles as protected
from app.jellyfin_collection import collect_title_observation
from app.json_scan_collection import InventoryTitle, LibraryInventory, collect_readonly_plan  # noqa: F401
from app.protected_titles import ProtectionRefused, ProtectionUnavailable
from tests.test_action_api import (ACTION, ADMIN, ORIGIN, actions, admin, audit_lines, csrf, decide,  # noqa: F401
                                   post)
from tests.test_integration_api import api, AUTH  # noqa: F401  (api is a fixture)
from tests.test_json_scan_collection import NOW as SCAN_NOW, collect, services  # noqa: F401
from tests.test_jellyfin_collection import NOW, item, transport
from test_json_move_execution import move_case  # noqa: F401  (fixture used by cycle_case)
from test_json_worker_cycle import cycle_case  # noqa: F401  (fixture)
from test_json_worker_service import service


@pytest.fixture(autouse=True)
def protection_file(tmp_path, monkeypatch):
    monkeypatch.setattr(protected, 'PROTECTED_FILE', tmp_path / 'protected.json')
    protected._cache.update(identity=None, entries={})
    return tmp_path / 'protected.json'


def damage(path):
    path.write_text('not json')


# The list itself

def test_missing_list_means_nothing_is_protected(protection_file):
    assert not protection_file.exists()
    assert protected.protected_pairs() == frozenset() and protected.entries() == []
    assert protected.is_protected('Movie') is False


def test_add_is_private_idempotent_and_recorded(protection_file):
    assert protected.add('Movies', 'Dune', by='assistant') is True
    assert protected.add('Movies', 'Dune', by='someone else') is False
    assert stat.S_IMODE(os.stat(protection_file).st_mode) == 0o600
    data = json.loads(protection_file.read_text())
    assert data['version'] == 1 and len(data['titles']) == 1 and data['titles'][0]['added_by'] == 'assistant'
    (row,) = protected.entries()
    assert (row['library'], row['title']) == ('Movies', 'Dune') and len(row['id']) == 16


@pytest.mark.parametrize('key,expected', [('Dune', True), ('Movies/Dune', True), ('TV/Dune', False),
                                          ('Other/Dune', False), ('Dune ', False), ('', False), ('a/b/c', False)])
def test_every_tracking_key_form_resolves_to_the_same_pair(key, expected):
    protected.add('Movies', 'Dune', by='t')
    assert protected.is_protected(key) is expected


def test_tv_and_custom_libraries_match_their_own_key_forms():
    protected.add('TV', 'Severance', by='t')
    protected.add('Anime', 'Akira', by='t')
    assert protected.is_protected('TV/Severance') and protected.is_protected('Anime/Akira')
    assert not protected.is_protected('Severance') and not protected.is_protected('Movies/Akira')


@pytest.mark.parametrize('library,title', [('../x', 'T'), ('Movies', ''), ('Movies', ' T'), ('Movies', 'a/b'),
                                           ('Movies', 'a\x00b'), ('Movies', 5), ('Movies', 'x' * 256)])
def test_invalid_titles_are_refused(library, title):
    with pytest.raises(ProtectionRefused) as error:
        protected.add(library, title, by='t')
    assert error.value.args[0] == 'invalid_params'


def test_the_list_is_bounded(monkeypatch):
    monkeypatch.setattr(protected, 'MAX_TITLES', 2)
    protected.add('Movies', 'A', by='t')
    protected.add('Movies', 'B', by='t')
    with pytest.raises(ProtectionRefused) as error:
        protected.add('Movies', 'C', by='t')
    assert error.value.args[0] == 'protection_list_full'
    assert protected.add('Movies', 'A', by='t') is False


def test_remove_by_id_only_removes_that_entry():
    protected.add('Movies', 'A', by='t')
    protected.add('TV', 'A', by='t')
    ids = {(row['library'], row['title']): row['id'] for row in protected.entries()}
    assert protected.remove('0' * 16) is None
    assert protected.remove(ids[('Movies', 'A')])['library'] == 'Movies'
    assert protected.protected_pairs() == frozenset({('TV', 'A')})


def test_edits_are_seen_without_a_restart(protection_file):
    protected.add('Movies', 'A', by='t')
    assert protected.is_protected('A')
    protection_file.write_text(json.dumps({'version': 1, 'titles': []}))
    assert not protected.is_protected('A')


@pytest.mark.parametrize('content', ['not json', '[]', '{"version": 2, "titles": []}', '{"version": 1}',
                                     '{"version": 1, "titles": [{"library": "Movies"}]}',
                                     json.dumps({'version': 1, 'titles': [
                                         {'library': 'Movies', 'title': 'A', 'added_at': 'x', 'added_by': 'y'}] * 2})])
def test_a_damaged_list_fails_closed_and_is_never_overwritten(protection_file, content):
    protection_file.write_text(content)
    with pytest.raises(ProtectionUnavailable):
        protected.protected_pairs()
    with pytest.raises(ProtectionUnavailable):
        protected.is_protected('Movie')
    with pytest.raises(ProtectionRefused) as error:
        protected.add('Movies', 'B', by='t')
    assert error.value.args[0] == 'protection_list_unreadable'
    assert protection_file.read_text() == content


# Honored exactly like the keep-forever tag

def collect_for(media_key='Movies/Movie'):
    pages = {'u1': [item(tags=['not-at-all'])], 'u2': [item(tags=['not-at-all'])]}
    return collect_title_observation(fetch=transport(pages), jellyfin_type='Movie', folder='Movie',
                                     media_key=media_key, now=NOW, page_size=10)


def test_a_protected_title_gets_the_keep_forever_signals():
    plain = collect_for()
    assert plain['signals']['protected'] is False and plain['locally_protected'] is False
    protected.add('Movies', 'Movie', by='t')
    result = collect_for()
    assert result['status'] == 'shape_valid_untrusted' and result['locally_protected'] is True
    assert result['signals']['protected'] and result['signals']['keep_all']
    assert result['signals']['disliked'] is True  # Other signals are left as Jellyfin reported them.
    assert 'keep-forever' in result['observed_tags']


def test_another_title_is_not_affected():
    protected.add('Movies', 'Different', by='t')
    assert collect_for()['signals']['protected'] is False


def test_an_unreadable_list_blocks_the_title(protection_file):
    damage(protection_file)
    result = collect_for()
    assert result['status'] == 'blocked' and 'local_protection_unavailable' in result['blockers']
    assert result['signals'] is None and result['absence_verified'] is False


def test_protection_selects_keep_in_a_real_scan(services):
    server, *_ = services
    server.favorite = False
    assert [(row.media_key, row.destination, row.reason) for row in collect(services)['moves']][:1] == [
        ('Movie 000', 'Holding', 'disliked')]
    protected.add('Movies', 'Movie 000', by='t')
    protected.add('TV', 'Show A', by='t')
    rows = {row.media_key: row for row in collect(services)['decisions']}
    assert (rows['Movie 000'].destination, rows['Movie 000'].reason) == ('Keep', 'protected')
    assert (rows['TV/Show A'].destination, rows['TV/Show A'].reason) == ('Keep', 'protected')
    assert rows['Movie 001'].destination != 'Keep'


def test_a_protected_title_in_removal_is_never_proposed_for_deletion(services):
    server, snapshot, inventory, settings = services
    server.favorite = False  # Otherwise the fake Jellyfin user's favorite already protects it.
    settings.update(ALLOW_PERMANENT_DELETE='true', REMOVAL_DELETION_CONSENT='arr-removal-v1')
    snapshot['first_seen'].pop('Movie 000')
    snapshot['in_removal']['Movie 000'] = '2026-01-01T00:00:00'
    movies = inventory[0]
    inventory[0] = LibraryInventory('Movies', movies.roots,
                                    (InventoryTitle('Movie 000', 'Removal', 7),) + movies.titles[1:], True)
    before = {row.media_key: row for row in collect(services)['decisions']}['Movie 000']
    assert before.reason != 'deletion_protected'
    protected.add('Movies', 'Movie 000', by='t')
    result = collect(services)
    row = {row.media_key: row for row in result['decisions']}['Movie 000']
    assert (row.stage, row.reason, row.outcome) == ('Removal', 'deletion_protected', 'skipped')
    assert not result['deletions']


def test_a_real_scan_stops_if_the_list_cannot_be_read(services, protection_file):
    protected.add('Movies', 'Movie 000', by='t')
    damage(protection_file)
    with pytest.raises(ProtectionUnavailable):
        collect(services)


def test_a_protected_title_with_no_video_is_not_quarantined():
    from test_json_lifecycle_plan import library, plan, title
    observed = title('Movie', blocker='no_video', arr_status='missing_record', jellyfin_absent=True)
    snapshot_plan = plan(libraries=[library('Movies', observed)])
    assert snapshot_plan['decisions'][0].reason == 'orphan_metadata'
    guarded = plan(libraries=[library('Movies', observed)], protected_titles=frozenset({('Movies', 'Movie')}))
    assert guarded['decisions'][0].reason == 'orphan_keep_preserved' and not guarded['orphans']


def test_live_scans_are_refused_while_the_list_is_unreadable(cycle_case, protection_file):
    worker = service(cycle_case)
    damage(protection_file)
    assert worker.request()['status'] == 'review_required' and not worker.queued
    protection_file.write_text(json.dumps({'version': 1, 'titles': []}))
    assert worker.request()['status'] == 'queued'


# Assistant adds titles through the action API; only an administrator removes them

def protect(client, **body):
    return post(client, 'protect-title', body)


def test_protect_title_runs_at_once_even_in_dry_run(actions, protection_file):
    client, worker, _, tmp_path = actions
    assert worker.dry_run is True
    response = protect(client, library='Movies', title='Gone Movie')
    assert response.status_code == 200
    request = response.json['request']
    assert (request['kind'], request['tier'], request['status']) == ('protect_title', 'direct', 'executed')
    assert request['result'] == {'code': 'title_protected'} and protected.is_protected('Gone Movie')
    assert [line['event'] for line in audit_lines(tmp_path)] == ['auto_started', 'executed']
    again = protect(client, library='Movies', title='Gone Movie')
    assert again.status_code == 200 and again.json['request']['result'] == {'code': 'already_protected'}
    assert len(protected.entries()) == 1 and worker.calls == []


def test_protect_title_also_works_while_live(actions):
    client, worker, *_ = actions
    worker.dry_run = False
    assert protect(client, library='Movies', title='Other').status_code == 200
    assert protected.is_protected('Other')


@pytest.mark.parametrize('body,status,code', [
    ({'library': 'Movies', 'title': 'Not Tracked'}, 409, 'record_not_found'),
    ({'library': 'TV', 'title': 'Gone Movie'}, 409, 'record_not_found'),
    ({'library': 'Movies'}, 400, 'invalid_params'),
    ({'library': 'Movies', 'title': 'Gone Movie', 'stage': 'Holding'}, 400, 'invalid_params'),
    ({'library': 'Movies', 'title': 'a/b'}, 400, 'invalid_params'),
    ({'library': '../x', 'title': 'Gone Movie'}, 400, 'invalid_params')])
def test_protect_title_validation(actions, body, status, code):
    client, *_ = actions
    response = protect(client, **body)
    assert response.status_code == status and response.json['code'] == code
    assert protected.entries() == []


def test_a_damaged_list_is_reported_and_left_alone(actions, protection_file):
    client, *_ = actions
    damage(protection_file)
    response = protect(client, library='Movies', title='Gone Movie')
    assert response.status_code == 409 and response.json['request']['result'] == {'code': 'protection_list_unreadable'}
    assert protection_file.read_text() == 'not json'


def test_the_read_token_cannot_protect_and_the_action_token_cannot_remove(actions):
    client, *_ = actions
    assert client.post('/api/v1/actions/protect-title', headers=AUTH, json={'library': 'Movies', 'title': 'Gone Movie'}).status_code == 401
    protect(client, library='Movies', title='Gone Movie')
    (row,) = protected.entries()
    for method in ('post', 'delete'):
        response = getattr(client, method)('/protected-titles/' + row['id'] + '/remove', headers={**ORIGIN, **ACTION})
        assert response.status_code in (302, 403, 404, 405)
    assert protected.is_protected('Gone Movie')


# Reading the list

def test_protected_titles_are_listed_only_with_title_details(actions, monkeypatch):
    client, *_ = actions
    protect(client, library='Movies', title='Gone Movie')
    assert client.get('/api/v1/protected-titles', headers=AUTH).status_code == 404
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    body = client.get('/api/v1/protected-titles', headers=AUTH).json
    assert body['total'] == 1 and body['read_only'] and not body['media_actions_authorized']
    assert body['items'][0]['title'] == 'Gone Movie' and 'id' not in body['items'][0]
    assert client.get('/api/v1/protected-titles?x=1', headers=AUTH).status_code == 400
    assert client.get('/api/v1/protected-titles', headers=ACTION).status_code == 401


def test_protected_titles_route_fails_closed_when_the_list_is_damaged(actions, monkeypatch, protection_file):
    client, *_ = actions
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    damage(protection_file)
    assert client.get('/api/v1/protected-titles', headers=AUTH).status_code == 503


def test_title_lookups_show_the_local_protection(actions, monkeypatch, protection_file):
    client, *_ = actions
    monkeypatch.setenv('INTEGRATION_API_TITLE_DETAILS', 'true')
    lookup = lambda title: client.get('/api/v1/titles/lookup?title=' + title, headers=AUTH).json['items'][0]
    assert lookup('Gone%20Movie')['protected_locally'] is False
    protect(client, library='Movies', title='Gone Movie')
    assert lookup('Gone%20Movie')['protected_locally'] is True and lookup('Other')['protected_locally'] is False
    damage(protection_file)
    assert lookup('Gone%20Movie')['protected_locally'] is None


# Administrator view and removal

def test_the_page_lists_protected_titles(admin):
    client, *_ = admin
    protect(client, library='Movies', title='Gone Movie')
    page = client.get('/action-requests')
    assert 'Protected titles' in page.text and 'Gone Movie' in page.text and 'Remove protection' in page.text
    assert 'Ran without approval' in page.text and 'Protect a title' in page.text


def test_an_administrator_can_remove_protection_and_it_is_audited(admin):
    client, _, _, tmp_path = admin
    protect(client, library='Movies', title='Gone Movie')
    (row,) = protected.entries()
    token = csrf(client)
    response = client.post('/protected-titles/' + row['id'] + '/remove', headers=ORIGIN, data={'csrf': token})
    assert response.status_code == 302 and not protected.is_protected('Gone Movie')
    last = audit_lines(tmp_path)[-1]
    assert (last['event'], last['by'], last['params']) == ('unprotected', 'Test Admin',
                                                            {'library': 'Movies', 'title': 'Gone Movie'})
    again = client.post('/protected-titles/' + row['id'] + '/remove', headers=ORIGIN, data={'csrf': token})
    assert again.status_code == 302


@pytest.mark.parametrize('token,headers', [('wrong', ORIGIN), (None, {}), (None, {'Origin': 'http://evil.example'})])
def test_removal_needs_csrf_and_same_origin(admin, token, headers):
    client, *_ = admin
    protect(client, library='Movies', title='Gone Movie')
    (row,) = protected.entries()
    data = {'csrf': csrf(client) if token is None else token}
    assert client.post('/protected-titles/' + row['id'] + '/remove', headers=headers, data=data).status_code == 403
    assert protected.is_protected('Gone Movie')


def test_non_administrators_cannot_remove_protection(admin, monkeypatch):
    client, *_ = admin
    protect(client, library='Movies', title='Gone Movie')
    (row,) = protected.entries()
    monkeypatch.setattr(web, 'current_user', lambda: {'name': 'Viewer', 'admin': False})
    assert client.post('/protected-titles/' + row['id'] + '/remove', headers=ORIGIN, data={'csrf': 'x'}).status_code == 403
    assert protected.is_protected('Gone Movie')
