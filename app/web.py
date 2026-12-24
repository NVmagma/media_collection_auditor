import json
import gzip
import os
import hmac
import requests
import posixpath
import re
import time
import secrets
import threading
import io
from concurrent.futures import ThreadPoolExecutor
from stat import S_IFDIR
import zipfile
from urllib.parse import quote
from datetime import timedelta
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit
from pathlib import Path
from flask import Flask, render_template, request, Response, redirect, url_for, session, g, send_file, make_response

from app.unraid_setup import authenticate
from app.data_folder import data_folder_problem
from app.stage_entries import is_housekeeping
from app.media_libraries import configured_media_libraries, media_key_for, media_library_for, split_media_key
from lifecycle_decisions import decide
from dashboard_tracking_snapshot import read_json_dashboard_snapshot, lifecycle_clock, observation_datetime, summarize_dashboard_clocks, dashboard_overview, build_scan_view
from connection_tests import check_connection, SERVICES
from audit_history import read_history
from manual_rescue import rescue_title
from auth import session_key, jellyfin_login, current_user, store_token, discard_token, verify_user
from run_control import snapshot, request_run
import config_store
from config_store import FIELDS, KEYS, SECRETS, BOOLS, DEFAULTS, FIELD_HELP, load_config, save_config, validate, redacted_config, setting
from integration_api import authorize_summary, authorize_action, action_api_enabled, read_only_service_enabled
from integration_status import (selected_backup_status, selected_scan_capture, project_scan_capture, read_selected_coverage, selected_run_snapshot, selected_run_history, selected_audit_status_report, audit_status_report, collect_widget_media_index, widget_media_urls, widget_media_base,
    read_selected_tracking_status as read_tracking_status,
    read_selected_tracking_titles as read_tracking_titles,
    read_selected_dashboard_state as read_dashboard_state)

app = Flask(__name__)
app.secret_key = os.urandom(32).hex() if read_only_service_enabled() else session_key()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.environ.get("WEB_SECURE_COOKIE", "false").lower() == "true",
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=12))



@app.before_request
def require_login():
    if read_only_service_enabled() and request.endpoint not in (
        'integration_summary','integration_audit_status','integration_titles','integration_readiness',
        'integration_coverage','integration_scan_history','integration_proposals','integration_backup_status',
        'integration_bottlenecks','integration_title_lookup','integration_title_search','health'):
        return {'status':'read_only_service'},404
    # Without the data folder, saved tokens and accounts cannot be trusted, so answer before using them.
    if request.endpoint not in ('health','static','login_background'):
        problem = data_folder_problem(config_store.CONFIG_FILE)
        if problem:
            if request.path.startswith('/api/') or request.endpoint == 'metrics':
                return {'ok':False,'status':'storage_unavailable','message':'The data folder cannot be read.'},503
            return render_template('data_unavailable.html',problem=problem),503
    if request.endpoint == 'metrics':
        # Scrapers use the read-only token; dashboard sessions do not apply.
        return authorize_summary(request.headers.get('Authorization'))
    if request.path.startswith('/api/v1/'):
        # The action token and the read-only token are not interchangeable.
        authorize = authorize_action if request.path.startswith('/api/v1/actions/') else authorize_summary
        failure=authorize(request.headers.get('Authorization'))
        if failure is not None: return failure
        if request.endpoint is None and getattr(request.routing_exception,'code',None)==404:
            return {'status':'route_not_found','schema_version':1,'message':'Unknown integration route. See /api/v1/readiness for supported routes.'},404
        return None
    app.config['SESSION_COOKIE_SECURE'] = setting('WEB_SECURE_COOKIE', 'false') == 'true'
    if request.endpoint in ('setup','login','login_background','health','static'): return None
    g.user=current_user()
    if g.user is None:
        if request.path.startswith('/api/'): return {'ok':False,'message':'Please sign in.'},401
        return redirect(url_for('login'))
    if request.endpoint in ('settings','test_connection','test_notification','run_now','rescue','integration_setup','cleanup_review','tracking_review','arr_coverage_review','tracking_archive','tracking_archive_history','tv_season_review') and not g.user['admin']:
        if request.path.startswith('/api/'): return {'ok':False,'message':'Administrator access required.'},403
        return Response('Administrator access required.',403)

@app.context_processor
def user_context():
    return {'viewer':getattr(g,'user',None)}

@app.get("/login-background")
def login_background():
    path = Path(os.environ.get("WEB_LOGIN_IMAGE_FILE", "/app/logs/login-background.jpg"))
    if path.is_file():
        return send_file(path, mimetype="image/jpeg", max_age=3600)
    # The bundled artwork: copied into static in the image, in unraid/assets in a source checkout.
    root = Path(__file__).resolve().parent
    for bundled in (root / "static/login-background.webp",
                    root.parent / "unraid/assets/Media_Collection_Auditor_Badge.webp"):
        if bundled.is_file():
            return send_file(bundled, mimetype="image/webp", max_age=3600)
    return Response(status=404)

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        from app.unraid_setup import setup_pending
        if setup_pending(): return redirect(url_for("setup"))
        if current_user():
            return redirect(url_for("dashboard"))
        return render_template("login.html", error=None)
    origin = request.headers.get("Origin") or request.headers.get("Referer")
    if not origin or urlsplit(origin).netloc != request.host:
        return Response("Invalid request origin.", 403)
    username = request.form.get("username", "")[:128]
    password = request.form.get("password", "")
    if not username or not password:
        return render_template("login.html", error="Enter a username and password."), 400
    local_login = authenticate(username, password)
    user, login_error = (None, None) if local_login else jellyfin_login(username, password)
    if user and not verify_user(user["token"], user["id"]):
        user = None
        login_error = "Jellyfin authenticated you, but the account could not be verified. Check Jellyfin permissions and the server URL."
    discard_token(session.get("jf_handle"))
    session.clear()
    if user:
        session.update(provider="jellyfin", jf_handle=store_token(user["token"], user["id"]))
    elif local_login:
        from app.unraid_setup import account_version
        session.update(provider="local", account_version=account_version())
    else:
        return render_template("login.html", error=login_error or "Invalid credentials for the local administrator account."), 401
    session.permanent = True
    return redirect(url_for("dashboard"))

@app.route('/setup', methods=['GET', 'POST'])
def setup():
    from app.unraid_setup import setup_pending, complete_setup
    if not setup_pending(): return redirect(url_for('login'))
    error = None
    if request.method == 'POST':
        if not _same_origin(): return Response('Invalid request origin.', 403)
        try:
            complete_setup(request.form.get('code',''), request.form.get('username',''), request.form.get('password',''))
            session.clear()
            return redirect(url_for('login'))
        except (OSError, ValueError): error = 'Setup failed. Check the code and use a password of at least 12 characters.'
    return render_template('setup.html', error=error), 400 if error else 200


def _same_origin():
    try:
        origin = urlsplit(request.headers.get('Origin') or request.headers.get('Referer') or '')
        return origin.scheme in ('http', 'https') and origin.netloc == request.host
    except ValueError: return False


@app.post('/account')
def update_account():
    if not admin_authorized(): return Response('Administrator access required.', 403)
    if not _same_origin(): return Response('Invalid request origin.', 403)
    from app.unraid_setup import authenticate, change_account
    if session.get('provider') == 'local' and not authenticate(request.form.get('current_username',''), request.form.get('current_password','')):
        return Response('Current administrator credentials are required.', 403)
    try: change_account(request.form.get('username',''), request.form.get('password',''))
    except (OSError, ValueError): return Response('Account update failed. Use a username and a password of 12–256 characters.', 400)
    session.clear()
    return redirect(url_for('login'))


@app.post("/logout")
def logout():
    origin = request.headers.get("Origin") or request.headers.get("Referer")
    if not origin or urlsplit(origin).netloc != request.host:
        return Response("Invalid request origin.", 403)
    discard_token(session.get("jf_handle"))
    session.clear()
    return redirect(url_for("login"))


ACTION_LOG_FILE = os.environ.get("ACTION_LOG_FILE", "/app/logs/auditor_actions.jsonl")
STATE_FILE = os.environ.get("STATE_FILE", "/app/logs/auditor_state.json")


@app.after_request
def compress_dashboard(response):
    """Compress the large dashboard pages. Pages that echo request input are deliberately left alone."""
    if (request.endpoint in ("dashboard", "dashboard_review") and response.status_code == 200
            and not response.direct_passthrough and "Content-Encoding" not in response.headers
            and request.accept_encodings["gzip"] > 0):
        response.set_data(gzip.compress(response.get_data(), compresslevel=5))
        response.headers["Content-Encoding"] = "gzip"
        response.vary.add("Accept-Encoding")
    return response


