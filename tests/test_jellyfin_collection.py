import pytest
from datetime import datetime

from app.jellyfin_collection import collect_title_observation

NOW = datetime(2026, 10, 20, 12)


def item(item_id="item-1", path="/media/Movies/Movie/file.mkv", tags=None,
         favorite=False):
    return {"Id": item_id, "Path": path, "Tags": tags or [],
            "UserData": {"IsFavorite": favorite, "Played": False, "PlayCount": 0}}


def transport(pages, users=None):
    users = users if users is not None else [{"Id": "u1"}, {"Id": "u2"}]
    def fetch(path, params):
        if path == "/Users":
            return users
        uid = path.split("/")[2]
        records = pages[uid]
        start, limit = params["StartIndex"], params["Limit"]
        return {"TotalRecordCount": len(records),
                "Items": records[start:start + limit]}
    return fetch


def collect(fetch, page_size=1):
    return collect_title_observation(
        fetch=fetch, jellyfin_type="Movie", folder="Movie",
        media_key="Movies/Movie", now=NOW, page_size=page_size)


def test_protection_aggregates_across_users_and_pages():
    pages = {"u1": [item("other", "/media/Movies/Other/file.mkv"),
                    item(tags=["keep-forever"])],
             "u2": [item(favorite=True)]}
    result = collect(transport(pages))
    assert result["status"] == "shape_valid_untrusted"
    assert result["signals"]["protected"] is True
    assert result["signals"]["keep_all"] is True
    assert result["signals"]["favorite"] is True
    assert result["authorization"] == "not_authorized"


def test_missing_user_page_blocks():
    def fetch(path, params):
        if path == "/Users":
            return [{"Id": "u1"}, {"Id": "u2"}]
        if "/u2/" in path:
            raise TimeoutError("offline")
        return {"TotalRecordCount": 1, "Items": [item()]}
    result = collect(fetch)
    assert result["status"] == "blocked"
    assert "jellyfin_collection_incomplete" in result["blockers"]
    assert result["signals"] is None


def test_missing_pagination_metadata_blocks():
    def fetch(path, params):
        return [{"Id": "u1"}] if path == "/Users" else {"Items": [item()]}
    assert collect(fetch)["status"] == "blocked"


def test_ambiguous_same_folder_blocks():
    pages = {"u1": [item()], "u2": [item("other-id", "/elsewhere/Movie/file.mkv")]}
    result = collect(transport(pages))
    assert "jellyfin_title_ambiguous" in result["blockers"]


def test_missing_title_blocks():
    pages = {"u1": [item("other", "/media/Movies/Other/file.mkv")],
             "u2": []}
    assert "jellyfin_title_unmatched" in collect(transport(pages))["blockers"]


def test_missing_tags_or_userdata_blocks():
    broken = item()
    broken.pop("Tags")
    pages = {"u1": [broken], "u2": []}
    assert "jellyfin_collection_incomplete" in collect(transport(pages))["blockers"]


def test_empty_users_fail_closed():
    assert collect(transport({}, users=[]))["status"] == "blocked"


def test_duplicate_items_across_pages_fail_closed():
    pages = {"u1": [item(), item()], "u2": []}
    assert collect(transport(pages))["status"] == "blocked"


def test_boxset_does_not_block_valid_movie_or_match_title():
    boxset = item("collection", "/media/Movies/Movie/file.mkv")
    boxset["Type"] = "BoxSet"
    movie = item("real-movie", "/media/Movies/Movie/file.mkv", ["keep-forever"])
    movie["Type"] = "Movie"
    result = collect(transport({"u1": [boxset, movie], "u2": [boxset, movie]}))
    assert result["status"] == "shape_valid_untrusted"
    assert result["signals"]["protected"] is True
    assert result["authorization"] == "not_authorized"


def test_boxset_only_never_counts_as_matching_movie():
    boxset = item("collection", "/media/Movies/Movie/file.mkv")
    boxset["Type"] = "BoxSet"
    result = collect(transport({"u1": [boxset], "u2": [boxset]}))
    assert result["status"] == "blocked"
    assert "jellyfin_title_unmatched" in result["blockers"]


