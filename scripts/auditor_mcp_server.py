#!/usr/bin/env python3
"""MCP server (stdio) for the Media Collection Auditor integration API.

Standard library only, so this one file can be copied to any machine with Python 3.9+.
By default it exposes only the auditor's read-only /api/v1 routes. It has no tool that scans, moves,
deletes, or changes settings by itself, and the read-only token cannot do those things.

If AUDITOR_ACTION_TOKEN is set it also registers request tools. They only ask the auditor to act:
a request that could move or delete media waits for a person to approve it in the auditor's dashboard.
The two tokens are separate and each is sent only to the routes it belongs to.

Environment:
  AUDITOR_URL          Base URL of the auditor, e.g. http://auditor.example:8080 (required)
  AUDITOR_TOKEN        Integration API bearer token from Settings -> Integrations (required)
  AUDITOR_ACTION_TOKEN Optional separate action token; enables the request tools
  AUDITOR_TIMEOUT      Request timeout in seconds, default 15
  AUDITOR_CA_BUNDLE    Optional CA file for a private HTTPS certificate
"""
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request

SERVER = {'name': 'media-collection-auditor', 'version': '1.0.0'}
PROTOCOLS = ('2025-06-18', '2025-03-26', '2024-11-05')
MAX_BYTES = 2 * 1024 * 1024

LIBRARY = {'type': 'string', 'description': 'Library name, e.g. Movies or TV.'}
TOOLS = {
    'get_bottlenecks': {
        'description': 'Explain where titles are stuck in the Waiting/Holding/Removal lifecycle: per-library '
                       'stage counts, how many are past their waiting period, the safety gates that can hold '
                       'work back (dry run, deletion consent, caps), recorded reason codes from the latest '
                       'scan, recent throughput, and ranked findings. Start here.',
        'path': '/api/v1/bottlenecks', 'schema': {}},
    'list_blocked_titles': {
        'description': 'List up to 20 titles from the latest recorded scan, optionally filtered by reason code '
                       '(for example deletion_protected, deletion_not_authorized, action_cap), library or '
                       'stage. Requires title details to be enabled in the auditor.',
        'path': '/api/v1/bottlenecks', 'fixed': {'titles': 'true'},
        'schema': {'reason': {'type': 'string', 'description': 'Reason code from get_bottlenecks groups.'},
                   'library': LIBRARY,
                   'stage': {'type': 'string', 'enum': ['Waiting', 'Holding', 'Keep', 'Removal']}}},
    'get_audit_status': {
        'description': 'Scheduler state: running, queued, next run, last result, limits.',
        'path': '/api/v1/audit-status', 'schema': {}},
    'get_scan_history': {
        'description': 'Recent recorded scans with counts of moves and deletions. Set include_titles to also get '
                       'each scan\'s per-title results (library, stage, destination, reason code, outcome); that '
                       'needs title details enabled in the auditor and page_size of 5 or less.',
        'path': '/api/v1/scan-history',
        'schema': {'page': {'type': 'integer', 'minimum': 1, 'maximum': 100},
                   'page_size': {'type': 'integer', 'minimum': 1, 'maximum': 20},
                   'outcome': {'type': 'string', 'enum': ['all', 'completed', 'review', 'unknown']},
                   'include_titles': {'type': 'boolean'}}},
    'get_title': {
        'description': 'Look up one tracked title by exact folder name: current stage, saved dates and age, days '
                       'until its next step, the latest recorded decision with reason code, and any Jellyfin '
                       'protection signal. Reads saved data only. Requires title details to be enabled.',
        'path': '/api/v1/titles/lookup',
        'schema': {'title': {'type': 'string', 'description': 'Exact title folder name.'}, 'library': LIBRARY,
                   'stage': {'type': 'string', 'enum': ['Waiting', 'Holding', 'Keep', 'Removal']}},
        'required': ['title']},
    'search_titles': {
        'description': 'Find tracked titles whose folder name contains the text (case-insensitive), across all '
                       'stages and libraries; returns up to 20 with the same detail as get_title. Requires '
                       'title details to be enabled.',
        'path': '/api/v1/titles/search',
        'schema': {'q': {'type': 'string', 'description': 'Text to find in the title folder name.'}, 'library': LIBRARY,
                   'stage': {'type': 'string', 'enum': ['Waiting', 'Holding', 'Keep', 'Removal']}},
        'required': ['q']},
    'get_summary': {
        'description': 'Saved tracking counts per stage and whether an operation is unresolved.',
        'path': '/api/v1/summary', 'schema': {}},
    'list_protected_titles': {
        'description': 'List titles on the auditor\'s own protection list (up to 100): library, title, when and by '
                       'whom they were protected. Requires title details to be enabled.',
        'path': '/api/v1/protected-titles', 'schema': {}},
    'get_readiness': {
        'description': 'Which API routes and options are enabled on this auditor, and the build revision it is running (build.short, build.candidate_tag). Use it to confirm a rollout.',
        'path': '/api/v1/readiness', 'schema': {}},
}


