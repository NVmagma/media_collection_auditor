"""Administrator-only action to forget a tracking record that has no folder."""
import hmac
import secrets
from urllib.parse import urlsplit
from flask import Blueprint, request, session

from app.json_forget_missing import ForgetRefused, forget
from app.state_lock import StateLockBusy

MESSAGES = {
    'selection_invalid': 'Invalid request.',
    'dry_run': 'Turn off Dry Run before forgetting a record.',
    'library_unavailable': 'That library is not configured.',
    'library_unreadable': 'A lifecycle directory could not be read, so nothing was changed.',
    'pending_operation': 'An operation is pending. Resolve it first.',
    'record_not_found': 'That tracking record no longer exists. Reload the page.',
    'folder_exists': 'A folder with that name exists, so the record was kept.',
}


def create_blueprint(*, is_admin):
    bp = Blueprint('forget_missing', __name__)

    @bp.app_context_processor
    def inject():
        if not is_admin(): return {}
        session.setdefault('forget_missing_csrf', secrets.token_urlsafe(32))
        return {'forget_csrf': session['forget_missing_csrf']}

    @bp.post('/api/forget-missing')
    def post():
        if not is_admin():
            return {'ok': False, 'message': 'Administrator access required.'}, 403
        data = request.get_json(silent=True)
        origin = request.headers.get('Origin')
        token = data.get('csrf') if isinstance(data, dict) else None
        if (not origin or urlsplit(origin).netloc != request.host or not isinstance(token, str)
                or not session.get('forget_missing_csrf')
                or not hmac.compare_digest(token.encode(), session['forget_missing_csrf'].encode())):
            return {'ok': False, 'message': 'Invalid request. Reload the page.'}, 403
        if set(data) != {'csrf', 'library', 'title', 'stage'}:
            return {'ok': False, 'message': MESSAGES['selection_invalid']}, 400
        try:
            result = forget(library=data['library'], title=data['title'], stage=data['stage'])
        except ForgetRefused as error:
            return {'ok': False, 'message': MESSAGES.get(error.args[0], 'Refused.')}, 409
        except StateLockBusy:
            return {'ok': False, 'message': 'A scan or settings operation holds the lock. Try again shortly.'}, 409
        except Exception:
            return {'ok': False, 'message': 'Could not forget the record; nothing was changed.'}, 409
        response = {'ok': True, **result}
        return response, 200

    @bp.after_request
    def no_cache(response):
        response.headers['Cache-Control'] = 'no-store'
        return response

    return bp