@app.after_request
def integration_response_headers(response):
    if request.path.startswith("/api/v1/") or request.endpoint in ("integration_setup", "settings", "setup", "login", "update_account"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Authorization"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _integration_readiness():
    """Check the selected tracking source without fetching services or exposing credentials."""
    binding='not_required'
    report=read_tracking_status(STATE_FILE)
    selected=selected_run_snapshot(snapshot) if not read_only_service_enabled() else {}
    available = isinstance(report, dict) and report.get('status') == 'advisory_only'
    return {
        'schema_version': 1, 'api_version': 'v1',
        'status': 'ready' if available else 'unavailable',
        'tracking_available': available, 'binding_status': binding,
        'storage_authority': 'json',
        'freshness_verified': False, 'read_only': True,
        'media_actions_authorized': False,
        'execution_mode': selected.get('execution_mode','read_only_integration'),
        'title_details_enabled': setting('INTEGRATION_API_TITLE_DETAILS', 'false').lower() == 'true',
        'poster_lookup_enabled': setting('INTEGRATION_API_MEDIA', 'false').lower() == 'true',
        'coordinator_scope': 'unavailable' if read_only_service_enabled() else 'current_process',
        'routes': ['/api/v1/readiness', '/api/v1/summary', '/api/v1/audit-status',
                   '/api/v1/titles/oldest-waiting', '/api/v1/titles/leaving-soon', '/api/v1/coverage', '/api/v1/scan-history', '/api/v1/proposals', '/api/v1/backup-status', '/api/v1/bottlenecks',
                   '/api/v1/titles/lookup', '/api/v1/titles/search', '/api/v1/protected-titles', '/api/v1/staged-seasons'],
        'libraries': _known_library_names(), 'title_limit': 10,
        'backup_selection_configured': all(setting(key) for key in ('INTEGRATION_API_BACKUP_DIRECTORY', 'INTEGRATION_API_BACKUP_IDENTITY', 'INTEGRATION_API_BACKUP_FINGERPRINT')),
        'coverage_enabled': setting('INTEGRATION_API_COVERAGE', 'false').lower() == 'true',
        'action_api_enabled': action_api_enabled() and not read_only_service_enabled(),
        'build': _build_info(),
    }


def _build_info():
    """Report the source revision baked into the image so a rollout can be confirmed."""
    revision = os.environ.get('AUDITOR_BUILD_REVISION', '').strip().lower()
    if not re.fullmatch('[0-9a-f]{40}', revision):
        return {'revision': None, 'short': None, 'candidate_tag': None}
    return {'revision': revision, 'short': revision[:7], 'candidate_tag': 'json-candidate-' + revision}


@app.get('/api/v1/readiness')
def integration_readiness():
    report = _integration_readiness()
    return report, 200 if report['status'] == 'ready' else 503


@app.get('/integrations')
def integration_setup():
    # Require a browser administrator. The read-only API token cannot open this page.
    configured = authorize_summary(None)
    token_ready = configured is not None and configured[1] == 401
    return render_template('integrations.html', readiness=_integration_readiness(), token_ready=token_ready)


@app.get('/api/v1/backup-status')
def integration_backup_status():
    if request.args:
        return {'status':'invalid_query'}, 400
    report = selected_backup_status()
    return report, 200 if report['packet_verified'] else 503


def _scan_api_report(*, title_details=False):
    capture = None if read_only_service_enabled() else selected_scan_capture()
    return project_scan_capture(capture, title_details=title_details)


def _title_details_enabled():
    return setting('INTEGRATION_API_TITLE_DETAILS', 'false').lower() == 'true'


@app.get('/api/v1/scan-history')
def integration_scan_history():
    values = {}
    for key, default, maximum in (('page', '1', 100), ('page_size', '5', 20)):
        raw = request.args.get(key, default)
        if len(request.args.getlist(key)) > 1 or not re.fullmatch(r'[1-9][0-9]{0,2}', raw) or int(raw) > maximum:
            return {'status':'invalid_pagination'}, 400
        values[key] = int(raw)
    outcome = request.args.get('outcome', 'all')
    if outcome not in ('all','completed','review','unknown') or len(request.args.getlist('outcome')) > 1:
        return {'status':'invalid_outcome'}, 400
    include_titles = request.args.get('include_titles', 'false')
    if include_titles not in ('true', 'false') or len(request.args.getlist('include_titles')) > 1:
        return {'status':'invalid_query'}, 400
    include_titles = include_titles == 'true'
    if include_titles:
        if not _title_details_enabled():
            return {'status':'title_details_disabled'}, 404
        if values['page_size'] > 5:  # Each scan can carry up to 100 title rows.
            return {'status':'invalid_pagination'}, 400
    report = _scan_api_report(title_details=include_titles)
    rows = report.pop('rows')
    base = {**report, **values, 'outcome':outcome, 'pagination_scope':'current_capture',
            'retained_limit':100}
    if rows is None:
        return {**base, 'items':None, 'total_records':None, 'has_more':False}, 503
    rows = [row for row in rows if outcome == 'all' or row['group'] == outcome]
    start = (values['page'] - 1) * values['page_size']
    return {**base, 'items':rows[start:start+values['page_size']], 'total_records':len(rows),
            'has_more':start+values['page_size'] < len(rows)}, 200


@app.get('/api/v1/proposals')
def integration_proposals():
    report = _scan_api_report()
    rows = report.pop('rows')
    latest = rows[0] if rows else None
    verified = bool(latest and latest['group'] == 'completed' and latest['mode'] == 'Preview')
    return {**report, 'proposal_scope':'latest_recorded_attempt',
            'proposal_kind':'counts_only', 'latest_attempt':latest,
            'preview_completed':verified,
            'moves_proposed':latest['moves_proposed'] if verified else None,
            'discovery_changes':latest['discovery_changes'] if verified else None}, 503 if rows is None else 200


@app.get('/api/v1/coverage')
def integration_coverage():
    if setting('INTEGRATION_API_COVERAGE', 'false').lower() != 'true':
        return {'status':'disabled'}, 404
    library = request.args.get('library')
    if (library is not None and library not in _known_library_names()) or len(request.args.getlist('library')) > 1:
        return {'status':'invalid_library'}, 400
    base = {'schema_version':1, 'read_only':True, 'automatic_action':'none',
            'freshness_verified':False, 'media_actions_authorized':False,
            'observation_scope':'local_inventory_and_selected_tracking',
            'filesystem_snapshot_atomic':False}
    try:
        config = load_config()
        definitions = configured_media_libraries({**os.environ, **config}, allow_none=True)
        enabled = [definition.name for definition in definitions]
        if library is not None and library not in enabled:
            return {**base, 'status':'library_disabled'}, 400
        if library is not None:
            enabled = [library]
        if not enabled:
            return {**base, 'status':'no_enabled_libraries', 'rows':[], 'complete':False}, 503
        inventory_config = {**config, 'ENABLE_MOVIES':str('Movies' in enabled).lower(),
                            'ENABLE_TV':str('TV' in enabled).lower()}
        if str({**os.environ, **config}.get('MEDIA_LIBRARIES', '')).strip():
            # Limit the inventory to the selected registered libraries.
            inventory_config['MEDIA_LIBRARIES'] = json.dumps([
                {'name':d.name, 'type':d.media_type, 'root':d.root} for d in definitions if d.name in enabled])
        def build(state):
            stages, warnings = filesystem_stages(state, inventory_config, max_entries=10000)
            result = summarize_dashboard_clocks(state, stages, warnings, libraries=enabled)
            # If coverage is incomplete, leave totals unknown instead of showing partial counts as complete.
            if not result['complete']:
                for key in ('missing_dates','invalid_dates','future_dates','records_without_stage_folder'):
                    result[key] = None
            return result
        result = read_selected_coverage(STATE_FILE, build)
        if load_config() != config:
            raise RuntimeError('Settings changed during observation')
        return {**base, **result, 'status':'advisory_only' if result['complete'] else 'unavailable'}, 200 if result['complete'] else 503
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        return {**base, 'status':'unavailable', 'rows':None, 'complete':False,
                'storage_authority':'unavailable', 'state_revision':None}, 503


def _saved_observations():
    """Settings, local time, saved tracking, run state and scan history for read-only reports."""
    config = load_config()
    # load_config drops keys the Settings page does not list, but the worker reads the saved consent from the file.
    try:
        from app.json_worker_service import read_saved_settings
        saved = read_saved_settings()
    except ValueError:
        saved = {}
    settings = {**os.environ, **config}
    for key in ('REMOVAL_DELETION_CONSENT', 'TV_SEASON_DELETION_CONSENT'):
        if saved.get(key): settings[key] = saved[key]
    zone = ZoneInfo(settings.get('DAILY_RUN_TIMEZONE') or settings.get('TZ') or 'UTC')
    now = datetime.now(zone).replace(tzinfo=None)
    state = read_json_dashboard_snapshot(STATE_FILE, require_existing=True).state
    run = None if read_only_service_enabled() else selected_run_snapshot(snapshot)
    history = [row for row in read_history(100) if isinstance(row, dict)]
    return settings, now, state, run, history


@app.get('/api/v1/bottlenecks')
def integration_bottlenecks():
    """Explain where saved lifecycle records are stuck. Read-only; never scans or acts."""
    from app.bottleneck_report import build_report, valid_filter
    allowed = {'titles', 'reason', 'library', 'stage'}
    if any(key not in allowed or len(request.args.getlist(key)) != 1 for key in request.args):
        return {'status': 'invalid_query'}, 400
    titles = request.args.get('titles', 'false')
    if titles not in ('true', 'false'):
        return {'status': 'invalid_query'}, 400
    include_titles = titles == 'true'
    reason, library, stage = (request.args.get(key) for key in ('reason', 'library', 'stage'))
    if include_titles and setting('INTEGRATION_API_TITLE_DETAILS', 'false').lower() != 'true':
        return {'status': 'title_details_disabled'}, 404
    if not include_titles and any(value is not None for value in (reason, library, stage)):
        return {'status': 'invalid_query'}, 400
    error = valid_filter(reason, library, stage, _known_library_names())
    if error:
        return {'status': error}, 400
    try:
        settings, now, state, run, history = _saved_observations()
        report = build_report(state=state, history=history, settings=settings, run=run, now=now,
                              include_titles=include_titles, reason=reason, library=library, stage=stage)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        return {'schema_version': 1, 'status': 'unavailable', 'read_only': True,
                'media_actions_authorized': False}, 503
    return report, 200


def _title_lookup_response(*, exact):
    """Shared handler for single-title lookup and name search. Read-only; never scans or acts."""
    from app.bottleneck_report import valid_filter
    from app.title_lookup import find_titles
    key = 'title' if exact else 'q'
    allowed = {key, 'library', 'stage'}
    if any(name not in allowed or len(request.args.getlist(name)) != 1 for name in request.args):
        return {'status': 'invalid_query'}, 400
    if not _title_details_enabled():
        return {'status': 'title_details_disabled'}, 404
    value = request.args.get(key)
    if (not value or not value.strip() or len(value) > (255 if exact else 100)
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        return {'status': 'invalid_query'}, 400
    library, stage = request.args.get('library'), request.args.get('stage')
    error = valid_filter(None, library, stage, _known_library_names())
    if error:
        return {'status': error}, 400
    try:
        from app import protected_titles
        try:
            protected = protected_titles.protected_pairs()
        except protected_titles.ProtectionUnavailable:
            protected = None
        settings, now, state, _run, history = _saved_observations()
        report = find_titles(state=state, history=history, settings=settings, now=now,
                             **{('title' if exact else 'query'): value}, library=library, stage=stage,
                             protected=protected)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        return {'schema_version': 1, 'status': 'unavailable', 'read_only': True,
                'media_actions_authorized': False}, 503
    return {'schema_version': 1, **report}, 200


@app.get('/api/v1/protected-titles')
def integration_protected_titles():
    """Titles on the auditor's own protection list. Read-only."""
    from app import protected_titles
    if request.args:
        return {'status': 'invalid_query'}, 400
    if not _title_details_enabled():
        return {'status': 'title_details_disabled'}, 404
    try:
        rows = protected_titles.entries()
    except protected_titles.ProtectionUnavailable:
        return {'schema_version': 1, 'status': 'unavailable', 'read_only': True,
                'media_actions_authorized': False}, 503
    return {'schema_version': 1, 'status': 'advisory_only', 'read_only': True, 'media_actions_authorized': False,
            'total': len(rows), 'limit': 100, 'truncated': len(rows) > 100,
            'items': [{key: row[key] for key in ('library', 'title', 'added_at', 'added_by')} for row in rows[:100]]}, 200


@app.get('/api/v1/staged-seasons')
def integration_staged_seasons():
    """Individual staged TV seasons (Leaving Soon / season Holding), per season. Read-only; never scans or acts."""
    from app.json_readonly_scan import _days
    from app.json_tracking_store import JsonTrackingStore
    from app.tv_season_holding import holding_seasons
    if request.args:
        return {'status': 'invalid_query'}, 400
    if not _title_details_enabled():
        return {'status': 'title_details_disabled'}, 404
    try:
        holding_days = _days({'HOLDING_DAYS': setting('HOLDING_DAYS', '7')}, 'HOLDING_DAYS', '7')
    except ValueError:
        return {'schema_version': 1, 'status': 'unavailable', 'read_only': True, 'media_actions_authorized': False}, 503
    display_zone = (setting('DAILY_RUN_TIMEZONE', '') or os.environ.get('DAILY_RUN_TIMEZONE')
                    or os.environ.get('TZ') or None)
    try:
        # Read-only: open + verify a session, never checkpoint; unknown state blocks rather than guessing.
        with JsonTrackingStore(STATE_FILE).session() as session:
            view = holding_seasons(session.state, holding_days=holding_days, display_zone=display_zone)
            session.verify()
    except Exception:
        return {'schema_version': 1, 'status': 'unavailable', 'read_only': True, 'media_actions_authorized': False}, 503
    items = view['rows']
    return {'schema_version': 1, 'status': 'advisory_only', 'read_only': True, 'media_actions_authorized': False,
            'freshness_verified': False, 'total': len(items), 'incomplete': view['incomplete'], 'items': items}, 200


@app.get('/api/v1/titles/lookup')
def integration_title_lookup():
    """One tracked title by exact folder name: stage, saved dates, time to next step, latest decision."""
    return _title_lookup_response(exact=True)


@app.get('/api/v1/titles/search')
def integration_title_search():
    """Tracked titles whose folder name contains the text, across stages and libraries."""
    return _title_lookup_response(exact=False)


@app.get("/api/v1/summary")
def integration_summary():
    report = read_tracking_status(STATE_FILE)
    return report, 503 if report["status"] == "unavailable" else 200


_WIDGET_MEDIA_CACHE = {}
_WIDGET_MEDIA_LOCK = threading.Lock()


def _widget_media_index(base, token, media_type):
    """Cache display data for five minutes. Do not use it to decide media actions."""
    if not widget_media_base(base) or not token:
        raise ValueError("Invalid media transport")
    key = (base, token, media_type)
    with _WIDGET_MEDIA_LOCK:
        cached = _WIDGET_MEDIA_CACHE.get(key)
        if cached and time.monotonic() - cached[0] < 300:
            return cached[1], "cached"
    deadline = time.monotonic() + 8

    def fetch(path, params):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("Media lookup deadline exceeded")
        response = requests.get(base + path, params=params, headers=_poster_headers(token),
                                timeout=(min(2, remaining), min(4, remaining)), allow_redirects=False)
        if response.status_code != 200:
            raise ValueError("Media lookup unavailable")
        data = response.json()
        if time.monotonic() > deadline:
            raise ValueError("Media lookup deadline exceeded")
        return data

    index = collect_widget_media_index(fetch, media_type)
    with _WIDGET_MEDIA_LOCK:
        if len(_WIDGET_MEDIA_CACHE) >= 4:
            _WIDGET_MEDIA_CACHE.clear()
        _WIDGET_MEDIA_CACHE[key] = (time.monotonic(), index)
    return index, "collected"


def _integration_title_media(report):
    if not isinstance(report.get("items"), list):
        return report
    enabled = setting("INTEGRATION_API_MEDIA", "false").lower() == "true"
    report["media_lookup_status"] = "disabled" if not enabled else "available"
    config = load_config() if enabled else {}
    base = config.get("JELLYFIN_HOST_URL", os.environ.get("JELLYFIN_HOST_URL", "")).rstrip("/")
    # Use the saved Jellyfin URL for service calls and browser links by default.
    # A separate browser URL supports internal Docker names and reverse proxies.
    public = widget_media_base(setting("JELLYFIN_PUBLIC_URL", base))
    if enabled and not public:
        report["media_lookup_status"] = "unavailable"
    report["media_cache_max_age_seconds"] = 300 if enabled else None
    token = config.get("JELLYFIN_API_TOKEN", os.environ.get("JELLYFIN_API_TOKEN", ""))
    indexes = {}
    for item in report["items"]:
        library = item["library"]
        if enabled and public and library not in indexes:
            try:
                indexes[library], _ = _widget_media_index(base, token, _jellyfin_type_for(library) or "Movie")
            except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
                indexes[library] = None
                report["media_lookup_status"] = "unavailable"
        item.update(widget_media_urls(item, indexes.get(library), public))
        if not enabled:
            item["match_status"] = "disabled"
    return report


@app.get("/api/v1/titles/oldest-waiting", defaults={"view": "oldest-waiting"})
@app.get("/api/v1/titles/leaving-soon", defaults={"view": "leaving-soon"})
def integration_titles(view):
    if setting("INTEGRATION_API_TITLE_DETAILS", "false").lower() != "true":
        return {"status": "disabled"}, 404
    library = request.args.get('library')
    if (library is not None and library not in _known_library_names()) or len(request.args.getlist('library')) > 1:
        return {'status': 'invalid_library'}, 400
    options = {} if library is None else {'library': library}
    days = 7
    if view == "leaving-soon":
        config = load_config()
        try:
            days = max(1, int(config.get("HOLDING_DAYS", os.environ.get("HOLDING_DAYS", "7"))))
        except (ValueError, TypeError):
            days = 0
    report = _integration_title_media(read_tracking_titles(STATE_FILE, view, holding_days=days, **options))
    return report, 503 if report["status"] == "unavailable" else 200


@app.get("/api/v1/audit-status")
def integration_audit_status():
    if read_only_service_enabled():
        report = audit_status_report(None)
        report["source"] = "coordinator_unavailable_in_read_only_service"
        return report, 503
    report = selected_audit_status_report(snapshot)
    return report, 503 if report["status"] == "unavailable" else 200


def load_actions(limit=250):
    if os.environ.get('AUDITOR_WORKER_MODE') == 'json_serialized':
        from app.json_activity import project_activity
        return project_activity(read_history(100),limit=min(limit,1000))
    path = Path(ACTION_LOG_FILE)
    if not path.exists():
        return []
    actions = []
    try:
        with path.open() as handle:
            for line in handle:
                try:
                    actions.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return list(reversed(actions[-limit:]))


def load_state():
    return read_dashboard_state(STATE_FILE)



def _live_jellyfin_signals(config):
    """Keep a short-lived copy of tags and favorites for display, never for approving file changes."""
    base = config.get("JELLYFIN_HOST_URL", os.environ.get("JELLYFIN_HOST_URL", "")).rstrip("/")
    token = config.get("JELLYFIN_API_TOKEN", os.environ.get("JELLYFIN_API_TOKEN", "")).strip()
    if not base.startswith(("http://", "https://")) or not token:
        return None
    tag_names = {
        "keep": config.get("KEEP_TAG", os.environ.get("KEEP_TAG", "keep")).casefold(),
        "protected": config.get("PROTECT_TAG", os.environ.get("PROTECT_TAG", "keep-forever")).casefold(),
        "disliked": config.get("DISLIKE_TAG", os.environ.get("DISLIKE_TAG", "not-at-all")).casefold(),
        "keep_all": config.get("KEEP_ALL_SEASONS_TAG", os.environ.get("KEEP_ALL_SEASONS_TAG", "keep-all-seasons")).casefold(),
    }
    headers = _poster_headers(token)
    by_type = {"Movie": {}, "Series": {}}

    def fetch(path, params=None):
        response = requests.get(base + path, params=params, headers=headers,
                                timeout=(3, 20), allow_redirects=False)
        response.raise_for_status()
        return response.json()

    def items_of(payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("Items"), list):
            raise ValueError("Unexpected Jellyfin item list")
        return payload["Items"]

    users = fetch("/Users")
    if not isinstance(users, list) or not users or any(not user.get("Id") for user in users):
        return None
    # Tags belong to the item, so one library-wide request per media type is enough. Favorites are
    # per user, so each user is asked only for their favorites instead of the whole library.
    with ThreadPoolExecutor(max_workers=4) as pool:
        library_jobs = {media_type: pool.submit(
            fetch, "/Items", {"Recursive": "true", "IncludeItemTypes": media_type, "Fields": "Path,Tags"})
            for media_type in ("Movie", "Series")}
        favorite_jobs = [pool.submit(
            fetch, "/Users/" + quote(str(user["Id"]), safe="") + "/Items",
            {"Recursive": "true", "IncludeItemTypes": "Movie,Series", "Filters": "IsFavorite", "Fields": "Path"})
            for user in users]
        library_items = {media_type: items_of(job.result()) for media_type, job in library_jobs.items()}
        favorite_items = [items_of(job.result()) for job in favorite_jobs]
    blank = {"favorite": False, "keep": False, "protected": False, "disliked": False, "keep_all": False}
    for media_type, items in library_items.items():
        for media in items:
            folder = _poster_folder(media, media_type)
            if not folder:
                continue
            sig = by_type[media_type].setdefault(folder, dict(blank))
            tags = {str(t).casefold() for t in (media.get("Tags") or [])}
            for key, tag in tag_names.items():
                sig[key] |= tag in tags
            if sig["protected"]:
                sig["keep_all"] = True
    for items in favorite_items:
        for media in items:
            media_type = media.get("Type")
            folder = _poster_folder(media, media_type) if media_type in by_type else ""
            if folder:
                by_type[media_type].setdefault(folder, dict(blank))["favorite"] = True
    # Every configured library reads the signals for its Jellyfin media type.
    signals = {"Movies": by_type["Movie"], "TV": by_type["Series"]}
    for definition in configured_media_libraries({**os.environ, **config}, allow_none=True):
        signals[definition.name] = by_type["Series" if definition.is_tv else "Movie"]
    return signals


def _dashboard_signals(config):
    """Never make a page wait for Jellyfin once a value exists.

    A fresh value (under 60 seconds) is used as is. An older one (under 15 minutes) is still shown while a
    background thread refreshes it. Anything older, or a failure, shows as unknown, never as verified.
    """
    now = time.monotonic()
    cache_key = tuple(sorted((key, config.get(key, os.environ.get(key, "")))
                              for key in ("JELLYFIN_HOST_URL", "JELLYFIN_API_TOKEN", "KEEP_TAG",
                                          "PROTECT_TAG", "DISLIKE_TAG", "KEEP_ALL_SEASONS_TAG")))
    with _SIGNAL_LOCK:
        cached = _SIGNAL_CACHE if _SIGNAL_CACHE.get("key") == cache_key else {}
        age = now - cached["time"] if cached else None
        if cached and age < _SIGNAL_TTL:
            return cached["value"]
        done = _start_signal_refresh(cache_key, config)
    if cached and age < _SIGNAL_MAX_AGE:
        return cached["value"]
    done.wait(timeout=_SIGNAL_COLD_WAIT)  # First load after a start: wait briefly, then show unknown rather than hang.
    with _SIGNAL_LOCK:
        fresh = _SIGNAL_CACHE if _SIGNAL_CACHE.get("key") == cache_key else {}
        return fresh.get("value")


def _start_signal_refresh(cache_key, config):
    """Start at most one background refresh. The caller holds _SIGNAL_LOCK."""
    event = _SIGNAL_REFRESH.get("event")
    if event is not None and not event.is_set() and _SIGNAL_REFRESH.get("key") == cache_key:
        return event
    event = threading.Event()
    _SIGNAL_REFRESH.update(event=event, key=cache_key)
    snapshot = dict(config)

    def refresh():
        value = None
        try:
            value = _live_jellyfin_signals(snapshot)
        except Exception:
            app.logger.warning("Dashboard Jellyfin signals unavailable", exc_info=True)
        finally:
            with _SIGNAL_LOCK:
                _SIGNAL_CACHE.update(key=cache_key, time=time.monotonic(), value=value)
            event.set()

    threading.Thread(target=refresh, name="jellyfin-signals", daemon=True).start()
    return event


def _signals_age_seconds():
    with _SIGNAL_LOCK:
        return None if "time" not in _SIGNAL_CACHE else int(time.monotonic() - _SIGNAL_CACHE["time"])


_SIGNAL_LOCK = threading.Lock()
_SIGNAL_CACHE = {}
_SIGNAL_REFRESH = {}
_SIGNAL_TTL = 60
_SIGNAL_MAX_AGE = 900
_SIGNAL_COLD_WAIT = 2

def filesystem_stages(state, config, *, max_entries=None):
    """Read-only lifecycle inventory. Missing mounts are reported, not counted as empty."""
    from app.media_libraries import configured_media_libraries, library_stage_paths, media_key_for
    stages = {label: [] for label in ("Waiting", "Holding", "Removal", "Keep")}
    warnings = []
    settings = {**os.environ, **config}
    sections = {"Waiting": "first_seen", "Holding": "queued",
                "Removal": "in_removal", "Keep": "keep_seen"}
    for definition in configured_media_libraries(settings, allow_none=True):
        library = definition.name
        local_roots, _ = library_stage_paths(settings, library)[1:]
        for label, directory in local_roots.items():
            try:
                with os.scandir(directory) as entries:
                    names = []
                    for count, entry in enumerate(entries, 1):
                        if max_entries is not None and count > max_entries:
                            raise OSError('Inventory observation bound exceeded')
                        # Only folders are titles. The listing already says which entries are folders, so
                        # this avoids one network round trip per entry on NFS.
                        if entry.is_dir(follow_symlinks=False) and not is_housekeeping(entry.name, S_IFDIR):
                            names.append(entry.name)
                    names.sort(key=str.casefold)
            except OSError:
                warnings.append(f"{library} {label}: directory unavailable ({directory})")
                continue
            for name in names:
                key = media_key_for(library, name, definition.media_type)
                stages[label].append({
                    "title": name, "library": library,
                    "since": state.get(sections[label], {}).get(key),
                })
    return stages, warnings


_INSPECT_CACHE = {}
_INSPECT_LOCK = threading.Lock()
_INSPECT_TTL = 600
_INSPECT_BUDGET = 0.3  # Seconds a page may spend checking folders it has no result for.
_INSPECT_PENDING = {}
_INSPECT_WORKER = None


def _folder_signature(path):
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_ino, info.st_mtime_ns)


def _inspect_and_remember(path, signature, inspect):
    result = inspect(path)['status'] == 'metadata_only'
    with _INSPECT_LOCK:
        if len(_INSPECT_CACHE) > 5000:
            _INSPECT_CACHE.clear()
        _INSPECT_CACHE[path] = (signature, time.monotonic(), result)
    return result


def _refresh_in_background():
    global _INSPECT_WORKER
    while True:
        with _INSPECT_LOCK:
            if not _INSPECT_PENDING:
                _INSPECT_WORKER = None
                return
            path, inspect = _INSPECT_PENDING.popitem()
        try:
            signature = _folder_signature(path)
            if signature is None:
                raise OSError('Folder unavailable')
            _inspect_and_remember(path, signature, inspect)
        except Exception:
            with _INSPECT_LOCK:
                _INSPECT_CACHE.pop(path, None)  # Uncertain folders become visible again.


def _queue_inspection(path, inspect):
    global _INSPECT_WORKER
    with _INSPECT_LOCK:
        _INSPECT_PENDING[path] = inspect
        if _INSPECT_WORKER is None:
            _INSPECT_WORKER = threading.Thread(target=_refresh_in_background, daemon=True)
            _INSPECT_WORKER.start()


def _metadata_only_cached(path, inspect, deadline=None):
    """Say whether the dashboard may hide this folder, without making the page wait for old results.

    A result for an unchanged folder is used at once; one older than 10 minutes is also rechecked in the
    background. A new or changed folder is checked now until `deadline`, then in the background and shown
    meanwhile. This only decides what the dashboard hides; cleanup and scans do their own fresh checks.
    """
    signature = _folder_signature(path)
    if signature is None:
        return inspect(path)['status'] == 'metadata_only'  # Cannot identify the folder; never cache.
    now = time.monotonic()
    with _INSPECT_LOCK:
        hit = _INSPECT_CACHE.get(path)
    if hit and hit[0] == signature:
        if now - hit[1] >= _INSPECT_TTL:
            _queue_inspection(path, inspect)
        return hit[2]
    if deadline is not None and now >= deadline:
        _queue_inspection(path, inspect)
        return False
    return _inspect_and_remember(path, signature, inspect)


def visible_library_stages(stages, config):
    """Hide verified metadata-only folders without changing files or review inventory."""
    from app.json_worker_cycle import stage_paths
    from app.orphan_inventory import inspect_title
    visible = {stage: [] for stage in stages}
    hidden = 0
    deadline = time.monotonic() + _INSPECT_BUDGET
    settings = {**os.environ, **config}
    for stage, items in stages.items():
        for item in items:
            metadata_only = False
            try:
                paths, _ = stage_paths(settings, item['library'])
                metadata_only = _metadata_only_cached(paths[stage] + '/' + item['title'], inspect_title, deadline)
            except (OSError, RuntimeError, ValueError):
                pass  # An unreadable or uncertain folder stays visible for review.
            if metadata_only: hidden += 1
            else: visible[stage].append(item)
    return visible, hidden


def collection_health(state, stages, warnings, config=None):
    """Compare readable folders and tracking records without changing either."""
    sections = {"Waiting": "first_seen", "Holding": "queued",
                "Removal": "in_removal", "Keep": "keep_seen"}
    config = config or {}
    enabled = {definition.name for definition in configured_media_libraries({**os.environ, **config}, allow_none=True)}
    present = {}
    for stage, items in stages.items():
        for item in items:
            if item["library"] in enabled:
                present.setdefault((item["library"], item["title"]), set()).add(stage)
    unavailable = {(library, stage)
                   for library in sorted(enabled) for stage in sections
                   if any(w.startswith(f"{library} {stage}:") for w in warnings)}
    issues = []
    for (library, title), locations in present.items():
        if len(locations) > 1:
            issues.append({"library": library, "title": title,
                           "detail": "Folder appears in multiple lifecycle directories: "
                                     + ", ".join(sorted(locations)) + ". Review manually; no files were moved.",
                           "hint": "Compare the folders and keep one copy, then run a scan."})
    for stage, items in stages.items():
        for item in items:
            if item["library"] not in enabled or item["since"] is not None:
                continue
            key = media_key_for(item["library"], item["title"])
            recorded = [label for label, section in sections.items()
                        if key in state.get(section, {})]
            if recorded:
                detail = (f"{stage}: folder has no tracking timestamp yet; "
                          f"tracking exists in {', '.join(recorded)}. "
                          "Review after the next audit; no dates were changed.")
            else:
                detail = (f"{stage}: folder has no tracking timestamp yet; "
                          "no lifecycle tracking record exists. "
                          "Manual review recommended; no dates were changed.")
            issues.append({"library": item["library"], "title": item["title"], "detail": detail,
                           "untracked": True,
                           "hint": "Run a scan. If it stays listed, check the reason shown in Scans."})
    for stage, section in sections.items():
        for key in state.get(section, {}):
            if not isinstance(key, str):
                continue
            try:
                library, title = split_media_key(key)
            except ValueError:
                continue
            if library not in enabled or (library, stage) in unavailable:
                continue
            locations = present.get((library, title), set())
            if stage not in locations:
                if locations:
                    detail = (f"{stage} tracking record, but folder is in "
                              + ", ".join(sorted(locations)) + ". Review tracking after the next audit.")
                elif not any(lib == library for lib, _ in unavailable):
                    detail = f"{stage}: tracking record has no matching folder in readable lifecycle directories"
                    issues.append({"library": library, "title": title, "detail": detail,
                                   "forget_stage": stage,
                                   "hint": "If the title was removed on purpose, use Forget this record. "
                                           "Otherwise restore the folder."})
                    continue
                else:
                    continue
                issues.append({"library": library, "title": title, "detail": detail,
                               "hint": "Run a scan so tracking catches up with the folder."})
    for key, entry in state.get("arr_sync_pending", {}).items():
        if not isinstance(key, str):
            continue
        try:
            library, title = split_media_key(key)
        except ValueError:
            continue
        if library not in enabled:
            continue
        stage = entry.get("stage", "unknown") if isinstance(entry, dict) else "unknown"
        issues.append({"library": library, "title": title,
                       "detail": f"Radarr/Sonarr sync pending for {stage}",
                       "hint": "Check that Radarr/Sonarr is reachable, then run a scan."})
    return sorted(issues, key=lambda item: (item["library"], item["title"].casefold(), item["detail"]))


class _Timings:
    """Record how long each part of a page took, for the Server-Timing header and the log."""
    def __init__(self):
        self.marks = []
        self.last = time.perf_counter()

    def mark(self, name):
        now = time.perf_counter()
        self.marks.append((name, (now - self.last) * 1000))
        self.last = now

    def header(self):
        total = sum(duration for _, duration in self.marks)
        return ", ".join([f"{name};dur={duration:.0f}" for name, duration in self.marks] + [f"total;dur={total:.0f}"])


def jellyfin_held_titles(history, limit=20):
    """Titles the most recent scan held because Jellyfin could not confirm their protection."""
    latest = history[0] if history and isinstance(history[0], dict) else {}
    held = []
    for row in latest.get("json_decisions") or ():
        if isinstance(row, dict) and row.get("reason") == "jellyfin_unavailable":
            try:
                held.append(split_media_key(row.get("media_key")))
            except (ValueError, TypeError, AttributeError):
                continue
    return held[:limit]


@app.get('/title')
def title_page():
    """Why one title is where it is, from saved tracking and scan history. Read-only."""
    from app import protected_titles
    from app.title_lookup import find_titles, decision_history
    library, title = request.args.get('library', ''), request.args.get('title', '')
    if library not in _known_library_names() or not title or len(title) > 255:
        return Response('Unknown title.', 404)
    item, rows, error = None, [], None
    try:
        try:
            protected = protected_titles.protected_pairs()
        except protected_titles.ProtectionUnavailable:
            protected = None
        settings, now, state, _run, history = _saved_observations()
        found = find_titles(state=state, history=history, settings=settings, now=now,
                            title=title, library=library, protected=protected)['items']
        item = found[0] if found else None
        rows = decision_history(history, library, title)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        error = 'Saved tracking could not be read, so nothing is shown.'
    csrf = session.setdefault('upcoming_csrf', secrets.token_urlsafe(32)) if admin_authorized() else None
    return render_template('title.html', library=library, title=title, item=item, decisions=rows,
                           error=error, csrf=csrf), (503 if error else 200), {'Cache-Control': 'no-store'}


def explain_untracked(issues, history):
    """Replace the general advice on untracked folders with what the latest scan recorded."""
    from app.cleanup_review import NEXT_STEPS
    from app.scan_details import REASONS
    latest = history[0] if history and isinstance(history[0], dict) else {}
    reasons = {}
    for row in latest.get("json_decisions") or ():
        if isinstance(row, dict):
            try:
                reasons[split_media_key(row.get("media_key"))] = row.get("reason")
            except (ValueError, TypeError, AttributeError):
                continue
    for issue in issues:
        code = reasons.get((issue["library"], issue["title"])) if issue.get("untracked") else None
        if code in REASONS:
            issue["hint"] = " ".join(filter(None, ("Last scan: " + REASONS[code], NEXT_STEPS.get(code))))
    return issues


@app.get("/")
def dashboard(initial_workspace="Overview"):
    timings = _Timings()
    from app.tv_season_holding import holding_seasons
    from app.media_libraries import configured_media_libraries, is_tv_library

    actions = load_actions()
    state_error = None
    try:
        state = load_state()
    except RuntimeError as exc:
        state = {}
        state_error = str(exc)
    timings.mark('state')
    config = load_config()
    stages, inventory_warnings = filesystem_stages(state, config)
    timings.mark('inventory')
    health_issues = collection_health(state, stages, inventory_warnings, config)
    timings.mark('health')
    library_definitions = configured_media_libraries({**os.environ, **config}, allow_none=True)
    enabled_libraries = [definition.name for definition in library_definitions]
    clock_coverage=summarize_dashboard_clocks(state,stages,inventory_warnings,libraries=enabled_libraries,
        tracking_available=state_error is None)
    timings.mark('clocks')
    stages, hidden_metadata_folders = visible_library_stages(stages, config)
    timings.mark('metadata_check')
    def setting_days(key, fallback):
        try:
            value=int(config.get(key, os.environ.get(key, str(fallback))))
            minimum=1 if key in ('HOLDING_DAYS','REMOVAL_DAYS') else 0
            return value if minimum <= value <= 100000 else None
        except (ValueError, TypeError):
            return None

    removal_days=setting_days('REMOVAL_DAYS',7)
    deadlines = {"Waiting": {
        definition.name: setting_days(
            "TV_WAIT_DAYS" if is_tv_library(definition.name, definition.media_type) else "MOVIE_WAIT_DAYS",
            60 if is_tv_library(definition.name, definition.media_type) else 30)
        for definition in library_definitions
    }, "Holding": {
        definition.name: setting_days("HOLDING_DAYS", 7)
        for definition in library_definitions
    }, "Removal": {
        definition.name: removal_days
        for definition in library_definitions
    }}
    stage_explanations = {
        "Waiting": "Tracked in the incoming library. Playback, favorites, and protection rules can change what happens next.",
        "Holding": "In the holding period before removal. Jellyfin signals and safety rules may prevent the next move.",
        "Removal": "In the final removal stage. Deletion requires a fresh audit and must pass all deletion safeguards.",
        "Keep": "Tracked in the Keep library. TV season pruning, if enabled, has separate safeguards."
    }
    live_signals = _dashboard_signals(config)
    timings.mark('jellyfin_signals')
    favorites_trigger_keep = str(config.get("FAVORITES_TRIGGER_KEEP", os.environ.get("FAVORITES_TRIGGER_KEEP", "true"))).lower() == "true"
    deletion_enabled = str(config.get("ALLOW_PERMANENT_DELETE", os.environ.get("ALLOW_PERMANENT_DELETE", "false"))).lower() == "true"
    preview = []
    for stage, items in stages.items():
        for item in items:
            item["reason"] = stage_explanations[stage]
            item.update(lifecycle_clock(item['since'],limit=deadlines.get(stage,{}).get(item['library'])))
            if stage=='Removal':item['days_left']=item['deadline_days']
            sig = live_signals.get(item["library"], {}).get(item["title"].casefold()) if live_signals is not None else None
            item["jellyfin_signals"] = sig
            limit=deadlines.get(stage,{}).get(item['library'])
            if stage!='Keep' and limit is None:
                decision,explanation='unknown','Lifecycle duration unavailable; review saved settings.'
            else:
                decision, explanation = decide(stage, item["elapsed_days"],limit or 0,sig,favorites_trigger_keep)
            if stage == "Removal" and (sig is None or sig.get("protected") or sig.get("keep") or (favorites_trigger_keep and sig.get("favorite"))):
                decision, explanation = "blocked", "Deletion blocked: Jellyfin status unknown or title protected. Manual rescue may be needed."
            if stage == "Removal" and not deletion_enabled:
                decision, explanation = "blocked", "Permanent deletion is disabled by the master safety switch."
            item["decision"] = decision
            item["decision_reason"] = explanation
            if item["due"] and decision not in ("blocked", "unknown", "keep", "rescue") and (stage != "Removal" or sig is not None):
                action = {"Waiting": "Review for move to Holding",
                          "Holding": "Review for move to Removal",
                          "Removal": "Review for permanent deletion"}.get(stage)
                if action:
                    preview.append({"title": item["title"], "library": item["library"],
                                    "stage": stage, "action": action})
    preview.sort(key=lambda item: (item["library"], item["stage"], item["title"].casefold()))
    display_zone=config.get('DAILY_RUN_TIMEZONE') or os.environ.get('DAILY_RUN_TIMEZONE') or os.environ.get('TZ')
    tv_library = next((definition for definition in library_definitions if definition.is_tv), None)
    season_holding = holding_seasons(
        state,
        holding_days=deadlines["Holding"].get(tv_library.name, 0) if tv_library else 0,
        display_zone=display_zone,
    )
    try:
        from app.tv_season_holding import untracked_folders
        from app.tv_season_review import season_holding_root
        untracked = untracked_folders(season_holding_root({**os.environ, **config}), state) if tv_library else None
    except (OSError, ValueError, RuntimeError):
        untracked = {'rows': [], 'incomplete': True}
    timings.mark('decisions')
    run = selected_run_snapshot(snapshot)
    history = selected_run_history(read_history, 100)
    timings.mark('history')
    from app.tv_season_holding import last_season_check
    season_check = last_season_check(history, display_zone=display_zone)
    from app.tv_season_holding import show_season_status
    season_status = show_season_status(season_holding.get('rows', []) if season_holding else [], season_check)
    registered_libraries = bool(str({**os.environ, **config}.get("MEDIA_LIBRARIES", "")).strip())
    dashboard_libraries = ([(definition.name, definition.name) for definition in library_definitions]
                           if registered_libraries else [("Movies", "Movies"), ("TV", "TV Shows")])
    future_dated = []
    if initial_workspace == 'Review' and admin_authorized():
        from app.future_files import future_dated_titles
        future_dated = future_dated_titles(history, {**os.environ, **config})
        timings.mark('future_files')
    explain_untracked(health_issues, history)
    if admin_authorized():  # Findings name container paths.
        from app.folder_access import unwritable_folders
        health_issues = unwritable_folders({**os.environ, **config}) + health_issues
    from app.status_banner import status_banner
    blocked_reason = None
    if run.get('execution_blocked') and run.get('worker_mode') == 'json_serialized':
        from app.json_worker_service import SERVICE
        blocked_reason = SERVICE.blocked_reason()
    banner = status_banner(run=run, settings={**os.environ, **config}, state_error=state_error,
                           blocked_reason=blocked_reason, findings=len(health_issues), admin=admin_authorized())
    page = render_template("dashboard.html", banner=banner, future_dated=future_dated, jellyfin_held=jellyfin_held_titles(history), signals_age=_signals_age_seconds(), dashboard_libraries=dashboard_libraries, scan_view=build_scan_view(run, history, timezone_name=display_zone), initial_workspace=initial_workspace, hidden_metadata_folders=hidden_metadata_folders, overview=dashboard_overview(stages, clock_coverage, libraries=enabled_libraries, tracking_available=state_error is None, limit=3), dashboard_timezone=display_zone, clock_coverage=clock_coverage, actions=actions, state=state, state_error=state_error, stages=stages, inventory_warnings=inventory_warnings, health_issues=health_issues, run=run, history=history,
                           preview=preview, season_holding=season_holding, season_check=season_check, season_status=season_status, untracked_seasons=untracked, keep_csrf=(session.setdefault('upcoming_csrf', secrets.token_urlsafe(32)) if admin_authorized() else None), dry_run=load_config().get("DRY_RUN", os.environ.get("DRY_RUN", "true")).lower() == "true")
    timings.mark('render')
    app.logger.info('Dashboard timing: %s', timings.header())
    if not isinstance(page, str):
        return page
    response = make_response(page)
    response.headers['Server-Timing'] = timings.header()
    return response


@app.get("/review")
def dashboard_review():
    """Separate read-only diagnostics page using the same dashboard capture path."""
    return dashboard(initial_workspace="Review")


# Cache Jellyfin's folder-to-image mapping to avoid a library scan per poster.
_POSTER_INDEX = {}
_POSTER_LOCK = threading.Lock()
_POSTER_TTL = 300


def _poster_headers(token):
    """Use the same Jellyfin authorization headers as connection_tests."""
    return {"X-Emby-Token": token, "Authorization": f'MediaBrowser Token="{token}"'}


def _poster_folder(item, media_type):
    path = (item.get("Path") or "").replace("\\", "/").rstrip("/")
    if not path:
        return ""
    if media_type == "Movie":
        return posixpath.basename(posixpath.dirname(path)).casefold()
    return posixpath.basename(path).casefold()


def _poster_index(base, token, media_type):
    """Match tracked folder names to Jellyfin IDs, like the auditor does."""
    key = (base, token, media_type)
    with _POSTER_LOCK:
        cached = _POSTER_INDEX.get(key)
        if cached and time.monotonic() - cached[0] < _POSTER_TTL:
            return cached[1]
    headers = _poster_headers(token)
    # Jellyfin API keys can enumerate users; use the same per-user items
    # endpoint as collection_auditor.get_signals().
    users_response = requests.get(base + "/Users", headers=headers, timeout=(3, 10),
                                  allow_redirects=False)
    users_response.raise_for_status()
    users = users_response.json()
    if not isinstance(users, list) or not users:
        return {}
    index = {}
    for user in users:
        user_id = user.get("Id")
        if not user_id:
            continue
        response = requests.get(base + "/Users/" + user_id + "/Items",
                                params={"Recursive": "true", "IncludeItemTypes": media_type,
                                        "Fields": "Path", "EnableImages": "true",
                                        "CollapseBoxSetItems": "false"},
                                headers=headers, timeout=(3, 15), allow_redirects=False)
        response.raise_for_status()
        for item in response.json().get("Items", []):
            if item.get("Type") != media_type or not item.get("Id"):
                continue
            # Do not require ImageTags here: some Jellyfin responses omit them.
            folder = _poster_folder(item, media_type)
            if folder:
                index.setdefault(folder, item["Id"])
            name = (item.get("Name") or "").strip().casefold()
            if name:
                index.setdefault("name:" + name, item["Id"])
    with _POSTER_LOCK:
        _POSTER_INDEX[key] = (time.monotonic(), index)
    return index


@app.template_filter('observation_datetime')
def format_observation_datetime(value,timezone_name=None):
    return observation_datetime(value,timezone_name)


@app.template_filter("friendly_date")
def friendly_date(value):
    """Show readable dates while preserving unexpected legacy values."""
    if not value:
        return "Unknown"
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).strftime("%b %d, %Y")
    except (ValueError, TypeError, OverflowError):
        return str(value)


