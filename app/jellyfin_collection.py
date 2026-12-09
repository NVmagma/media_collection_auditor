"""Read Jellyfin data and check that the required information is complete.

The caller supplies the trusted fetch(path, params) transport. Missing or partial
data blocks the affected action. Collection results still need fresh protection
checks before a move.
"""

from __future__ import annotations

from datetime import datetime
import re
from pathlib import PurePosixPath

from app.jellyfin_signals import review_jellyfin_observation
from app.protected_titles import ProtectionUnavailable, is_protected
from app.removal_marks import MarksUnavailable, is_marked

PAGE_SIZE = 100
FIELDS = ("played", "favorite", "disliked", "keep", "keep_all", "protected")
DEFAULT_TAG_NAMES = {"keep": "keep", "disliked": "not-at-all",
                     "keep_all": "keep-all-seasons", "protected": "keep-forever"}


# Messages raised below are fixed text. Only these may appear in diagnostics, never raw service output.
KNOWN_FAILURES = frozenset({
    "Users response missing or empty", "Invalid or duplicate users", "Pagination metadata missing",
    "Jellyfin page offset mismatch", "Jellyfin result count changed during pagination",
    "Incomplete Jellyfin page", "Invalid Jellyfin item", "Missing or inconsistent Jellyfin item fields",
    "Unexpected Jellyfin media type"})


def safe_failure(error):
    """Describe a failure using only its type and a fixed, known message."""
    name = type(error).__name__
    message = str(error)
    if isinstance(error, ValueError) and message in KNOWN_FAILURES:
        return f"{name}: {message}"
    if name == "ScheduledTransportError" and re.fullmatch(r"[a-z_]{1,48}", message):
        return f"{name}: {message}"
    return name


def _lacks_library_access(policy, library_id):
    """True only when Jellyfin's own policy clearly shuts this user out of the library."""
    if not isinstance(policy, dict) or type(policy.get("EnableAllFolders")) is not bool:
        return False
    if policy["EnableAllFolders"]:
        blocked = policy.get("BlockedMediaFolders")
        return isinstance(blocked, list) and library_id in blocked
    enabled = policy.get("EnabledFolders")
    return isinstance(enabled, list) and library_id not in enabled


def _users_without_access(fetch, users, missing, path):
    """Users missing from the results whose Jellyfin policy gives them no access to the title's library."""
    folders = fetch("/Library/VirtualFolders", None)
    if not isinstance(folders, list):
        return set()
    owners = []
    for folder in folders:
        if not isinstance(folder, dict) or not isinstance(folder.get("ItemId"), str) or not folder["ItemId"]:
            continue
        for location in folder.get("Locations") or ():
            if isinstance(location, str) and location.startswith("/") and path.startswith(location.rstrip("/") + "/"):
                owners.append((len(location), folder["ItemId"]))
    if not owners:
        return set()
    longest = max(length for length, _ in owners)
    library_ids = {library_id for length, library_id in owners if length == longest}
    if len(library_ids) != 1:
        return set()
    library_id = next(iter(library_ids))
    return {user["Id"] for user in users
            if user.get("Id") in missing and _lacks_library_access(user.get("Policy"), library_id)}


def validated_tag_names(tag_names=None):
    names = DEFAULT_TAG_NAMES if tag_names is None else tag_names
    if (not isinstance(names, dict) or set(names) != set(DEFAULT_TAG_NAMES)
            or any(not isinstance(value, str) or not value or value.strip() != value
                   or len(value) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in value)
                   for value in names.values())):
        raise ValueError("Explicit valid Jellyfin tag mapping required")
    result = {key: value.lower() for key, value in names.items()}
    if len(set(result.values())) != len(result):
        raise ValueError("Conflicting Jellyfin tag names")
    return result


def _has_no_episodes(fetch, user_ids, series_id):
    """True only when every user's complete answer lists no real episode or video under the series."""
    try:
        for uid in user_ids:
            data = fetch(f"/Users/{uid}/Items", {
                "ParentId": series_id, "Recursive": "true", "IncludeItemTypes": "Episode,Movie,Video",
                "ExcludeLocationTypes": "Virtual", "StartIndex": 0, "Limit": 1,
            })
            if (not isinstance(data, dict) or type(data.get("TotalRecordCount")) is not int
                    or data["TotalRecordCount"] != 0 or data.get("Items") != []):
                return False
    except Exception:
        return False  # An unanswered check is not proof that the show is empty.
    return True


