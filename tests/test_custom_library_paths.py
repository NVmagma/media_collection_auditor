"""Custom registered libraries must work wherever Movies/TV used to be assumed.

Library "Kids" is a movie library and "Anime" is a TV library. Their tracking
keys are "<name>/<folder>", while Movies stays bare and TV keeps "TV/".
"""
from datetime import datetime
import json

import pytest

from app.dashboard_tracking_snapshot import summarize_dashboard_clocks
from app.json_clock_updates import ClockObservation, apply_clock_observations
from app.media_libraries import library_of_key, media_key_for, parse_media_libraries, split_media_key
from app.tracking_review import _identity, review
from test_integration_api import api  # noqa: F401  (fixture)
from test_json_tracking_store import store  # noqa: F401  (fixture)

NOW = datetime(2026, 1, 20, 12)


@pytest.mark.parametrize("name,folder,key", [
    ("Movies", "Film", "Film"),
    ("TV", "Show", "TV/Show"),
    ("Kids", "Film", "Kids/Film"),
    ("Anime", "Show", "Anime/Show"),
])
def test_keys_round_trip_through_the_library_name(name, folder, key):
    assert media_key_for(name, folder) == key
    assert split_media_key(key) == (name, folder)
    assert library_of_key(key) == name
    assert _identity(key) == (name, folder)


@pytest.mark.parametrize("bad", ["", None, "/x", "Anime/", "Anime/a/b"])
def test_malformed_keys_are_rejected(bad):
    with pytest.raises(ValueError):
        split_media_key(bad)


def test_season_style_keys_still_identify_their_library():
    assert library_of_key("TV/Show/2") == "TV"


@pytest.mark.parametrize("name,kind", [("TV", "movie"), ("Movies", "tv"), ("movies", "tv"), ("tv", "movie")])
def test_reserved_names_cannot_change_type(name, kind):
    raw = json.dumps([{"name": name, "type": kind, "root": "/media/x"}])
    with pytest.raises(ValueError, match="reserved"):
        parse_media_libraries(raw)


def test_tracking_review_lists_custom_library_records():
    state = dict(first_seen={"Kids/Absent": "2020-01-01", "Anime/Gone": "2020-01-01"},
                 arr_sync_pending={})
    stages = dict(Waiting=[dict(library="Kids", title="Present")], Holding=[], Keep=[], Removal=[])
    result = review(state, stages, [], [], libraries=["Kids", "Anime"], library="Anime")
    assert {(row["library"], row["title"]) for row in result["items"]} == {("Anime", "Gone")}


def test_dashboard_coverage_counts_each_custom_library_separately():
    state = dict(first_seen={"Kids/Film": "2026-01-01T00:00:00", "Anime/Show": "2026-01-01T00:00:00",
                             "Anime/Missing": "2026-01-01T00:00:00"},
                 queued={}, in_removal={}, keep_seen={})
    stages = dict(Waiting=[dict(library="Kids", title="Film", since="2026-01-01T00:00:00"),
                           dict(library="Anime", title="Show", since="2026-01-01T00:00:00")],
                  Holding=[], Removal=[], Keep=[])
    result = summarize_dashboard_clocks(state, stages, [], libraries=["Kids", "Anime"])
    rows = {(row["library"], row["stage"]): row for row in result["rows"]}
    assert rows["Kids", "Waiting"]["records_without_stage_folder"] == 0
    assert rows["Anime", "Waiting"]["records_without_stage_folder"] == 1


def reset(key, media_type):
    return ClockObservation(key, "Waiting", "2026-01-02T02:03:04", datetime(2026, 1, 10),
                            "content_reset", media_type)


def test_content_reset_is_allowed_only_for_tv_type_libraries(store):  # noqa: F811
    seed = json.loads(store.path.read_bytes())
    seed["first_seen"].update({"Anime/Show": "2026-01-02T02:03:04", "Kids/Film": "2026-01-02T02:03:04"})
    store.path.write_text(json.dumps(seed))
    with store.session() as session:
        apply_clock_observations(session, changes=[reset("Anime/Show", "tv")], now=NOW,
                                 verify_change=lambda change: True)
    assert json.loads(store.path.read_bytes())["first_seen"]["Anime/Show"] == "2026-01-10T00:00:00"
    for key, kind in (("Kids/Film", "movie"), ("Kids/Film", None)):
        with pytest.raises(RuntimeError):
            with store.session() as session:
                apply_clock_observations(session, changes=[reset(key, kind)], now=NOW,
                                         verify_change=lambda change: True)


