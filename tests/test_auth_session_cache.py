"""A signed-in Jellyfin user is verified once per short window, not on every request."""
import pytest

from app import auth


class Reply:
    def __init__(self, status=200, body=None): self.status_code = status; self.body = body
    def json(self): return self.body


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    auth._VERIFIED.clear()
    monkeypatch.setattr(auth, 'jellyfin_base', lambda: 'http://jellyfin.invalid')
    yield
    auth._VERIFIED.clear()


def user_body(admin=True, disabled=False):
    return {'Id': 'u1', 'Name': 'Mark', 'Policy': {'IsAdministrator': admin, 'IsDisabled': disabled}}


def test_repeat_checks_use_one_jellyfin_request(monkeypatch):
    calls = []
    monkeypatch.setattr(auth.requests, 'get', lambda *a, **k: calls.append(a) or Reply(200, user_body()))
    first = auth.verify_user('t', 'u1')
    assert first == {'name': 'Mark', 'admin': True}
    for _ in range(20): assert auth.verify_user('t', 'u1') == first
    assert len(calls) == 1


def test_changes_are_picked_up_after_the_window(monkeypatch):
    bodies = [user_body(admin=True), user_body(admin=False)]
    monkeypatch.setattr(auth.requests, 'get', lambda *a, **k: Reply(200, bodies.pop(0)))
    assert auth.verify_user('t', 'u1')['admin'] is True
    now = auth.time.monotonic()
    monkeypatch.setattr(auth.time, 'monotonic', lambda: now + auth.VERIFY_TTL + 1)
    assert auth.verify_user('t', 'u1')['admin'] is False


def test_a_disabled_or_rejected_user_is_refused_and_rechecked_soon(monkeypatch):
    replies = [Reply(200, user_body(disabled=True)), Reply(200, user_body())]
    monkeypatch.setattr(auth.requests, 'get', lambda *a, **k: replies.pop(0))
    assert auth.verify_user('t', 'u1') is None
    assert auth.verify_user('t', 'u1') is None  # Cached briefly, no second request yet.
    now = auth.time.monotonic()
    monkeypatch.setattr(auth.time, 'monotonic', lambda: now + auth.VERIFY_FAILURE_TTL + 1)
    assert auth.verify_user('t', 'u1') == {'name': 'Mark', 'admin': True}


def test_a_different_token_or_user_is_never_served_from_anothers_entry(monkeypatch):
    monkeypatch.setattr(auth.requests, 'get', lambda *a, **k: Reply(200, user_body()))
    assert auth.verify_user('t1', 'u1') is not None
    assert auth.verify_user('t1', 'someone-else') is None  # Id mismatch is checked against Jellyfin's answer.
    assert auth.verify_user('t2', 'u1') is not None


def test_signing_out_forgets_the_check(monkeypatch):
    calls = []
    monkeypatch.setattr(auth.requests, 'get', lambda *a, **k: calls.append(1) or Reply(200, user_body()))
    handle = auth.store_token('t', 'u1')
    auth.verify_user('t', 'u1')
    auth.discard_token(handle)
    auth.verify_user('t', 'u1')
    assert len(calls) == 2


def test_callers_cannot_change_the_cached_answer(monkeypatch):
    monkeypatch.setattr(auth.requests, 'get', lambda *a, **k: Reply(200, user_body(admin=False)))
    result = auth.verify_user('t', 'u1'); result['admin'] = True
    assert auth.verify_user('t', 'u1')['admin'] is False
