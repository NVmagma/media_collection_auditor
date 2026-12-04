"""The MCP wrapper is read-only, forwards the token only to the configured host, and validates input."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from scripts import auditor_mcp_server as mcp

TOKEN = 'disposable_integration_token_0123456789'
ACTION_TOKEN = 'disposable_action_token_abcdefghij0123456789'
SEEN = []
BODIES = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        SEEN.append((self.path, self.headers.get('Authorization')))
        if self.path.startswith('/redirect'):
            self.send_response(302)
            self.send_header('Location', 'http://127.0.0.1:1/steal')
            self.end_headers()
            return
        body = json.dumps({'ok': True, 'path': self.path}).encode()
        self.send_response(200 if 'missing' not in self.path else 404)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        SEEN.append((self.path, self.headers.get('Authorization')))
        BODIES.append(json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'null'))
        if self.path.startswith('/redirect'):
            self.send_response(307)
            self.send_header('Location', 'http://127.0.0.1:1/steal')
            self.end_headers()
            return
        body = json.dumps({'ok': True}).encode()
        self.send_response(202)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def server(monkeypatch):
    SEEN.clear()
    BODIES.clear()
    monkeypatch.delenv('AUDITOR_ACTION_TOKEN', raising=False)
    httpd = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv('AUDITOR_URL', f'http://127.0.0.1:{httpd.server_port}')
    monkeypatch.setenv('AUDITOR_TOKEN', TOKEN)
    yield httpd
    httpd.shutdown()


def rpc(method, params=None, id=1):
    return mcp.handle({'jsonrpc': '2.0', 'id': id, 'method': method, **({'params': params} if params else {})})


def test_initialize_and_list_are_read_only(monkeypatch):
    monkeypatch.delenv('AUDITOR_ACTION_TOKEN', raising=False)
    init = rpc('initialize', {'protocolVersion': '2025-06-18'})['result']
    assert init['protocolVersion'] == '2025-06-18' and 'tools' in init['capabilities']
    tools = rpc('tools/list')['result']['tools']
    assert {tool['name'] for tool in tools} >= {'get_bottlenecks', 'list_blocked_titles'}
    assert all(tool['annotations']['readOnlyHint'] for tool in tools)
    assert all(not tool['inputSchema']['additionalProperties'] for tool in tools)
    assert mcp.handle({'jsonrpc': '2.0', 'method': 'notifications/initialized'}) is None


def test_tool_call_sends_bearer_and_filters(server):
    result = rpc('tools/call', {'name': 'list_blocked_titles',
                                'arguments': {'reason': 'deletion_protected', 'library': 'Movies'}})['result']
    assert not result['isError']
    path, auth = SEEN[-1]
    assert path.startswith('/api/v1/bottlenecks?') and 'titles=true' in path and 'reason=deletion_protected' in path
    assert auth == 'Bearer ' + TOKEN
    assert TOKEN not in result['content'][0]['text']


def test_title_tools_send_arguments_and_require_them(server):
    result = rpc('tools/call', {'name': 'get_title', 'arguments': {'title': 'Some Movie', 'library': 'Movies'}})['result']
    assert not result['isError']
    path, auth = SEEN[-1]
    assert path.startswith('/api/v1/titles/lookup?') and 'title=Some+Movie' in path and auth == 'Bearer ' + TOKEN
    rpc('tools/call', {'name': 'search_titles', 'arguments': {'q': 'dune'}})
    assert SEEN[-1][0] == '/api/v1/titles/search?q=dune'
    SEEN.clear()
    assert rpc('tools/call', {'name': 'get_title', 'arguments': {}})['error']['code'] == -32602
    assert not SEEN
    listed = {tool['name']: tool for tool in rpc('tools/list')['result']['tools']}
    assert listed['get_title']['inputSchema']['required'] == ['title']
    assert 'required' not in listed['get_summary']['inputSchema']


def test_boolean_arguments_become_true_false(server):
    rpc('tools/call', {'name': 'get_scan_history', 'arguments': {'include_titles': True, 'page_size': 2}})
    assert 'include_titles=true' in SEEN[-1][0]
    rpc('tools/call', {'name': 'get_scan_history', 'arguments': {'include_titles': False}})
    assert 'include_titles=false' in SEEN[-1][0]


def test_http_errors_are_marked(server):
    mcp.TOOLS['probe'] = {'description': '', 'path': '/missing', 'schema': {}}
    try:
        assert rpc('tools/call', {'name': 'probe'})['result']['isError'] is True
    finally:
        del mcp.TOOLS['probe']


def test_redirects_do_not_forward_token(server):
    mcp.TOOLS['probe'] = {'description': '', 'path': '/redirect', 'schema': {}}
    try:
        result = rpc('tools/call', {'name': 'probe'})['result']
    finally:
        del mcp.TOOLS['probe']
    assert result['isError'] is True
    assert len(SEEN) == 1


@pytest.mark.parametrize('params', [{'name': 'nope'}, {'name': 'get_bottlenecks', 'arguments': {'x': 1}}])
def test_unknown_tool_or_argument_is_rejected(server, params):
    assert rpc('tools/call', params)['error']['code'] == -32602
    assert not SEEN


@pytest.mark.parametrize('url', ['', 'ftp://x', 'http://x/path', 'http://x?a=1'])
def test_bad_configuration_is_reported_not_raised(monkeypatch, url):
    monkeypatch.setenv('AUDITOR_URL', url)
    monkeypatch.setenv('AUDITOR_TOKEN', TOKEN)
    assert rpc('tools/call', {'name': 'get_summary'})['result']['isError'] is True


def test_unknown_method():
    assert rpc('resources/list')['error']['code'] == -32601


# Request tools (only with a separate action token)

REQUEST_TOOLS = {'request_scan', 'request_forget_record', 'protect_title', 'get_action_request', 'list_action_requests'}


def test_request_tools_are_hidden_without_an_action_token(server):
    names = {tool['name'] for tool in rpc('tools/list')['result']['tools']}
    assert not names & REQUEST_TOOLS
    assert 'only' in rpc('initialize', {})['result']['instructions'] or 'No tool' in rpc('initialize', {})['result']['instructions']
    assert rpc('tools/call', {'name': 'request_scan'})['error']['code'] == -32602
    assert not SEEN


def test_request_tools_are_listed_with_honest_annotations(server, monkeypatch):
    monkeypatch.setenv('AUDITOR_ACTION_TOKEN', ACTION_TOKEN)
    tools = {tool['name']: tool for tool in rpc('tools/list')['result']['tools']}
    assert REQUEST_TOOLS <= set(tools)
    assert tools['request_scan']['annotations']['readOnlyHint'] is False
    assert tools['request_scan']['annotations']['destructiveHint'] is False
    assert tools['get_action_request']['annotations']['readOnlyHint'] is True
    assert tools['request_forget_record']['inputSchema']['required'] == ['library', 'title', 'stage']
    assert 'approve' in tools['request_scan']['description'] and 'approve' in rpc('initialize', {})['result']['instructions']
    assert all(not tool['inputSchema']['additionalProperties'] for tool in tools.values())


def test_each_token_goes_only_to_its_own_routes(server, monkeypatch):
    monkeypatch.setenv('AUDITOR_ACTION_TOKEN', ACTION_TOKEN)
    rpc('tools/call', {'name': 'get_summary'})
    assert SEEN[-1] == ('/api/v1/summary', 'Bearer ' + TOKEN)
    rpc('tools/call', {'name': 'request_scan', 'arguments': {'note': 'why'}})
    assert SEEN[-1] == ('/api/v1/actions/scan', 'Bearer ' + ACTION_TOKEN) and BODIES[-1] == {'note': 'why'}
    rpc('tools/call', {'name': 'list_action_requests', 'arguments': {'status': 'pending'}})
    assert SEEN[-1] == ('/api/v1/actions/requests?status=pending', 'Bearer ' + ACTION_TOKEN)
    assert all(TOKEN not in str(body) and ACTION_TOKEN not in str(body) for body in BODIES)


def test_forget_request_posts_a_json_body_and_requires_every_field(server, monkeypatch):
    monkeypatch.setenv('AUDITOR_ACTION_TOKEN', ACTION_TOKEN)
    arguments = {'library': 'Movies', 'title': 'Gone Movie', 'stage': 'Holding'}
    result = rpc('tools/call', {'name': 'request_forget_record', 'arguments': arguments})['result']
    assert not result['isError'] and BODIES[-1] == arguments
    SEEN.clear()
    assert rpc('tools/call', {'name': 'request_forget_record', 'arguments': {'title': 'x'}})['error']['code'] == -32602
    assert not SEEN


def test_request_id_is_validated_before_it_is_put_in_a_path(server, monkeypatch):
    monkeypatch.setenv('AUDITOR_ACTION_TOKEN', ACTION_TOKEN)
    request_id = 'ab' * 16
    rpc('tools/call', {'name': 'get_action_request', 'arguments': {'id': request_id}})
    assert SEEN[-1][0] == '/api/v1/actions/requests/' + request_id
    SEEN.clear()
    for bad in ('../summary', request_id + '/x', 'A' * 32, 5):
        assert rpc('tools/call', {'name': 'get_action_request', 'arguments': {'id': bad}})['error']['code'] == -32602
    assert not SEEN


def test_post_redirects_do_not_forward_the_action_token(server, monkeypatch):
    monkeypatch.setenv('AUDITOR_ACTION_TOKEN', ACTION_TOKEN)
    monkeypatch.setitem(mcp.ACTION_TOOLS, 'probe', {'description': '', 'method': 'POST', 'path': '/redirect', 'schema': {}})
    result = rpc('tools/call', {'name': 'probe'})
    assert result['result']['isError'] is True and len(SEEN) == 1


def test_protect_title_is_an_action_tool_with_an_honest_description(server, monkeypatch):
    monkeypatch.setenv('AUDITOR_ACTION_TOKEN', ACTION_TOKEN)
    tools = {tool['name']: tool for tool in rpc('tools/list')['result']['tools']}
    protect = tools['protect_title']
    assert protect['annotations']['readOnlyHint'] is False and protect['annotations']['destructiveHint'] is False
    assert protect['inputSchema']['required'] == ['library', 'title']
    assert 'only an administrator can undo' in protect['description'] and 'Jellyfin' in protect['description']
    arguments = {'library': 'Movies', 'title': 'Dune', 'note': 'family favourite'}
    assert not rpc('tools/call', {'name': 'protect_title', 'arguments': arguments})['result']['isError']
    assert SEEN[-1] == ('/api/v1/actions/protect-title', 'Bearer ' + ACTION_TOKEN) and BODIES[-1] == arguments
    SEEN.clear()
    assert rpc('tools/call', {'name': 'protect_title', 'arguments': {'title': 'x'}})['error']['code'] == -32602
    assert not SEEN


def test_protect_title_is_hidden_without_an_action_token(server):
    assert 'protect_title' not in {tool['name'] for tool in rpc('tools/list')['result']['tools']}
    assert rpc('tools/call', {'name': 'protect_title', 'arguments': {'library': 'Movies', 'title': 'x'}})['error']['code'] == -32602


def test_list_protected_titles_is_a_read_tool_using_the_read_token(server, monkeypatch):
    monkeypatch.setenv('AUDITOR_ACTION_TOKEN', ACTION_TOKEN)
    tools = {tool['name']: tool for tool in rpc('tools/list')['result']['tools']}
    assert tools['list_protected_titles']['annotations']['readOnlyHint'] is True
    rpc('tools/call', {'name': 'list_protected_titles'})
    assert SEEN[-1] == ('/api/v1/protected-titles', 'Bearer ' + TOKEN)