REGISTRY = json.dumps([
    {"name": "Movies", "type": "movie", "root": "/media/Movies"},
    {"name": "Kids", "type": "movie", "root": "/media/Kids"},
    {"name": "Anime", "type": "tv", "root": "/media/Anime"},
])


def test_titles_api_filters_by_a_registered_library(api, monkeypatch):
    from test_integration_api import AUTH
    client, path = api
    monkeypatch.setenv("INTEGRATION_API_TITLE_DETAILS", "true")
    monkeypatch.setenv("MEDIA_LIBRARIES", REGISTRY)
    monkeypatch.setattr("web.load_config", lambda: {"MEDIA_LIBRARIES": REGISTRY})
    path.write_text(json.dumps({"queued": {"Film": "2024-01-01", "Kids/Cartoon": "2024-01-02",
                                           "Anime/Show": "2024-01-03"}}))
    response = client.get("/api/v1/titles/leaving-soon?library=Anime", headers=AUTH)
    assert response.status_code == 200
    assert [(row["library"], row["title"]) for row in response.json["items"]] == [("Anime", "Show")]
    assert client.get("/api/v1/titles/leaving-soon?library=Kids", headers=AUTH).status_code == 200
    assert client.get("/api/v1/titles/leaving-soon?library=Other", headers=AUTH).status_code == 400


def test_readiness_lists_the_registered_libraries(api, monkeypatch):
    from test_integration_api import AUTH
    client, _ = api
    monkeypatch.setenv("MEDIA_LIBRARIES", REGISTRY)
    monkeypatch.setattr("web.load_config", lambda: {"MEDIA_LIBRARIES": REGISTRY})
    response = client.get("/api/v1/readiness", headers=AUTH)
    assert response.status_code == 200
    assert response.json["libraries"] == ["Movies", "Kids", "Anime"]


def test_collection_health_follows_registered_libraries(monkeypatch):
    import web
    monkeypatch.setenv("MEDIA_LIBRARIES", REGISTRY)
    stages = dict(Waiting=[dict(library="Kids", title="Film", since="2026-01-01T00:00:00")],
                  Holding=[], Removal=[], Keep=[])
    state = dict(first_seen={"Anime/Missing": "2026-01-01T00:00:00"}, queued={}, in_removal={}, keep_seen={},
                 arr_sync_pending={})
    issues = web.collection_health(state, stages, [], {"MEDIA_LIBRARIES": REGISTRY})
    assert any(row["library"] == "Anime" and row["title"] == "Missing" for row in issues)


def test_dashboard_gets_a_tab_and_panel_for_each_registered_library(tmp_path, monkeypatch):
    import web
    path = tmp_path / "state.json"
    path.write_text("{}")
    monkeypatch.setattr(web, "STATE_FILE", str(path))
    monkeypatch.setattr(web, "load_actions", lambda: [])
    monkeypatch.setattr(web, "load_config", lambda: {"MEDIA_LIBRARIES": REGISTRY})
    monkeypatch.setattr(web, "_dashboard_signals", lambda config: None)
    monkeypatch.setattr(web, "read_history", lambda limit: [])
    monkeypatch.setattr(web, "filesystem_stages", lambda state, config, **kw: (
        dict(Waiting=[], Holding=[], Removal=[], Keep=[]), []))
    captured = {}
    monkeypatch.setattr(web, "render_template", lambda *args, **kwargs: captured.update(kwargs) or "")
    with web.app.test_request_context("/"):
        web.dashboard()
    assert captured["dashboard_libraries"] == [("Movies", "Movies"), ("Kids", "Kids"), ("Anime", "Anime")]


def test_legacy_dashboard_keeps_its_movies_and_tv_shows_tabs(tmp_path, monkeypatch):
    import web
    path = tmp_path / "state.json"
    path.write_text("{}")
    monkeypatch.setattr(web, "STATE_FILE", str(path))
    monkeypatch.setattr(web, "load_actions", lambda: [])
    monkeypatch.setattr(web, "load_config", lambda: {})
    monkeypatch.setattr(web, "_dashboard_signals", lambda config: None)
    monkeypatch.setattr(web, "read_history", lambda limit: [])
    monkeypatch.setattr(web, "filesystem_stages", lambda state, config, **kw: (
        dict(Waiting=[], Holding=[], Removal=[], Keep=[]), []))
    captured = {}
    monkeypatch.setattr(web, "render_template", lambda *args, **kwargs: captured.update(kwargs) or "")
    with web.app.test_request_context("/"):
        web.dashboard()
    assert captured["dashboard_libraries"] == [("Movies", "Movies"), ("TV", "TV Shows")]
