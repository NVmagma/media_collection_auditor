"""Use separate API credentials. None of them grants dashboard administrator access.

The read-only token reads data. The action token can only create action requests; it cannot read
the read-only routes, and the read-only token cannot create requests.
"""
import hmac
import os
import re
from config_store import setting


def read_only_service_enabled():
    value = os.environ.get("READ_ONLY_API_SERVICE", "false").strip().lower()
    if value not in ("true", "false"):
        raise RuntimeError("READ_ONLY_API_SERVICE must be true or false")
    return value == "true"


def authorize_summary(authorization):
    """Return an HTTP error, or None when authorized. A missing or invalid token disables the API."""
    token = setting("INTEGRATION_API_TOKEN")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
        return {"status": "disabled"}, 404
    match = re.fullmatch(r"(?i:Bearer) ([A-Za-z0-9_-]{32,256})", authorization or "")
    if not match or not hmac.compare_digest(match.group(1), token):
        return {"status": "unauthorized"}, 401, {"WWW-Authenticate": "Bearer"}
    return None


def authorize_action(authorization):
    """Authorize the action API. A missing, invalid or read-only-equal token disables it."""
    token = setting("ACTION_API_TOKEN")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token) or hmac.compare_digest(
            token.encode(), setting("INTEGRATION_API_TOKEN").encode()):
        return {"status": "disabled"}, 404
    match = re.fullmatch(r"(?i:Bearer) ([A-Za-z0-9_-]{32,256})", authorization or "")
    if not match or not hmac.compare_digest(match.group(1), token):
        return {"status": "unauthorized"}, 401, {"WWW-Authenticate": "Bearer"}
    return None


def action_api_enabled():
    return authorize_action("") != ({"status": "disabled"}, 404)
