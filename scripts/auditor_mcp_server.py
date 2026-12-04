#!/usr/bin/env python3
"""Read-only MCP server (stdio) for the Media Collection Auditor integration API.

Standard library only, so this one file can be copied to any machine with Python 3.9+.
It exposes the auditor's read-only /api/v1 routes as MCP tools. It has no tool that
scans, moves, deletes, or changes settings, and the API token cannot do those things.

Environment:
  AUDITOR_URL       Base URL of the auditor, e.g. http://auditor.example:8080 (required)
  AUDITOR_TOKEN     Integration API bearer token from Settings -> Integrations (required)
  AUDITOR_TIMEOUT   Request timeout in seconds, default 15
  AUDITOR_CA_BUNDLE Optional CA file for a private HTTPS certificate
"""
import json
import os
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
    'get_readiness': {
        'description': 'Which API routes and options are enabled on this auditor.',
        'path': '/api/v1/readiness', 'schema': {}},
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # Never forward the bearer token to another location.


def settings():
    base = os.environ.get('AUDITOR_URL', '').strip().rstrip('/')
    token = os.environ.get('AUDITOR_TOKEN', '').strip()
    parts = urllib.parse.urlsplit(base)
    if parts.scheme not in ('http', 'https') or not parts.netloc or parts.query or parts.fragment or parts.path:
        raise RuntimeError('AUDITOR_URL must be a base http(s) URL with no path')
    if not token:
        raise RuntimeError('AUDITOR_TOKEN is required')
    return base, token


def fetch(path, params):
    base, token = settings()
    query = urllib.parse.urlencode({key: value for key, value in params.items() if value is not None})
    request = urllib.request.Request(base + path + ('?' + query if query else ''), method='GET',
                                     headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'})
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
    tool = TOOLS.get(name)
    if tool is None:
        raise ValueError(f'Unknown tool: {name}')
    arguments = arguments or {}
    unknown = set(arguments) - set(tool['schema'])
    if unknown:
        raise ValueError('Unknown arguments: ' + ', '.join(sorted(unknown)))
    missing = [key for key in tool.get('required', ()) if key not in arguments]
    if missing:
        raise ValueError('Missing arguments: ' + ', '.join(missing))
    params = {**tool.get('fixed', {}),
              **{key: ('true' if value else 'false') if isinstance(value, bool) else str(value)
                 for key, value in arguments.items()}}
    status, body = fetch(tool['path'], params)
    return {'content': [{'type': 'text', 'text': json.dumps({'http_status': status, 'body': body}, indent=2)}],
            'isError': status >= 400}


def reply(message, result):
    return {'jsonrpc': '2.0', 'id': message['id'], 'result': result}


def failure(message, code, text):
    return {'jsonrpc': '2.0', 'id': message.get('id'), 'error': {'code': code, 'message': text}}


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
                               'instructions': 'Read-only diagnostics for the Media Collection Auditor. '
                                               'Call get_bottlenecks first. No tool can change anything.'})
    if method == 'ping':
        return reply(message, {})
    if method == 'tools/list':
        return reply(message, {'tools': [
            {'name': name, 'description': tool['description'], 'annotations': {'readOnlyHint': True},
             'inputSchema': {'type': 'object', 'properties': tool['schema'], 'additionalProperties': False,
                             **({'required': tool['required']} if tool.get('required') else {})}}
            for name, tool in TOOLS.items()]})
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