NOTE = {'type': 'string', 'maxLength': 200,
        'description': 'Optional short reason, shown to the person who approves the request.'}
REQUEST_ID = {'type': 'string', 'pattern': '^[0-9a-f]{32}$', 'description': 'Request id from a request tool.'}
APPROVAL = (' The auditor decides whether this runs at once or needs approval, and the response says which. '
            'Never tell the user something ran unless the response status is executed.')
ACTION_TOOLS = {
    'request_scan': {
        'description': 'Ask the auditor to start a scan. If the auditor is in Dry Run this starts a preview at once. '
                       'If it is live, this only creates a request that a person must approve in the dashboard; '
                       'this tool never starts a live scan by itself. Set preview=true to request a forced-preview '
                       'scan while the auditor is live: it runs at once with no approval, never moves or deletes '
                       'anything, does not change the saved Dry Run setting, and proposes only (same rehearse_scan '
                       'preview used in Dry Run).' + APPROVAL,
        'method': 'POST', 'path': '/api/v1/actions/scan',
        'schema': {'note': NOTE,
                   'preview': {'type': 'boolean', 'default': False,
                               'description': 'Force a preview scan that never moves or deletes, even while live; '
                                              'runs at once with no approval; saved Dry Run unchanged.'}}},
    'protect_title': {
        'description': 'Protect one tracked title on the auditor\'s own protection list. It is treated like the '
                       'keep-forever tag: moved to Keep at the next live scan, never deleted, TV seasons kept. This '
                       'takes effect at once with no approval because it only prevents removal; nothing is changed in '
                       'Jellyfin, Radarr or Sonarr, and only an administrator can undo it. A title already in Removal '
                       'stays there, blocked from deletion. Use get_title first to confirm the exact library and folder '
                       'name.',
        'method': 'POST', 'path': '/api/v1/actions/protect-title',
        'schema': {'library': LIBRARY, 'title': {'type': 'string', 'description': 'Exact title folder name.'},
                   'note': NOTE},
        'required': ['library', 'title']},
    'request_forget_record': {
        'description': 'Ask to forget one saved lifecycle record whose title folder no longer exists anywhere. Only the '
                       'tracking record is removed, never media. Always needs a person to approve it in the dashboard. '
                       'Use get_title first to confirm the exact library, folder name and stage.' + APPROVAL,
        'method': 'POST', 'path': '/api/v1/actions/forget-record',
        'schema': {'library': LIBRARY, 'title': {'type': 'string', 'description': 'Exact title folder name.'},
                   'stage': {'type': 'string', 'enum': ['Waiting', 'Holding', 'Keep', 'Removal']}, 'note': NOTE},
        'required': ['library', 'title', 'stage']},
    'get_action_request': {
        'description': 'Check what happened to a request: pending, executed, refused, denied or expired.',
        'method': 'GET', 'path': '/api/v1/actions/requests/{id}', 'schema': {'id': REQUEST_ID}, 'required': ['id']},
    'list_action_requests': {
        'description': 'List the most recent action requests, optionally by status.',
        'method': 'GET', 'path': '/api/v1/actions/requests',
        'schema': {'status': {'type': 'string', 'enum': ['pending', 'executing', 'executed', 'refused', 'denied',
                                                         'expired', 'unknown']}}},
}


def action_enabled():
    return bool(os.environ.get('AUDITOR_ACTION_TOKEN', '').strip())


def active_tools():
    """Read tools always; request tools only when an action token is configured."""
    return {**TOOLS, **(ACTION_TOOLS if action_enabled() else {})}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # Never forward the bearer token to another location.


def settings(token_variable='AUDITOR_TOKEN'):
    base = os.environ.get('AUDITOR_URL', '').strip().rstrip('/')
    token = os.environ.get(token_variable, '').strip()
    parts = urllib.parse.urlsplit(base)
    if parts.scheme not in ('http', 'https') or not parts.netloc or parts.query or parts.fragment or parts.path:
        raise RuntimeError('AUDITOR_URL must be a base http(s) URL with no path')
    if not token:
        raise RuntimeError(token_variable + ' is required')
    return base, token