def _known_library_names():
    """Library names the API and review pages accept.

    Without a saved registry this stays the legacy Movies/TV pair, whether or
    not each is enabled, so existing filters and clients keep working.
    """
    settings = {**os.environ, **load_config()}
    if not str(settings.get("MEDIA_LIBRARIES", "")).strip():
        return ["Movies", "TV"]
    try:
        return [definition.name for definition in configured_media_libraries(settings)]
    except ValueError:
        return []


@app.context_processor
def library_template_helpers():
    # Callables, so pages that do not use them never read the saved settings.
    return {"known_libraries": _known_library_names}


def _jellyfin_type_for(library, settings=None):
    """Jellyfin item type for a configured library name, or None if it is not configured."""
    try:
        definition = media_library_for(settings if settings is not None else {**os.environ, **load_config()}, library)
    except ValueError:
        return None
    return "Series" if definition.is_tv else "Movie"


def _jellyfin_item_id(title, library):
    media_type = _jellyfin_type_for(library)
    if not title or len(title) > 250 or media_type is None:
        return None, None
    config = load_config()
    base = config.get("JELLYFIN_HOST_URL", os.environ.get("JELLYFIN_HOST_URL", "")).rstrip("/")
    token = config.get("JELLYFIN_API_TOKEN", os.environ.get("JELLYFIN_API_TOKEN", "")).strip()
    if not base.startswith(("http://", "https://")) or not token:
        return None, None
    index = _poster_index(base, token, media_type)
    normalized = title.casefold()
    display_name = re.sub(r"\s*\(\d{4}\)\s*$", "", title).strip().casefold()
    item_id = (index.get(normalized) or index.get("name:" + normalized)
               or index.get("name:" + display_name))
    return base, item_id