def test_unexpected_episode_still_blocks_movie_collection():
    episode = item("episode", "/media/Movies/Movie/file.mkv")
    episode["Type"] = "Episode"
    result = collect(transport({"u1": [episode], "u2": [episode]}))
    assert result["status"] == "blocked"


def test_title_missing_for_one_user_is_unknown_even_after_protected_match():
    result = collect(transport({"u1": [item(tags=["keep-forever"])], "u2": []}))
    assert result["status"] == "blocked"
    assert "jellyfin_title_user_coverage_incomplete" in result["blockers"]
    assert result["signals"] is None
    assert result["identity"] is None


def test_single_backslash_in_path_blocks():
    result = collect(transport({"u1": [item(path="/media/Movies/Movie/a" + chr(92) + "b.mkv")],
                                "u2": [item()]}))
    assert result["status"] == "blocked"
    assert result["signals"] is None


def test_collection_grouping_disabled_for_every_user_and_page():
    pages = {"u1": [item("other", "/media/Movies/Other/file.mkv"),
                    item(tags=["not-at-all"])],
             "u2": [item(tags=["not-at-all"])]}
    underlying = transport(pages)
    observed = []
    def fetch(path, params):
        if path != "/Users":
            observed.append(dict(params))
            if params.get("CollapseBoxSetItems") != "false":
                return {"TotalRecordCount": 0, "Items": []}
        return underlying(path, params)
    result = collect(fetch)
    assert result["status"] == "shape_valid_untrusted"
    assert result["signals"]["disliked"] is True
    assert len(observed) == 3
    assert all(query["CollapseBoxSetItems"] == "false" for query in observed)


def test_only_complete_unmatched_catalogs_prove_absence_for_metadata_cleanup():
    assert collect(transport({'u1':[],'u2':[]}))['absence_verified'] is True
    def failed(path,params):
        if path=='/Users':return [{'Id':'u1'}]
        raise TimeoutError('unavailable')
    assert collect(failed)['absence_verified'] is False
    assert collect(transport({'u1':[item(path='/media/Movies/movie/file.mkv')],'u2':[]}))['absence_verified'] is False
    assert collect(transport({'u1':[item()],'u2':[item()]}))['absence_verified'] is False


# --- Users who have no access to the title's library (opt-in) ---

LIBRARY = "lib-removal"
FOLDERS = [{"ItemId": "lib-movies", "Locations": ["/media/Movies"]},
           {"ItemId": LIBRARY, "Locations": ["/media/Movies_removal"]}]
REMOVAL_PATH = "/media/Movies_removal/Movie/file.mkv"


def access_transport(pages, policies, folders=FOLDERS):
    users = [{"Id": uid, "Policy": policy} for uid, policy in policies.items()]
    base = transport(pages, users)
    def fetch(path, params):
        if path == "/Library/VirtualFolders":
            if folders is None:
                raise TimeoutError("offline")
            return folders
        return base(path, params)
    return fetch


def collect_ignoring(fetch, enabled=True):
    return collect_title_observation(
        fetch=fetch, jellyfin_type="Movie", folder="Movie", media_key="Movies/Movie", now=NOW,
        ignore_users_without_library_access=enabled)


ALL = {"EnableAllFolders": True, "BlockedMediaFolders": []}
ONLY_MOVIES = {"EnableAllFolders": False, "EnabledFolders": ["lib-movies"]}
BLOCKED = {"EnableAllFolders": True, "BlockedMediaFolders": [LIBRARY]}


def test_user_without_library_access_is_skipped_only_when_enabled():
    pages = {"u1": [item(path=REMOVAL_PATH)], "u2": []}
    fetch = access_transport(pages, {"u1": ALL, "u2": ONLY_MOVIES})
    assert collect_ignoring(fetch)["status"] == "shape_valid_untrusted"
    blocked = collect_ignoring(fetch, enabled=False)
    assert "jellyfin_title_user_coverage_incomplete" in blocked["blockers"]