def collect_title_observation(*, fetch, jellyfin_type, folder, media_key, now,
                              page_size=PAGE_SIZE, tag_names=None, excluded_series_path=None,
                              ignore_users_without_library_access=False, check_empty_series=False):
    if (jellyfin_type not in ("Movie", "Series") or not isinstance(folder, str)
            or not folder or folder in (".", "..") or "/" in folder or chr(92) in folder):
        raise ValueError("Movie/Series and single folder name required")
    if not callable(fetch) or type(page_size) is not int or page_size < 1 or page_size > 1000:
        raise ValueError("Invalid Jellyfin collection configuration")
    if not isinstance(now, datetime) or now.tzinfo is not None:
        raise ValueError("Naive observation clock required")
    tag_names = validated_tag_names(tag_names)
    if excluded_series_path is not None and (jellyfin_type != 'Series'
            or not isinstance(excluded_series_path, str)
            or not excluded_series_path.startswith('/')
            or PurePosixPath(excluded_series_path).name != folder):
        raise ValueError('Exact staged series path required')
    blockers = []
    failure = None
    matched = []
    near_match = False
    try:
        users = fetch("/Users", None)
        if not isinstance(users, list) or not users:
            raise ValueError("Users response missing or empty")
        ids = [user.get("Id") for user in users if isinstance(user, dict)]
        if (len(ids) != len(users) or any(not isinstance(uid, str) or not uid for uid in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("Invalid or duplicate users")
        for uid in ids:
            start = 0
            seen_ids = set()
            expected_total = None
            while True:
                data = fetch(f"/Users/{uid}/Items", {
                    "Recursive": "true", "IncludeItemTypes": jellyfin_type,
                    "ExcludeItemTypes": "BoxSet",
                    "CollapseBoxSetItems": "false",
                    "Fields": "Path,Tags", "StartIndex": start, "Limit": page_size,
                })
                if not isinstance(data, dict) or type(data.get("TotalRecordCount")) is not int:
                    raise ValueError("Pagination metadata missing")
                if ("StartIndex" in data and
                        (type(data["StartIndex"]) is not int or data["StartIndex"] != start)):
                    raise ValueError("Jellyfin page offset mismatch")
                total = data["TotalRecordCount"]
                if expected_total is None:
                    expected_total = total
                elif total != expected_total:
                    raise ValueError("Jellyfin result count changed during pagination")
                items = data.get("Items")
                if (total < 0 or not isinstance(items, list) or
                        len(items) > page_size or start + len(items) > total or
                        (start < total and not items) or
                        (start < total and len(items) != min(page_size, total - start))):
                    raise ValueError("Incomplete Jellyfin page")
                for item in items:
                    if not isinstance(item, dict):
                        raise ValueError("Invalid Jellyfin item")
                    item_id, path = item.get("Id"), item.get("Path")
                    tags, user_data = item.get("Tags"), item.get("UserData")
                    if (not isinstance(item_id, str) or not item_id or item_id in seen_ids
                            or not isinstance(path, str) or not path.startswith("/")
                            or any(part in (".", "..") for part in path.split("/"))
                            or "//" in path or chr(92) in path
                            or not isinstance(tags, list)
                            or any(not isinstance(tag, str) for tag in tags)
                            or not isinstance(user_data, dict)
                            or type(user_data.get("IsFavorite")) is not bool
                            or type(user_data.get("Played")) is not bool
                            or type(user_data.get("PlayCount")) is not int
                            or user_data["PlayCount"] < 0
                            ):
                        raise ValueError("Missing or inconsistent Jellyfin item fields")
                    seen_ids.add(item_id)
                    # Jellyfin can return BoxSet collections despite type filters.
                    # Do not match collections as movies or shows. The fields above must
                    # still be valid; otherwise stop using this result.
                    if item.get("Type") == "BoxSet":
                        continue
                    if item.get("Type") is not None and item["Type"] != jellyfin_type:
                        raise ValueError("Unexpected Jellyfin media type")
                    pure = PurePosixPath(path)
                    name = pure.parent.name if jellyfin_type == "Movie" else pure.name
                    import unicodedata
                    if name!=folder and unicodedata.normalize('NFC',name).casefold()==unicodedata.normalize('NFC',folder).casefold():
                        near_match=True
                    if name == folder and path != excluded_series_path:
                        matched.append((uid, item_id, path, tags, user_data))
                start += len(items)
                if start == total:
                    break
    except (Exception) as exc:
        # Block the action if the request fails or the response is invalid.
        blockers.append("jellyfin_collection_incomplete")
        blockers.append(type(exc).__name__)
        failure = safe_failure(exc)
    if not matched:
        blockers.append("jellyfin_title_unmatched")
    if matched:
        covered = {uid for uid, *_ in matched}
        if covered != set(ids) and ignore_users_without_library_access is True:
            # Opt-in: a user whose Jellyfin policy denies the title's library cannot see it, so do not require it.
            try:
                paths = {path for _, _, path, _, _ in matched}
                if len(paths) == 1:
                    covered |= _users_without_access(fetch, users, set(ids) - covered, next(iter(paths)))
            except Exception:
                pass  # Any doubt keeps the full coverage requirement.
        if covered != set(ids):
            blockers.append("jellyfin_title_user_coverage_incomplete")
        # The same Jellyfin item may appear for several users. Different
        # item IDs or paths are ambiguous, even when the folder names match.
        identities = {(item_id, path) for _, item_id, path, _, _ in matched}
        if len(identities) != 1:
            blockers.append("jellyfin_title_ambiguous")
    # A title on the auditor's own protection list is treated like one tagged keep-forever. An unreadable
    # list blocks the title: nothing may move or be deleted when protection cannot be known.
    locally_protected = False
    try:
        locally_protected = is_protected(media_key)
    except ProtectionUnavailable:
        blockers.append("local_protection_unavailable")
    signals = {name: False for name in FIELDS}
    observed_tags = set()
    if not blockers:
        for _, _, _, tags, data in matched:
            normalized = {tag.lower() for tag in tags}
            observed_tags.update(normalized)
            signals["played"] |= data["Played"] or data["PlayCount"] > 0
            signals["favorite"] |= data["IsFavorite"]
            signals["keep"] |= tag_names["keep"] in normalized
            signals["disliked"] |= tag_names["disliked"] in normalized
            keep_all_tv = jellyfin_type == 'Series' and 'keep-all' in normalized
            signals["keep"] |= keep_all_tv
            signals["keep_all"] |= tag_names["keep_all"] in normalized or keep_all_tv
            signals["protected"] |= tag_names["protected"] in normalized
        try:
            locally_marked = is_marked(media_key)
        except MarksUnavailable:
            locally_marked = False  # An unreadable removal list can only make the scan do less.
        if locally_marked:
            signals["disliked"] = True  # Same effect as the not-at-all tag; protection still wins.
        if locally_protected:
            signals["protected"] = True
            observed_tags.add(tag_names["protected"].lower())
        if signals["protected"]:
            signals["keep_all"] = True
    absence_verified = blockers == ['jellyfin_title_unmatched'] and not near_match
    # Jellyfin keeps listing a show after its last episode is gone. For a folder already known to hold no
    # video, such an entry counts as absent unless anyone marked the show to be kept.
    if (check_empty_series and jellyfin_type == 'Series' and matched and not blockers and not near_match
            and not any(signals[name] for name in ("favorite", "keep", "keep_all", "protected"))):
        absence_verified = _has_no_episodes(
            fetch, sorted({uid for uid, *_ in matched}), matched[0][1])
    observation = {
        "media_key": media_key, "observed_at": now,
        "coverage_complete": not blockers, "request_succeeded": not blockers,
        "signals": signals if not blockers else None,
    }
    contract = review_jellyfin_observation(
        observation=observation, media_key=media_key, now=now)
    return {
        **({"failure": failure} if failure else {}),
        "status": "blocked" if blockers or contract["blockers"] else "shape_valid_untrusted",
        "blockers": blockers + contract["blockers"],
        "signals": contract["signals"] if not blockers else None,
        "observed_tags": tuple(sorted(observed_tags)) if not blockers else None,
        "locally_protected": locally_protected,
        "identity": (matched[0][1], matched[0][2]) if not blockers else None,
        "absence_verified": absence_verified,
        "authorization": "not_authorized",
        "production_activation": "disabled",
        "read_only": True,
    }