@app.get("/api/jellyfin-link")
def jellyfin_link():
    """Open an existing Jellyfin item without leaking API credentials."""
    title = request.args.get("title", "").strip()
    library = request.args.get("library", "")
    if not title or len(title) > 250 or _jellyfin_type_for(library) is None:
        return Response(status=400)
    try:
        base, item_id = _jellyfin_item_id(title, library)
        if not item_id:
            return Response("Title not found in Jellyfin.", status=404)
        return redirect(base + "/web/index.html#!/details?id=" + quote(item_id, safe=""), code=302)
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
        app.logger.warning("Jellyfin link lookup failed for %s", library, exc_info=True)
        return Response("Unable to find title in Jellyfin.", status=404)


@app.get("/api/poster")
def poster():
    """Serve matching Jellyfin artwork without exposing API credentials."""
    title = request.args.get("title", "").strip()
    library = request.args.get("library", "")
    media_type = _jellyfin_type_for(library)
    if not title or len(title) > 250 or media_type is None:
        return Response(status=400)
    config = load_config()
    base = config.get("JELLYFIN_HOST_URL", os.environ.get("JELLYFIN_HOST_URL", "")).rstrip("/")
    token = config.get("JELLYFIN_API_TOKEN", os.environ.get("JELLYFIN_API_TOKEN", "")).strip()
    if not base.startswith(("http://", "https://")) or not token:
        return Response(status=404)
    try:
        index = _poster_index(base, token, media_type)
        normalized = title.casefold()
        # Match the folder first. Only use the display title as a fallback.
        display_name = re.sub(r"\s*\(\d{4}\)\s*$", "", title).strip().casefold()
        item_id = (index.get(normalized) or index.get("name:" + normalized)
                   or index.get("name:" + display_name))
        if not item_id:
            return Response(status=404)
        image = requests.get(base + "/Items/" + item_id + "/Images/Primary",
                             params={"maxWidth": 200, "quality": 75},
                             headers=_poster_headers(token), timeout=(3, 8),
                             allow_redirects=False)
        if image.status_code != 200 or not image.headers.get("Content-Type", "").lower().startswith("image/"):
            return Response(status=404)
        return Response(image.content, mimetype=image.headers["Content-Type"],
                        headers={"Cache-Control": "private, max-age=3600"})
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
        app.logger.warning("Jellyfin poster lookup failed for %s", library, exc_info=True)
        return Response(status=404)


