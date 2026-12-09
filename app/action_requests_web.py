"""Let an administrator approve or deny the requests an assistant made. Action tokens cannot do this."""
import hmac
import secrets
from urllib.parse import urlsplit
from flask import Blueprint, abort, redirect, render_template, request, session, url_for

from app import action_executors as executors
from app import action_requests as store
from app import protected_titles, removal_marks
from app.action_requests import ActionRefused

NOTICES = {
    'approved': 'Approved and run. See the result below.',
    'denied': 'Request denied. Nothing was run.',
    'not_pending': 'That request is no longer pending (it was already decided or has expired).',
    'not_found': 'That request no longer exists.',
    'store_unavailable': 'The request list could not be read.',
    'unprotected': 'Protection removed. The normal lifecycle applies to that title again.',
    'unprotect_missing': 'That title is no longer protected.',
    'unmarked': 'Removal mark cleared. The normal lifecycle applies to that title again.',
    'unmark_missing': 'That title is no longer marked for removal.',
    'protection_unavailable': 'The protection list could not be read or written. Nothing was changed.',
}
KIND_LABELS = {'scan': 'Run a scan', 'forget_record': 'Forget a tracking record', 'protect_title': 'Protect a title'}
RESULT_LABELS = {
    'scan_queued': 'Scan queued.', 'record_forgotten': 'Record forgotten. No media was touched.',
    'scan_busy': 'A scan is already running or queued.', 'settings_changed': 'Dry Run was changed after the request was made, so the scan did not start.',
    'cooldown': 'Live scans must start at least 15 minutes apart.', 'review_required': 'Settings or a retained operation need review.',
    'not_ready': 'The scan worker was not ready.', 'worker_unavailable': 'The serialized worker is not enabled.',
    'dry_run': 'Dry Run is on, so records cannot be forgotten.', 'record_not_found': 'That tracking record no longer exists.',
    'folder_exists': 'A folder with that name exists, so the record was kept.', 'pending_operation': 'An operation is pending. Resolve it first.',
    'library_unreadable': 'A lifecycle directory could not be read, so nothing was changed.', 'library_unavailable': 'That library is not configured.',
    'lock_busy': 'A scan or settings operation holds the lock. Try again shortly.', 'failed': 'The action did not complete; nothing was changed.',
    'title_protected': 'Title protected.', 'already_protected': 'Already protected; nothing changed.',
    'protection_list_full': 'The protection list is full.', 'protection_list_unreadable': 'The protection list could not be read, so nothing was changed.',
    'expired': 'Expired without a decision.', 'denied': 'Denied.', 'outcome_unknown': 'The outcome was not recorded. Review the dashboard before retrying.',
}


