from datetime import datetime

import pytest

from app.jellyfin_collection import collect_title_observation
from app.jellyfin_transport import ScheduledJellyfinGET

SERIES = {"Id": "s1", "Path": "/media/TV/Show", "Tags": [], "Type": "Series",
          "UserData": {"IsFavorite": False, "Played": True, "PlayCount": 0}}
EMPTY = {"TotalRecordCount": 0, "Items": []}


def collect(series=SERIES, episodes=EMPTY, check=True):
    def fetch(path, params):
        if path == "/Users":
            return [{"Id": "u1"}, {"Id": "u2"}]
        if "ParentId" in params:
            assert params["ParentId"] == "s1"
            return episodes(path) if callable(episodes) else episodes
        return {"TotalRecordCount": 1, "Items": [series]}
    return collect_title_observation(
        fetch=fetch, jellyfin_type="Series", folder="Show", media_key="TV/Show",
        now=datetime(2026, 12, 7, 12), check_empty_series=check)


def test_show_without_episodes_counts_as_absent():
    assert collect()["absence_verified"] is True


def test_only_checked_when_asked():
    assert collect(check=False)["absence_verified"] is False


@pytest.mark.parametrize("answer", [
    {"TotalRecordCount": 1, "Items": [{"Id": "e1"}]},
    {"TotalRecordCount": 0},
    {"Items": []},
    None,
])
def test_episodes_or_unclear_answer_preserve(answer):
    assert collect(episodes=answer)["absence_verified"] is False


def test_one_user_seeing_an_episode_preserves():
    def episodes(path):
        return EMPTY if "/u1/" in path else {"TotalRecordCount": 1, "Items": [{"Id": "e1"}]}
    assert collect(episodes=episodes)["absence_verified"] is False


def test_failed_episode_request_preserves():
    def episodes(path):
        raise TimeoutError("offline")
    assert collect(episodes=episodes)["absence_verified"] is False


@pytest.mark.parametrize("tag", ["keep", "keep-all", "keep-all-seasons", "keep-forever"])
def test_keep_tags_preserve(tag):
    assert collect(series={**SERIES, "Tags": [tag]})["absence_verified"] is False


def test_favorite_preserves():
    series = {**SERIES, "UserData": {**SERIES["UserData"], "IsFavorite": True}}
    assert collect(series=series)["absence_verified"] is False


def test_transport_accepts_the_episode_query():
    transport = ScheduledJellyfinGET(base_url="http://127.0.0.1:1", token="synthetic", timeout_seconds=1)
    with pytest.raises(Exception) as error:
        transport("/Users/u1/Items", {"ParentId": "s1", "ExcludeLocationTypes": "Virtual"})
    assert str(error.value) != "query_rejected"