@app.get("/settings/export-safe")
def export_safe_settings():
    """Download only approved non-secret settings, never the full configuration."""
    if not getattr(g, "user", None) or not g.user["admin"]:
        return Response("Administrator access required.", 403)
    response = Response(json.dumps({
        "note": "Shareable settings snapshot; credentials, URLs and filesystem paths excluded.",
        "settings": redacted_config(load_config()),
    }, indent=2), mimetype="application/json")
    response.headers["Content-Disposition"] = 'attachment; filename="auditor_settings_safe.json"'
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/logs/diagnostics")
def export_diagnostics():
    """Download a size-limited diagnostic ZIP without tokens or private settings."""
    if not getattr(g, "user", None) or not g.user["admin"]:
        return Response("Administrator access required.", 403)

    # Leave raw settings, state, cookies, and container variables out of the export.
    # Folder names in activity logs can still be personal; share the ZIP selectively.
    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "log_format": "JSON Lines (one action per line)",
        "included": ["recent activity log", "non-secret safety configuration"],
        "excluded": ["API keys", "passwords", "tokens", "state file", "environment variables"],
    }
    config = load_config()
    safe_keys = ("DRY_RUN", "ALLOW_PERMANENT_DELETE", "ALLOW_FILESYSTEM_DELETE",
                 "ENABLE_SEASON_PRUNING", "ALLOW_TV_SEASON_DELETE", "MAX_ACTIONS_PER_RUN", "ENABLE_MOVIES", "ENABLE_TV")
    report["safety_settings"] = {
        key: config.get(key, os.environ.get(key, DEFAULTS.get(key, "unset")))
        for key in safe_keys
    }
    try:
        # Only export the last 2 MiB of activity to avoid excessive memory use.
        path = Path(ACTION_LOG_FILE)
        raw = b""
        if os.environ.get('AUDITOR_WORKER_MODE') != 'json_serialized' and path.is_file():
            with path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                length = handle.tell()
                handle.seek(max(0, length - 2 * 1024 * 1024))
                raw = handle.read()
            if length > 2 * 1024 * 1024:
                raw = raw.partition(b"\\n")[2]  # omit truncated first record
        if os.environ.get('AUDITOR_WORKER_MODE') == 'json_serialized':
            from app.json_activity import export_activity
            raw=export_activity(read_history(100))
            report['log_format']='JSON Lines (recorded scan and title observations)'
            report['activity_source']='persistent_json_scan_history'
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("diagnostics.json", json.dumps(report, indent=2))
            archive.writestr("recent_actions.jsonl", raw)
        buffer.seek(0)
        return send_file(buffer, mimetype="application/zip", as_attachment=True,
                         download_name="auditor_diagnostics.zip", max_age=0)
    except OSError:
        return Response("Diagnostic export unavailable.", 503)