def create_blueprint(*, is_admin, current_name, read_state):
    bp = Blueprint('action_requests', __name__)

    def csrf_token():
        return session.setdefault('action_requests_csrf', secrets.token_urlsafe(32))

    @bp.before_request
    def admin_only():
        if not is_admin():
            return {'ok': False, 'message': 'Administrator access required.'}, 403

    @bp.after_request
    def no_cache(response):
        response.headers['Cache-Control'] = 'no-store'
        return response

    @bp.app_context_processor
    def pending_badge():
        if not is_admin():
            return {}
        try:
            return {'action_requests_pending': store.pending_count()}
        except Exception:
            return {'action_requests_pending': None}

    @bp.get('/action-requests')
    def page():
        try:
            rows = store.list_recent(50)
            error = None
        except ActionRefused as exc:
            rows, error = [], NOTICES.get(exc.args[0], 'The request list could not be read.')
        try:
            protected = protected_titles.entries()
            protection_error = None
        except protected_titles.ProtectionUnavailable:
            protected, protection_error = [], 'The protection list could not be read. Live scans are paused until it is repaired.'
        try:
            marked, marks_error = removal_marks.entries(), None
        except removal_marks.MarksUnavailable:
            marked, marks_error = [], 'The removal list could not be read. Nothing is treated as marked.'
        notice = NOTICES.get(request.args.get('notice', ''))
        result = RESULT_LABELS.get(request.args.get('result', ''))
        return render_template('action_requests.html', csrf=csrf_token(), pending=[r for r in rows if r['status'] == 'pending'],
                               recent=[r for r in rows if r['status'] != 'pending'], notice=notice, result=result,
                               error=error, kinds=KIND_LABELS, results=RESULT_LABELS,
                               protected=protected, protection_error=protection_error, marked=marked, marks_error=marks_error)

    @bp.post('/action-requests/<request_id>')
    def decide(request_id):
        origin = request.headers.get('Origin') or request.headers.get('Referer')
        token = request.form.get('csrf', '')
        if (not origin or urlsplit(origin).netloc != request.host or not session.get('action_requests_csrf')
                or not hmac.compare_digest(token.encode(), session['action_requests_csrf'].encode())):
            abort(403)
        decision = request.form.get('decision')
        if decision not in ('approve', 'deny'):
            abort(400)
        by = current_name()
        try:
            if decision == 'deny':
                store.deny(request_id, by=by)
                return redirect(url_for('action_requests.page', notice='denied'))
            record = store.claim(request_id, by=by)
        except ActionRefused as exc:
            return redirect(url_for('action_requests.page', notice=exc.args[0] if exc.args[0] in NOTICES else 'store_unavailable'))
        ok, code = executors.execute(record['kind'], record['params'])
        try:
            store.finish(record['id'], ok=ok, code=code, by=by)
        except ActionRefused:
            code = 'outcome_unknown'
        return redirect(url_for('action_requests.page', notice='approved', result=code))

    @bp.post('/removal-marks/<identifier>/remove')
    def unmark(identifier):
        origin = request.headers.get('Origin') or request.headers.get('Referer')
        token = request.form.get('csrf', '')
        if (not origin or urlsplit(origin).netloc != request.host or not session.get('action_requests_csrf')
                or not hmac.compare_digest(token.encode(), session['action_requests_csrf'].encode())):
            abort(403)
        try:
            removed = removal_marks.remove(identifier)
        except (removal_marks.MarksRefused, removal_marks.MarksUnavailable):
            return redirect(url_for('action_requests.page', notice='protection_unavailable'))
        if removed is None:
            return redirect(url_for('action_requests.page', notice='unmark_missing'))
        try:
            store.audit('unmarked', {'id': identifier, 'kind': 'remove_title', 'tier': 'admin',
                                     'params': {'library': removed['library'], 'title': removed['title']}}, by=current_name())
        except ActionRefused:
            pass
        return redirect(url_for('action_requests.page', notice='unmarked'))

    @bp.post('/protected-titles/<identifier>/remove')
    def unprotect(identifier):
        origin = request.headers.get('Origin') or request.headers.get('Referer')
        token = request.form.get('csrf', '')
        if (not origin or urlsplit(origin).netloc != request.host or not session.get('action_requests_csrf')
                or not hmac.compare_digest(token.encode(), session['action_requests_csrf'].encode())):
            abort(403)
        try:
            removed = protected_titles.remove(identifier)
        except (protected_titles.ProtectionRefused, protected_titles.ProtectionUnavailable):
            return redirect(url_for('action_requests.page', notice='protection_unavailable'))
        if removed is None:
            return redirect(url_for('action_requests.page', notice='unprotect_missing'))
        try:
            store.audit('unprotected', {'id': identifier, 'kind': 'protect_title', 'tier': 'admin',
                                        'params': {'library': removed['library'], 'title': removed['title']}},
                        by=current_name())
        except ActionRefused:
            pass  # The protection is already removed; the audit write failing must not hide that.
        return redirect(url_for('action_requests.page', notice='unprotected'))

    return bp
