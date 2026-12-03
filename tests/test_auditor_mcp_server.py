"""The MCP wrapper is read-only, forwards the token only to the configured host, and validates input."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from scripts import auditor_mcp_server as mcp

TOKEN = 'disposable_integration_token_0123456789'
SEEN = []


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

    def log_message(self, *args):
        pass


@pytest.fixture
def server(monkeypatch):
    SEEN.clear()
    httpd = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv('AUDITOR_URL', f'http://127.0.0.1:{httpd.server_port}')
    monkeypatch.setenv('AUDITOR_TOKEN', TOKEN)
    yield httpd
    httpd.shutdown()


def rpc(method, params=None, id=1):
    return mcp.handle({'jsonrpc': '2.0', 'id': id, 'method': method, **({'params': params} if params else {})})


def test_initialize_and_list_are_read_only():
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