@app.get("/logs/export")
def export_logs():
    """Download saved activity records only. Do not accept arbitrary server paths."""
    if not getattr(g, "user", None) or not g.user["admin"]:
        return Response("Administrator access required.", 403)
    if os.environ.get('AUDITOR_WORKER_MODE') == 'json_serialized':
        from app.json_activity import export_activity
        response=Response(export_activity(read_history(100)),mimetype='application/x-ndjson')
        response.headers['Content-Disposition']='attachment; filename="auditor_actions.jsonl"'
        response.headers['Cache-Control']='no-store'
        return response
    path = Path(ACTION_LOG_FILE)
    try:
        if not path.is_file():
            return Response("No persisted action log available.", 404)
        return send_file(path, mimetype="application/x-ndjson", as_attachment=True,
                         download_name="auditor_actions.jsonl", max_age=0)
    except OSError:
        return Response("Action log unavailable.", 503)


@app.get("/logs")
def logs():
    return render_template("logs.html", actions=load_actions(1000))


def admin_authorized():
    return bool(getattr(g, "user", None) and g.user["admin"])


try:
    from app.arr_import_web import create_blueprint as _create_arr_import_blueprint
except ModuleNotFoundError as error:
    if error.name not in ('app', 'app.arr_import_web'):
        raise
else:
    app.register_blueprint(_create_arr_import_blueprint(is_admin=admin_authorized))


from app.forget_missing_web import create_blueprint as _create_forget_missing_blueprint
app.register_blueprint(_create_forget_missing_blueprint(is_admin=admin_authorized))
from app.review_fixes_web import create_blueprint as _create_review_fixes_blueprint
app.register_blueprint(_create_review_fixes_blueprint(is_admin=admin_authorized))
from app.upcoming_web import create_blueprint as _create_upcoming_blueprint
app.register_blueprint(_create_upcoming_blueprint(is_admin=admin_authorized,
                                                  observations=lambda: _saved_observations()))

def _read_saved_state():
    return read_json_dashboard_snapshot(STATE_FILE, require_existing=True).state

if not read_only_service_enabled():
    from app.action_api import create_blueprint as _create_action_api_blueprint
    from app.action_requests_web import create_blueprint as _create_action_requests_blueprint
    app.register_blueprint(_create_action_api_blueprint(read_state=_read_saved_state))
    app.register_blueprint(_create_action_requests_blueprint(
        is_admin=admin_authorized, current_name=lambda: g.user['name'], read_state=_read_saved_state))

from app.backup_web import create_blueprint as _create_backup_blueprint

def _backup_paths():
    from config_store import CONFIG_FILE
    return STATE_FILE,CONFIG_FILE

def _backup_display_time(value):
    config=load_config()
    return observation_datetime(value,config.get('DAILY_RUN_TIMEZONE') or os.environ.get('TZ'))

app.register_blueprint(_create_backup_blueprint(is_admin=admin_authorized,paths=_backup_paths,display_time=_backup_display_time))


if os.environ.get('AUDITOR_WORKER_MODE') == 'json_serialized':
    from app.json_recovery_web import create_blueprint as create_json_recovery_blueprint
    app.register_blueprint(create_json_recovery_blueprint(admin_authorized))