def fetch(path, params, method='GET', body=None, token_variable='AUDITOR_TOKEN'):
    base, token = settings(token_variable)
    query = urllib.parse.urlencode({key: value for key, value in params.items() if value is not None})
    headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}
    data = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(base + path + ('?' + query if query else ''), method=method, data=data,
                                     headers=headers)
    context = None
    if os.environ.get('AUDITOR_CA_BUNDLE'):
        context = ssl.create_default_context(cafile=os.environ['AUDITOR_CA_BUNDLE'])
    opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=context))
    timeout = float(os.environ.get('AUDITOR_TIMEOUT', '15'))
    try:
        with opener.open(request, timeout=timeout) as response:
            status, raw = response.status, response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise RuntimeError('Response too large')
    try:
        return status, json.loads(raw.decode('utf-8'))
    except ValueError:
        raise RuntimeError(f'Unexpected non-JSON response (HTTP {status})') from None


def call_tool(name, arguments):
    tool = active_tools().get(name)
    if tool is None:
        raise ValueError(f'Unknown tool: {name}')
    arguments = arguments or {}
    unknown = set(arguments) - set(tool['schema'])
    if unknown:
        raise ValueError('Unknown arguments: ' + ', '.join(sorted(unknown)))
    missing = [key for key in tool.get('required', ()) if key not in arguments]
    if missing:
        raise ValueError('Missing arguments: ' + ', '.join(missing))
    path = tool['path']
    if '{id}' in path:
        if not isinstance(arguments['id'], str) or not re.fullmatch(r'[0-9a-f]{32}', arguments['id']):
            raise ValueError('id must be a 32-character request id')
        path = path.replace('{id}', arguments['id'])
        arguments = {key: value for key, value in arguments.items() if key != 'id'}
    method = tool.get('method', 'GET')
    token_variable = 'AUDITOR_ACTION_TOKEN' if name in ACTION_TOOLS else 'AUDITOR_TOKEN'
    if method == 'POST':
        status, body = fetch(path, {}, method='POST', body=arguments, token_variable=token_variable)
    else:
        params = {**tool.get('fixed', {}),
                  **{key: ('true' if value else 'false') if isinstance(value, bool) else str(value)
                     for key, value in arguments.items()}}
        status, body = fetch(path, params, token_variable=token_variable)
    return {'content': [{'type': 'text', 'text': json.dumps({'http_status': status, 'body': body}, indent=2)}],
            'isError': status >= 400}


def reply(message, result):
    return {'jsonrpc': '2.0', 'id': message['id'], 'result': result}


def failure(message, code, text):
    return {'jsonrpc': '2.0', 'id': message.get('id'), 'error': {'code': code, 'message': text}}


def instructions():
    if not action_enabled():
        return ('Read-only diagnostics for the Media Collection Auditor. Call get_bottlenecks first. '
                'No tool can change anything.')
    return ('Diagnostics for the Media Collection Auditor. Call get_bottlenecks first. The request_* tools only '
            'ask the auditor to act: a live scan or a record removal waits for a person to approve it in the '
            'auditor dashboard. Report a request as pending until get_action_request says executed.')


def handle(message):
    """Return a JSON-RPC response, or None for notifications."""
    if not isinstance(message, dict) or message.get('jsonrpc') != '2.0' or 'method' not in message:
        return failure(message if isinstance(message, dict) else {}, -32600, 'Invalid request')
    method = message['method']
    if 'id' not in message:
        return None
    if method == 'initialize':
        asked = (message.get('params') or {}).get('protocolVersion')
        return reply(message, {'protocolVersion': asked if asked in PROTOCOLS else PROTOCOLS[0],
                               'capabilities': {'tools': {}}, 'serverInfo': SERVER,
                               'instructions': instructions()})
    if method == 'ping':
        return reply(message, {})
    if method == 'tools/list':
        return reply(message, {'tools': [
            {'name': name, 'description': tool['description'],
             'annotations': {'readOnlyHint': True} if tool.get('method', 'GET') == 'GET'
                            else {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False,
                                  'openWorldHint': False},
             'inputSchema': {'type': 'object', 'properties': tool['schema'], 'additionalProperties': False,
                             **({'required': tool['required']} if tool.get('required') else {})}}
            for name, tool in active_tools().items()]})
    if method == 'tools/call':
        params = message.get('params') or {}
        try:
            return reply(message, call_tool(params.get('name'), params.get('arguments')))
        except ValueError as error:
            return failure(message, -32602, str(error))
        except (RuntimeError, OSError, urllib.error.URLError) as error:
            text = 'Auditor request failed: ' + str(getattr(error, 'reason', error))
            return reply(message, {'content': [{'type': 'text', 'text': text}], 'isError': True})
    return failure(message, -32601, 'Method not found')


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            response = handle(json.loads(line))
        except ValueError:
            response = failure({}, -32700, 'Parse error')
        if response is not None:
            sys.stdout.write(json.dumps(response) + '\n')
            sys.stdout.flush()


if __name__ == '__main__':
    main()
