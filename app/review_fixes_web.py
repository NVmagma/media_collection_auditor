"""Administrator one-click fixes on the Review screen. Nothing here moves or deletes media."""
import hmac
import secrets
from threading import Lock
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlsplit
from flask import Blueprint, request, session

from app.jellyfin_refresh import request_library_scan
from app.json_worker_service import SERVICE, settings_snapshot

COOLDOWN_SECONDS = 60


def create_blueprint(*, is_admin, load_settings=settings_snapshot, scan_active=lambda: SERVICE.running,
                     send=request_library_scan, clock=monotonic):
    bp = Blueprint('review_fixes', __name__)
    lock = Lock()
    last = [None]

    @bp.app_context_processor
    def inject():
        if not is_admin(): return {}
        session.setdefault('review_fix_csrf', secrets.token_urlsafe(32))
        return {'review_fix_csrf': session['review_fix_csrf']}

    @bp.post('/api/jellyfin-rescan')
    def rescan():
        if not is_admin():
            return {'ok': False, 'message': 'Administrator access required.'}, 403
        data = request.get_json(silent=True)
        token = data.get('csrf') if isinstance(data, dict) else None
        origin = request.headers.get('Origin')
        if (not origin or urlsplit(origin).netloc != request.host or not isinstance(token, str)
                or not session.get('review_fix_csrf')
                or not hmac.compare_digest(token.encode(), session['review_fix_csrf'].encode())):
            return {'ok': False, 'message': 'Invalid request. Reload the page.'}, 403
        if scan_active():
            return {'ok': False, 'message': 'An auditor scan is running. Try again when it finishes.'}, 409
        with lock:
            if last[0] is not None and clock() - last[0] < COOLDOWN_SECONDS:
                return {'ok': False, 'message': 'A rescan was just requested. Wait a minute.'}, 429
            last[0] = clock()
        try:
            send(load_settings())
        except Exception as error:
            if isinstance(error, HTTPError): error.close()
            return {'ok': False, 'message': 'Jellyfin did not accept the request. Check the connection in Settings.'}, 502
        return {'ok': True, 'message': 'Jellyfin accepted the library scan. When it finishes, run a scan here to recheck.'}

    @bp.after_request
    def no_cache(response):
        response.headers['Cache-Control'] = 'no-store'
        return response

    return bp