@app.route('/settings',methods=['GET','POST'])
def settings():
    if not admin_authorized():
        return Response('Administrator access required.',403)
    from app.json_worker_service import read_saved_settings
    from app.json_worker_cycle import validate_policy
    from config_store import initial_environment
    saved=load_config(); error=None
    if request.method=='POST':
        origin=request.headers.get('Origin') or request.headers.get('Referer')
        if not origin or urlsplit(origin).netloc!=request.host: return Response('Invalid request origin',403)
        updated=dict(saved)
        try:
            for key in KEYS:
                if key not in request.form: continue
                raw=request.form.get(key,'').strip()
                if key in SECRETS and not raw:
                    if key not in updated and initial_environment().get(key):
                        updated[key]=validate(key,initial_environment()[key])
                    continue
                if not raw and key not in BOOLS: updated.pop(key,None)
                else: updated[key]=validate(key,raw)
            from app.deletion_policy import CONSENT_KEY,CONSENT_VERSION
            if updated.get('ALLOW_PERMANENT_DELETE',initial_environment().get('ALLOW_PERMANENT_DELETE','false'))=='true':
                if request.form.get('acknowledge_removal_deletion')!='yes':
                    raise ValueError('Acknowledge the Removal deletion warning to apply settings with deletion enabled.')
                updated[CONSENT_KEY]=CONSENT_VERSION
            else: updated[CONSENT_KEY]=None
            from app.orphan_cleanup import CONSENT_KEY as ORPHAN_CONSENT, CONSENT_VERSION as ORPHAN_VERSION
            if updated.get('ORPHAN_CLEANUP_ENABLED','false')=='true':
                if request.form.get('acknowledge_orphan_quarantine')!='yes':
                    raise ValueError('Acknowledge the orphan metadata quarantine warning to enable cleanup.')
                updated[ORPHAN_CONSENT]=ORPHAN_VERSION
            else: updated[ORPHAN_CONSENT]=None
            from app.tv_season_deletion_policy import FLAG, CONSENT_KEY as SEASON_CONSENT, CONSENT_VERSION as SEASON_VERSION
            if updated.get(FLAG, 'false') == 'true':
                if request.form.get('acknowledge_season_deletion') != 'yes':
                    raise ValueError('Acknowledge the season deletion warning before enabling it.')
                updated[SEASON_CONSENT] = SEASON_VERSION
            else:
                updated[SEASON_CONSENT] = None
            if request.form.get('disable_integration_api')=='yes': updated['INTEGRATION_API_TOKEN']=updated['ACTION_API_TOKEN']=''
            if updated.get('ACTION_API_TOKEN') and updated.get('ACTION_API_TOKEN')==updated.get('INTEGRATION_API_TOKEN'):
                raise ValueError('The action token must differ from the read-only token.')
            validate_policy({**DEFAULTS,**initial_environment(),**updated})
            if request.form.get('settings_action')!='apply':
                raise ValueError('Use Apply Requested Settings to apply your changes.')
            retained=read_saved_settings()
            updated={**{key:value for key,value in retained.items() if key not in KEYS},**updated}
            save_config(updated)
            return redirect(url_for('settings',saved='1'))
        except (ValueError,OSError) as exc: error=str(exc)
    try: read_saved_settings()
    except ValueError as exc: error=error or str(exc)
    baseline=initial_environment()
    values={key:saved.get(key,baseline.get(key,DEFAULTS.get(key,''))) for key in KEYS}
    sources={key:('Web override' if key in saved else 'Legacy container value' if key in baseline else 'Default') for key in KEYS}
    for key in SECRETS: values[key]=''
    groups={name:[key for key in keys if key!='RUN_INTERVAL_HOURS'] for name,keys in FIELDS.items()}
    groups['Account']=[]
    from app.deletion_policy import WARNING
    from app.orphan_cleanup import WARNING as ORPHAN_WARNING
    from app.tv_season_deletion_policy import WARNING as SEASON_WARNING
    return render_template('settings.html',season_deletion_warning=SEASON_WARNING,deletion_warning=WARNING,orphan_warning=ORPHAN_WARNING,groups=groups,values=values,secrets=SECRETS,bools=BOOLS,sources=sources,
        help_text=FIELD_HELP,error=error,success=request.args.get('saved')=='1',json_mode=True,
        preview_mode=False,live_mode=False,requested=False,unchanged=False,pending_settings={'status':'none'},
        settings_application={'status':'none'},locked_settings=(),settings_applied=False,
        settings_restored=False,settings_apply_error=False,settings_apply_busy=False)


@app.post("/api/test-connection/<service>")
def test_connection(service):
    if not admin_authorized():
        return {"ok": False, "message": "Authentication required."}, 401
    origin = request.headers.get("Origin") or request.headers.get("Referer")
    if not origin or urlsplit(origin).netloc != request.host:
        return {"ok": False, "message": "Invalid request origin."}, 403
    if service not in SERVICES:
        return {"ok": False, "message": "Unknown service."}, 404
    return check_connection(service)








@app.post('/api/test-notification/<kind>')
def test_notification(kind):
    if not admin_authorized():
        return {'ok': False, 'message': 'Administrator access required.'}, 403
    try:
        origin = urlsplit(request.headers.get('Origin', ''))
        same_origin = origin.scheme in ('http', 'https') and origin.netloc == request.host
    except ValueError:
        same_origin = False
    if not same_origin or request.headers.get('X-Auditor-Action') != 'test-notification':
        return {'ok': False, 'message': 'Invalid test request.'}, 403
    if kind not in ('discord', 'ntfy', 'webhook', 'family'):
        return {'ok': False, 'message': 'Unknown notification service.'}, 404
    from app.json_worker_service import settings_snapshot
    from app.operational_notifications import test_destination

    try:
        saved = settings_snapshot()
    except ValueError:
        return {'ok': False, 'message': 'Saved settings require review before testing.'}, 409
    if kind == 'family':
        from app.json_worker_service import schedule_now
        from app.leaving_soon_message import send
        try: outcome = send(saved, now=schedule_now(saved), test=True)
        except Exception: outcome = 'failed'
        ok, message = outcome == 'sent', {
            'sent': 'Discord accepted the test list. Check the family channel.',
            'no_destination': 'Save a Family Discord Webhook before testing.',
        }.get(outcome, 'Delivery could not be confirmed. Check the saved webhook.')
    else:
        ok, message = test_destination(saved, kind)
    return {'ok': ok, 'message': message}, 200, {'Cache-Control': 'no-store'}


@app.get('/api/family-message-preview')
def family_message_preview():
    """What the weekly family message would say right now. Admin-only and read-only; sends nothing."""
    if not admin_authorized():
        return {'ok': False, 'message': 'Administrator access required.'}, 403
    from app.json_worker_service import schedule_now, settings_snapshot
    from app.leaving_soon_message import preview
    try:
        saved = settings_snapshot()
        text = preview(saved, now=schedule_now(saved))
    except Exception:
        return {'ok': False, 'message': 'The preview could not be built. Saved tracking or settings need review.'}, 409, \
            {'Cache-Control': 'no-store'}
    return {'ok': True, 'text': text or 'Nothing is leaving right now, so no message would be sent.'}, 200, \
        {'Cache-Control': 'no-store'}


@app.get('/api/run-status')
def run_button_status():
    if not admin_authorized(): return {'ok':False},401
    report=selected_run_snapshot(snapshot)
    result={'ok':True,'running':report.get('running') is True,'queued':report.get('queued') is True,
        'blocked':report.get('execution_blocked') is True}
    if result['running'] and os.environ.get('AUDITOR_WORKER_MODE')=='json_serialized':
        from app.json_worker_service import SERVICE
        result['progress']=SERVICE.progress_report()
    return result,200,{'Cache-Control':'no-store'}


@app.post("/api/run-now")
def run_now():
    if not admin_authorized():
        return {"ok": False, "message": "Authentication required."}, 401
    origin = request.headers.get("Origin") or request.headers.get("Referer")
    if not origin or urlsplit(origin).netloc != request.host:
        return {"ok": False, "message": "Invalid request origin."}, 403
    if os.environ.get('AUDITOR_WORKER_MODE') == 'json_serialized':
        from app.json_worker_service import SERVICE
        from app.json_readonly_scan import _bool
        try: live=not _bool(SERVICE.load_settings(),'DRY_RUN','true')
        except Exception: return {'ok':False,'message':'Settings require review.'},409
        if live and request.get_json(silent=True) != {'run_live_scan':True}:
            return {'ok':False,'message':'Confirm this live scan before queuing it.'},409
        result=SERVICE.request(expected_dry_run=not live)
        if result['status']=='queued':
            return {'ok':True,'message':'Scan queued. Active settings are captured when it starts.'},202
        if result['status']=='settings_changed':
            return {'ok':False,'message':'Settings changed during this request. Review them and request a fresh scan.'},409
        if result['status']=='cooldown':
            return {'ok':False,'message':'Live scans must start at least 15 minutes apart.',
                'next_allowed_at':result['next_allowed_at']},429,{'Retry-After':str(result['retry_after_seconds'])}
        return {'ok':False,'message':'A scan is active or the retained operation needs review.'},409
    return {'ok':False,'message':'Serialized worker configuration is required.'},409


@app.post("/api/rescue")
def rescue():
    if os.environ.get('AUDITOR_WORKER_MODE') == 'json_serialized':
        return {'ok':False,'message':'Use reviewed operation recovery; legacy rescue is unavailable in this worker.'},409
    if not admin_authorized():
        return {"ok": False, "message": "Sign in through Settings first."}, 401
    origin = request.headers.get("Origin") or request.headers.get("Referer")
    if not origin or urlsplit(origin).netloc != request.host:
        return {"ok": False, "message": "Invalid request origin."}, 403
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return {"ok": False, "message": "Invalid request."}, 400
    ok, message, status = rescue_title(data.get("library"), data.get("title"), data.get("destination"))
    return {"ok": ok, "message": message}, status


@app.get('/metrics')
def metrics():
    """Prometheus metrics from saved files. Requires the read-only integration token."""
    from app.metrics import render
    try:
        _settings, _now, state, run, history = _saved_observations()
        body = render(state=state, history=history, run=run, libraries=_known_library_names(),
                      revision=(_build_info() or {}).get('revision'))
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        return Response('Saved tracking could not be read.\n', 503, mimetype='text/plain')
    return Response(body, content_type='text/plain; version=0.0.4; charset=utf-8',
                    headers={'Cache-Control': 'no-store'})


@app.get("/health")
def health():
    return {"status": "ok"}




@app.get('/scan-results')
def scan_results():
    """Browse history after sign-in without starting a scan or contacting services."""
    from app.scan_results import browse
    from app.scan_details import OUTCOMES
    allowed={'attempt','q','library','outcome','page'}
    if any(key not in allowed or len(request.args.getlist(key))!=1 for key in request.args):
        return Response('Invalid result filters.',400)
    records=[row for row in read_history(100) if isinstance(row,dict)
             and row.get('worker_mode')=='json_serialized' and isinstance(row.get('id'),str)
             and re.fullmatch('[0-9a-f]{32}',row['id'])]
    selected=request.args.get('attempt',records[0]['id'] if records else '')
    if selected and not re.fullmatch('[0-9a-f]{32}',selected):
        return Response('Invalid attempt.',400)
    record=next((row for row in records if row['id']==selected),None)
    if selected and record is None:return Response('Recorded attempt not found.',404)
    try:
        page_text=request.args.get('page','1')
        if not re.fullmatch('[1-9][0-9]{0,3}',page_text):raise ValueError()
        result=browse(record or {},query=request.args.get('q',''),library=request.args.get('library','all'),
                      outcome=request.args.get('outcome','all'),page=int(page_text),libraries=_known_library_names())
    except ValueError:return Response('Recorded results or filters are invalid.',400)
    def page_url(page):
        return url_for('scan_results',attempt=selected,q=result['query'],library=result['library'],outcome=result['outcome'],page=page)
    config=load_config()
    zone=config.get('DAILY_RUN_TIMEZONE') or os.environ.get('DAILY_RUN_TIMEZONE') or os.environ.get('TZ')
    attempts=[dict(id=row['id'], started=observation_datetime(row.get('started_at'),zone) or 'Time not recorded',
                   mode='Preview' if row.get('dry_run') is True else 'Live' if row.get('dry_run') is False else 'Mode unknown',
                   result=row.get('result') if row.get('result') in ('completed','failed','stopped') else 'Outcome unknown')
              for row in records]
    response=Response(render_template('scan_results.html',result=result,records=attempts,selected=selected,
                                     outcomes=OUTCOMES,page_url=page_url))
    response.headers['Cache-Control']='no-store'
    return response


