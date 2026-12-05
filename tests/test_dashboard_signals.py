"""The dashboard never waits on Jellyfin once it has a value, and fetches far less than before."""
import threading
import time

import pytest

import web

BASE = 'http://jellyfin.invalid'
CONFIG = {'JELLYFIN_HOST_URL': BASE, 'JELLYFIN_API_TOKEN': 'synthetic-token'}


class Reply:
    def __init__(self, body): self.body = body
    def raise_for_status(self): pass
    def json(self): return self.body


@pytest.fixture(autouse=True)
def clean_cache(monkeypatch):
    web._SIGNAL_CACHE.clear(); web._SIGNAL_REFRESH.clear()
    monkeypatch.setattr(web, '_SIGNAL_COLD_WAIT', 0.2)
    yield
    web._SIGNAL_CACHE.clear(); web._SIGNAL_REFRESH.clear()


def fake_jellyfin(monkeypatch, calls):
    movies = [{'Path': '/media/Movies/Tagged (2000)/a.mkv', 'Tags': ['Keep-Forever']},
              {'Path': '/media/Movies/Plain (2001)/b.mkv', 'Tags': []},
              {'Path': '/media/Movies/Loved (2002)/c.mkv', 'Tags': ['keep']}]
    series = [{'Path': '/media/TV/Show', 'Tags': []}]
    def get(url, params=None, headers=None, timeout=None, allow_redirects=None):
        path = url[len(BASE):]
        calls.append((path, dict(params or {})))
        if path == '/Users': return Reply([{'Id': 'u1'}, {'Id': 'u2'}])
        if path == '/Items': return Reply({'Items': movies if params['IncludeItemTypes'] == 'Movie' else series})
        if path == '/Users/u1/Items':
            assert params['Filters'] == 'IsFavorite'
            return Reply({'Items': [{'Type': 'Movie', 'Path': '/media/Movies/Loved (2002)/c.mkv'}]})
        if path == '/Users/u2/Items': return Reply({'Items': []})
        raise AssertionError(path)
    monkeypatch.setattr(web.requests, 'get', get)


def test_signals_use_one_request_per_type_plus_small_favorite_lists(monkeypatch):
    calls = []; fake_jellyfin(monkeypatch, calls)
    signals = web._live_jellyfin_signals(CONFIG)
    movies = signals['Movies']
    assert movies['tagged (2000)']['protected'] and movies['tagged (2000)']['keep_all']
    assert movies['loved (2002)']['favorite'] and movies['loved (2002)']['keep']
    assert movies['plain (2001)'] == dict(favorite=False, keep=False, protected=False, disliked=False, keep_all=False)
    assert 'show' in signals['TV']
    big = [c for c in calls if c[0] == '/Items']
    assert len(big) == 2 and len(calls) == 5  # users + 2 libraries + 2 favorite lists, not 2 per user


def test_unexpected_payload_is_an_error_not_a_guess(monkeypatch):
    monkeypatch.setattr(web.requests, 'get', lambda *a, **k: Reply({'Items': 'nope'}) if a[0].endswith('/Items') else Reply([{'Id': 'u'}]))
    with pytest.raises(Exception):
        web._live_jellyfin_signals(CONFIG)


def test_cold_start_does_not_hang_and_later_loads_use_the_result(monkeypatch):
    release = threading.Event()
    def slow(config):
        release.wait(5); return {'Movies': {'x': {}}}
    monkeypatch.setattr(web, '_live_jellyfin_signals', slow)
    started = time.monotonic()
    assert web._dashboard_signals(CONFIG) is None  # Shown as unknown.
    assert time.monotonic() - started < 1
    release.set()
    for _ in range(50):
        if web._dashboard_signals(CONFIG) is not None: break
        time.sleep(0.05)
    assert web._dashboard_signals(CONFIG) == {'Movies': {'x': {}}}


def test_stale_value_is_returned_at_once_while_a_refresh_runs(monkeypatch):
    key = tuple(sorted((k, CONFIG.get(k, '')) for k in ('JELLYFIN_HOST_URL', 'JELLYFIN_API_TOKEN', 'KEEP_TAG',
                                                       'PROTECT_TAG', 'DISLIKE_TAG', 'KEEP_ALL_SEASONS_TAG')))
    monkeypatch.setenv('KEEP_TAG', ''); monkeypatch.delenv('KEEP_TAG')
    web._SIGNAL_CACHE.update(key=key, time=time.monotonic() - 300, value={'Movies': {'old': {}}})
    release = threading.Event(); calls = []
    def slow(config):
        calls.append(1); release.wait(5); return {'Movies': {'new': {}}}
    monkeypatch.setattr(web, '_live_jellyfin_signals', slow)
    started = time.monotonic()
    assert web._dashboard_signals(CONFIG) == {'Movies': {'old': {}}}
    assert web._dashboard_signals(CONFIG) == {'Movies': {'old': {}}}  # Same refresh, not a second one.
    assert time.monotonic() - started < 1 and len(calls) == 1
    release.set()


def test_very_old_value_is_shown_as_unknown(monkeypatch):
    key = tuple(sorted((k, CONFIG.get(k, '')) for k in ('JELLYFIN_HOST_URL', 'JELLYFIN_API_TOKEN', 'KEEP_TAG',
                                                       'PROTECT_TAG', 'DISLIKE_TAG', 'KEEP_ALL_SEASONS_TAG')))
    web._SIGNAL_CACHE.update(key=key, time=time.monotonic() - 3600, value={'Movies': {'old': {}}})
    monkeypatch.setattr(web, '_live_jellyfin_signals', lambda config: (_ for _ in ()).throw(RuntimeError('down')))
    assert web._dashboard_signals(CONFIG) is None


def test_timing_header_names_each_section():
    timings = web._Timings(); timings.mark('state'); timings.mark('inventory')
    header = timings.header()
    assert header.startswith('state;dur=') and 'inventory;dur=' in header and header.endswith(')') is False and 'total;dur=' in header
