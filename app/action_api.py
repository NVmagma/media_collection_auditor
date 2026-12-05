"""Routes an assistant uses to ask the auditor to do something, with its separate action token.

Each route stores a request first. Low-impact requests run at once through the same guarded code the
dashboard uses; anything that can move or delete media waits for an administrator to approve it in the
dashboard. The token is checked by the application's before_request hook, which sends everything under
/api/v1/actions/ to authorize_action instead of the read-only token.
"""
from flask import Blueprint, request

from app import action_executors as executors
from app import action_requests as store
from app.action_requests import ActionRefused

MAX_BODY = 4096
HTTP = {'invalid_params': 400, 'unknown_kind': 400, 'rate_limited': 429, 'too_many_pending': 429,
        'store_unavailable': 503, 'worker_unavailable': 409, 'settings_unavailable': 503,
        'state_unavailable': 503}
APPROVAL_NOTICE = ('A person must approve this request in the auditor dashboard under Action requests. '
                   'Nothing has run yet.')


def create_blueprint(*, read_state):
    bp = Blueprint('action_api', __name__)

    def body():
        if request.content_length is not None and request.content_length > MAX_BODY:
            raise ActionRefused('invalid_params')
        data = request.get_json(silent=True) if request.data else {}
        if not isinstance(data, dict):
            raise ActionRefused('invalid_params')
        return data

    def respond(record, *, created):
        out = {'schema_version': 1, 'request': store.public(record), 'media_actions_authorized': False}
        if not created:
            out['duplicate_of_pending_request'] = True
        status = record['status']
        if status == 'pending':
            return {**out, 'message': APPROVAL_NOTICE}, 202
        if status == 'executed':
            return out, 200
        return out, 409 if status == 'refused' else 200

    def submit(kind):
        try:
            data = body()
            params, tier = executors.prepare(kind, data, read_state=read_state)
            record, created = store.create(kind, params, note=data.get('note'), tier=tier)
        except ActionRefused as error:
            code = error.args[0]
            return {'schema_version': 1, 'status': 'refused', 'code': code,
                    'media_actions_authorized': False}, HTTP.get(code, 409)
        if tier == 'direct' and created:
            ok, code = executors.execute(kind, params)
            try:
                record = store.finish(record['id'], ok=ok, code=code, by='assistant')
            except ActionRefused:
                pass
        return respond(record, created=created)

    @bp.post('/api/v1/actions/scan')
    def scan():
        return submit('scan')

    @bp.post('/api/v1/actions/protect-title')
    def protect_title():
        return submit('protect_title')

    @bp.post('/api/v1/actions/forget-record')
    def forget_record():
        return submit('forget_record')

    @bp.get('/api/v1/actions/requests')
    def requests_list():
        status = request.args.get('status')
        if any(key != 'status' for key in request.args) or len(request.args.getlist('status')) > 1:
            return {'status': 'invalid_query'}, 400
        try:
            rows = store.list_recent(20, status)
        except ActionRefused as error:
            return {'status': error.args[0]}, HTTP.get(error.args[0], 400)
        return {'schema_version': 1, 'requests': [store.public(row) for row in rows]}, 200

    @bp.get('/api/v1/actions/requests/<request_id>')
    def requests_get(request_id):
        try:
            record = store.get(request_id)
        except ActionRefused as error:
            return {'status': error.args[0]}, HTTP.get(error.args[0], 400)
        if record is None:
            return {'status': 'not_found'}, 404
        return {'schema_version': 1, 'request': store.public(record)}, 200

    @bp.after_request
    def no_cache(response):
        response.headers['Cache-Control'] = 'no-store'
        return response

    return bp
