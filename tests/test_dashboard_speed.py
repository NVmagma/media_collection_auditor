import gzip
import json
import time

import audit_history
from app import web


def wait_for_background():
    deadline = time.monotonic() + 5
    while web._INSPECT_WORKER is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert web._INSPECT_WORKER is None


def answer(status):
    return lambda path: {'status': status}


def test_old_result_is_returned_at_once_and_refreshed_later(tmp_path, monkeypatch):
    web._INSPECT_CACHE.clear()
    assert web._metadata_only_cached(str(tmp_path), answer('metadata_only')) is True
    monkeypatch.setattr(web, '_INSPECT_TTL', 0)
    assert web._metadata_only_cached(str(tmp_path), answer('video_present')) is True
    wait_for_background()
    assert web._INSPECT_CACHE[str(tmp_path)][2] is False


def test_unchecked_folder_stays_visible_when_time_is_up(tmp_path):
    web._INSPECT_CACHE.clear()
    assert web._metadata_only_cached(str(tmp_path), answer('metadata_only'), deadline=0) is False
    wait_for_background()
    assert web._metadata_only_cached(str(tmp_path), answer('metadata_only'), deadline=0) is True


def test_failed_background_check_forgets_the_old_result(tmp_path, monkeypatch):
    web._INSPECT_CACHE.clear()
    web._metadata_only_cached(str(tmp_path), answer('metadata_only'))
    monkeypatch.setattr(web, '_INSPECT_TTL', 0)

    def fail(path):
        raise RuntimeError('unreadable')

    web._metadata_only_cached(str(tmp_path), fail)
    wait_for_background()
    assert str(tmp_path) not in web._INSPECT_CACHE


def test_history_is_parsed_again_only_after_the_file_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(audit_history, 'HISTORY_FILE', tmp_path / 'history.jsonl')
    audit_history.append_history({'id': 1})
    calls = []
    real = audit_history._parse_newest
    monkeypatch.setattr(audit_history, '_parse_newest', lambda count: calls.append(count) or real(count))
    first = audit_history.read_history(100)
    first[0]['id'] = 'edited'
    assert audit_history.read_history(100) == [{'id': 1}] and len(calls) == 1
    audit_history.append_history({'id': 2})
    with audit_history.HISTORY_FILE.open('a') as handle:
        handle.write('not json\n')
    assert audit_history.read_history(100) == [{'id': 2}, {'id': 1}]
    assert audit_history.read_history(1) == [{'id': 2}]
    assert len(calls) == 2


def test_only_dashboard_pages_are_compressed():
    body = json.dumps(['title'] * 500)
    for path, expected in (('/', 'gzip'), ('/review', 'gzip'), ('/settings', None)):
        with web.app.test_request_context(path, headers={'Accept-Encoding': 'gzip'}):
            response = web.compress_dashboard(web.app.response_class(body, mimetype='text/html'))
            assert response.headers.get('Content-Encoding') == expected
            if expected:
                assert gzip.decompress(response.get_data()).decode() == body
    with web.app.test_request_context('/'):
        response = web.compress_dashboard(web.app.response_class(body))
        assert 'Content-Encoding' not in response.headers