def test_blocked_media_folder_counts_as_no_access():
    pages = {"u1": [item(path=REMOVAL_PATH)], "u2": []}
    result = collect_ignoring(access_transport(pages, {"u1": ALL, "u2": BLOCKED}))
    assert result["status"] == "shape_valid_untrusted"


def test_user_with_access_who_cannot_see_the_title_still_blocks():
    """For example a blocked tag: Jellyfin allows the library, so the missing data matters."""
    pages = {"u1": [item(path=REMOVAL_PATH)], "u2": []}
    result = collect_ignoring(access_transport(pages, {"u1": ALL, "u2": ALL}))
    assert "jellyfin_title_user_coverage_incomplete" in result["blockers"]
    granted = {"EnableAllFolders": False, "EnabledFolders": [LIBRARY]}
    result = collect_ignoring(access_transport(pages, {"u1": ALL, "u2": granted}))
    assert "jellyfin_title_user_coverage_incomplete" in result["blockers"]


def test_one_user_without_access_does_not_excuse_another():
    pages = {"u1": [item(path=REMOVAL_PATH)], "u2": [], "u3": []}
    fetch = access_transport(pages, {"u1": ALL, "u2": ONLY_MOVIES, "u3": ALL})
    assert "jellyfin_title_user_coverage_incomplete" in collect_ignoring(fetch)["blockers"]


def test_a_skipped_user_with_a_visible_title_still_counts_their_signals():
    pages = {"u1": [item(path=REMOVAL_PATH)], "u2": [item(path=REMOVAL_PATH, favorite=True)]}
    result = collect_ignoring(access_transport(pages, {"u1": ALL, "u2": ONLY_MOVIES}))
    assert result["signals"]["favorite"] is True


@pytest.mark.parametrize("policy", [None, {}, {"EnableAllFolders": "false"}, {"EnableAllFolders": False},
                                    {"EnableAllFolders": False, "EnabledFolders": "lib-movies"}])
def test_unclear_policy_keeps_the_full_requirement(policy):
    pages = {"u1": [item(path=REMOVAL_PATH)], "u2": []}
    result = collect_ignoring(access_transport(pages, {"u1": ALL, "u2": policy}))
    assert "jellyfin_title_user_coverage_incomplete" in result["blockers"]


@pytest.mark.parametrize("folders", [None, [], "bad", [{"ItemId": "x", "Locations": ["/media/Other"]}],
                                     [{"ItemId": "a", "Locations": ["/media/Movies_removal"]},
                                      {"ItemId": "b", "Locations": ["/media/Movies_removal"]}]])
def test_unreadable_or_ambiguous_libraries_keep_the_full_requirement(folders):
    pages = {"u1": [item(path=REMOVAL_PATH)], "u2": []}
    result = collect_ignoring(access_transport(pages, {"u1": ALL, "u2": ONLY_MOVIES}, folders))
    assert "jellyfin_title_user_coverage_incomplete" in result["blockers"]


def test_library_path_must_match_whole_folder_names():
    folders = [{"ItemId": LIBRARY, "Locations": ["/media/Movies_rem"]}]
    pages = {"u1": [item(path=REMOVAL_PATH)], "u2": []}
    result = collect_ignoring(access_transport(pages, {"u1": ALL, "u2": ONLY_MOVIES}, folders))
    assert "jellyfin_title_user_coverage_incomplete" in result["blockers"]


def test_transport_allows_only_the_library_list_route():
    from app.jellyfin_transport import ScheduledJellyfinGET, ScheduledTransportError
    fetch = ScheduledJellyfinGET(base_url="http://127.0.0.1:1", token="t")
    for path in ("/Library/Refresh", "/Library/VirtualFolders/Query", "/Library"):
        with pytest.raises(ScheduledTransportError, match="route_rejected"):
            fetch(path, None)


def test_option_is_off_by_default_on_the_settings_page():
    from app import config_store
    key = "JELLYFIN_IGNORE_USERS_WITHOUT_LIBRARY_ACCESS"
    assert key in config_store.FIELDS["Safety"] and config_store.DEFAULTS[key] == "false"
    assert key in config_store.BOOLS and key in config_store.FIELD_HELP