@app.get('/cleanup-review')
def cleanup_review():
    """Show saved results to administrators without scanning folders or calling Arr."""
    from app.cleanup_review import review
    allowed={'view','q','library','page'}
    if any(key not in allowed or len(request.args.getlist(key))!=1 for key in request.args):
        return Response('Invalid review filters.',400)
    try:
        page_text=request.args.get('page','1')
        if not re.fullmatch('[1-9][0-9]{0,3}',page_text):raise ValueError()
        args=dict(view=request.args.get('view','observing'),query=request.args.get('q',''),
                  library=request.args.get('library','all'),page=int(page_text))
        # Reject invalid filters even if stored state is unavailable.
        review({},[],libraries=_known_library_names(),**args)
    except ValueError:return Response('Invalid review filters.',400)
    config=load_config()
    result=None;unavailable=False
    try:result=review(load_state(),read_history(100),libraries=_known_library_names(),**args)
    except Exception:unavailable=True
    zone=config.get('DAILY_RUN_TIMEZONE') or os.environ.get('DAILY_RUN_TIMEZONE') or os.environ.get('TZ')
    def page_url(page):
        return url_for('cleanup_review',view=args['view'],q=args['query'],library=args['library'],page=page)
    response=Response(render_template('cleanup_review.html',result=result,unavailable=unavailable,
        enabled=config.get('ORPHAN_CLEANUP_ENABLED','false')=='true',page_url=page_url,
        display_time=lambda value:observation_datetime(value,zone)),status=503 if unavailable else 200)
    response.headers['Cache-Control']='no-store'
    return response


@app.get('/tracking-review')
def tracking_review():
    """Read local directories and saved records only; never change clocks or Arr."""
    from app.tracking_review import review,LABELS
    allowed={'kind','q','library','page'}
    if any(key not in allowed or len(request.args.getlist(key))!=1 for key in request.args):
        return Response('Invalid tracking review filters.',400)
    try:
        page_text=request.args.get('page','1')
        if not re.fullmatch('[1-9][0-9]{0,5}',page_text):raise ValueError()
        args=dict(kind=request.args.get('kind','all'),query=request.args.get('q',''),
                  library=request.args.get('library','all'),page=int(page_text))
        review({}, {}, [], [], libraries=_known_library_names(), **args)
    except ValueError:return Response('Invalid tracking review filters.',400)
    result=None;unavailable=False;config={}
    try:
        config=load_config();state=load_state()
        libraries=[definition.name for definition in configured_media_libraries({**os.environ,**config},allow_none=True)]
        stages,warnings=filesystem_stages(state,config,max_entries=10000)
        result=review(state,stages,warnings,read_history(100),libraries=libraries,**args)
        repeated,repeated_warnings=filesystem_stages(state,config,max_entries=10000)
        if (load_state()!=state or load_config()!=config or repeated!=stages or repeated_warnings!=warnings):
            raise RuntimeError('Source changed during comparison')
    except Exception:unavailable=True
    def page_url(page):
        return url_for('tracking_review',kind=args['kind'],q=args['query'],library=args['library'],page=page)
    return Response(render_template('tracking_review.html',result=result,unavailable=unavailable,
        labels=LABELS,page_url=page_url,
        display_time=lambda value:observation_datetime(value,config.get('DAILY_RUN_TIMEZONE') or os.environ.get('TZ'))),status=503 if unavailable else 200),{'Cache-Control':'no-store'}


@app.route('/tracking-review/tv-seasons', methods=['GET', 'POST'])
def tv_season_review():
    from app.json_worker_service import settings_snapshot
    from app.tv_season_review import review_show

    title = ''
    plan = None
    blocked = False
    if request.method == 'POST':
        try:
            origin = urlsplit(request.headers.get('Origin', ''))
            same_origin = origin.scheme in ('http', 'https') and origin.netloc == request.host
        except ValueError:
            same_origin = False
        if not same_origin:
            return Response('Invalid review request.', 403)
        title = request.form.get('title', '')
        try:
            plan = review_show(title, settings_snapshot, load_state)
        except (OSError, RuntimeError, ValueError):
            blocked = True
    return (render_template('tv_season_review.html', title=title, plan=plan, blocked=blocked),
            409 if blocked else 200, {'Cache-Control': 'no-store'})


@app.get('/tracking-review/archive/history')
def tracking_archive_history():
    from app.tracking_archive import archive_history

    if any(key not in ('library', 'q', 'page') or len(request.args.getlist(key)) != 1
           for key in request.args):
        return Response('Invalid archive filters.', 400)
    library = request.args.get('library', 'all')
    query = request.args.get('q', '').strip()
    page_text = request.args.get('page', '1')
    if (library not in ('all', *_known_library_names()) or len(query) > 255
            or not re.fullmatch('[1-9][0-9]{0,5}', page_text)):
        return Response('Invalid archive filters.', 400)
    try:
        result = archive_history(load_state(), library, query, int(page_text))
    except (OSError, RuntimeError, ValueError, OverflowError):
        result = None

    def page_url(page):
        return url_for('tracking_archive_history', library=library, q=query, page=page)

    return (render_template('tracking_archive_history.html', result=result, library=library,
                            query=query, page_url=page_url),
            503 if result is None else 200, {'Cache-Control': 'no-store'})


@app.route('/tracking-review/archive', methods=['GET', 'POST'])
def tracking_archive():
    from app.json_worker_service import settings_snapshot
    from app.tracking_archive import review_clock
    from app.tracking_review import _title

    library = request.args.get('library', '')
    title = request.args.get('title', '')
    try:
        if library not in _known_library_names() or _title(title).startswith('.'):
            raise ValueError()
    except ValueError:
        return Response('Invalid tracking selection.', 400)
    preview = None
    archived = False
    blocked = False
    if request.method == 'POST':
        try:
            origin = urlsplit(request.headers.get('Origin', ''))
            same_origin = origin.scheme in ('http', 'https') and origin.netloc == request.host
        except ValueError:
            same_origin = False
        if not same_origin:
            return Response('Invalid review request.', 403)
        action = request.form.get('action')
        expected = request.form.get('fingerprint', '') if action == 'archive' else None
        if action not in ('review', 'archive') or (expected is not None and not re.fullmatch('[0-9a-f]{64}', expected)):
            return Response('Invalid archive request.', 400)
        signing_key = app.secret_key
        if isinstance(signing_key, str):
            signing_key = signing_key.encode()
        try:
            preview = review_clock(library=library, title=title, settings=settings_snapshot,
                                   signing_key=signing_key, expected=expected)
            archived = action == 'archive'
        except (OSError, RuntimeError, ValueError):
            blocked = True
    return (render_template('tracking_archive.html', library=library, title=title, preview=preview,
                            archived=archived, blocked=blocked), 409 if blocked else 200,
            {'Cache-Control': 'no-store'})


@app.route('/tracking-review/arr', methods=['GET', 'POST'])
def arr_coverage_review():
    """Fetch a saved Arr destination only when an administrator requests a comparison."""
    from app.arr_catalog import ArrCatalogGET, catalog_paths_by_folder
    from app.arr_coverage_review import LABELS, compare_folders
    from app.json_worker_cycle import stage_paths
    from app.json_worker_service import settings_snapshot
    from app.media_libraries import configured_media_libraries, is_tv_library

    try:
        available_libraries = [item.name for item in configured_media_libraries(settings_snapshot())]
    except (OSError, RuntimeError, ValueError):
        available_libraries = ['Movies', 'TV']
    library, status, query, page = available_libraries[0], 'all', '', 1
    results = None
    error = None
    response_status = 200
    if request.method == 'POST':
        try:
            origin = urlsplit(request.headers.get('Origin', ''))
            same_origin = origin.scheme in ('http', 'https') and origin.netloc == request.host
        except ValueError:
            same_origin = False
        if not same_origin:
            return Response('Invalid review request.', 403)
        library = request.form.get('library', '')
        status = request.form.get('status', 'all')
        query = request.form.get('q', '').strip()
        page_text = request.form.get('page', '1')
        if (library not in available_libraries or status not in ('all', *LABELS)
                or len(query) > 255 or not re.fullmatch('[1-9][0-9]{0,3}', page_text)):
            return Response('Invalid review filters.', 400)
        page = int(page_text)
        try:
            settings = settings_snapshot()
            definition = next(item for item in configured_media_libraries(settings) if item.name == library)
            is_tv = is_tv_library(definition.name, definition.media_type)
            prefix, service = ('SONARR', 'sonarr') if is_tv else ('RADARR', 'radarr')
            local_roots, remote_roots = stage_paths(settings, library)
            if len(set(local_roots.values())) != 4 or len(set(remote_roots.values())) != 4:
                raise ValueError('Stage roots must be distinct')
            inventory_settings = {
                **settings,
                'ENABLE_MOVIES': str(not is_tv).lower(),
                'ENABLE_TV': str(is_tv).lower(),
                **{prefix + '_' + ('TRANSIENT' if stage == 'Waiting' else stage.upper()) + '_PATH': path
                   for stage, path in local_roots.items()},
            }
            stages, warnings = filesystem_stages({}, inventory_settings, max_entries=10000)
            if warnings:
                raise RuntimeError('Inventory unavailable')
            fetch = ArrCatalogGET(service=service, base_url=settings.get(prefix + '_URL', ''),
                                  token=settings.get(prefix + '_API_KEY', ''))
            rows, counts = compare_folders(stages, remote_roots, catalog_paths_by_folder(fetch))
            if (filesystem_stages({}, inventory_settings, max_entries=10000) != (stages, warnings)
                    or settings_snapshot() != settings):
                raise RuntimeError('Comparison sources changed')
            matching = [row for row in rows if (status == 'all' or row['status'] == status)
                        and query.casefold() in row['title'].casefold()]
            pages = max(1, (len(matching) + 24) // 25)
            page = min(page, pages)
            results = {'total': len(rows), 'counts': counts, 'matched': len(matching), 'pages': pages,
                       'rows': matching[(page - 1) * 25:page * 25]}
        except (OSError, RuntimeError, ValueError):
            error = 'Coverage is unknown. Check that the library is enabled, all four stage folders are readable, and the saved Arr connection works. If a scan was active, try again after it finishes.'
            response_status = 503

    return (render_template('arr_coverage_review.html', results=results, error=error,
                            labels=LABELS, libraries=available_libraries, library=library,
                            status=status, query=query, page=page),
            response_status, {'Cache-Control': 'no-store'})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("WEB_PORT", "8080")))
