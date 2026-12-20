"""The desktop launcher may run the workbench on a temporary port that config.json does not contain.

Every local client must then reach the verified running instance (data/runtime.json), never the
configured port, which another program may own.
"""
import json
from urllib.parse import parse_qs, urlparse

import httpx

from academic_os import portable
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database

CONFIGURED, ACTUAL = 18765, 61234


class MemorySecrets:
    def __init__(self):
        self.values = {}

    def get(self, key):
        if key not in self.values:
            raise RuntimeError('missing')
        return self.values[key]

    def set(self, key, value):
        self.values[key] = value


def configured(tmp_path):
    config = tmp_path / 'config.json'
    Settings(data_dir=tmp_path / 'data', port=CONFIGURED, dashboard_port=CONFIGURED + 1).save(config)
    return config


def test_google_sign_in_redirects_to_the_actual_workbench_port(tmp_path):
    from academic_os.connections import Connections
    config = configured(tmp_path)
    settings = Settings.load(config)
    core = Core(Database(settings.database_path), settings)
    core.runtime_ports = {'port': ACTUAL, 'dashboard_port': CONFIGURED + 1}
    service = Connections(core, config, MemorySecrets())
    service.configure_client(json.dumps({'installed': {'client_id': 'id', 'client_secret': 'secret'}}))
    result = service.begin_google('session-token')
    redirect = parse_qs(urlparse(result['url']).query)['redirect_uri'][0]
    assert redirect == f'http://127.0.0.1:{ACTUAL}/api/v1/connections/google/callback'


def test_moodle_callback_reaches_the_actual_workbench_port(tmp_path, monkeypatch):
    from academic_os.moodle_callback import complete_callback
    config = configured(tmp_path)
    monkeypatch.setattr(portable, 'running_instance', lambda path, **_: {'port': ACTUAL, 'dashboard_port': None, 'agent_gateway_port': None})
    urls = []

    def request(url, uri):
        urls.append(url)
        return httpx.Response(200, json={})
    assert complete_callback('academicos://token=SYNTHETIC', config, request=request, notify=lambda message: None) == 0
    assert urls == [f'http://127.0.0.1:{ACTUAL}/api/v1/connections/moodle/callback']
    # Without a verified running instance nothing is sent: the configured port may belong to another program.
    monkeypatch.setattr(portable, 'running_instance', lambda path, **_: None)
    notices = []
    assert complete_callback('academicos://token=SYNTHETIC', config, request=request, notify=notices.append) == 1
    assert len(urls) == 1 and '保持 Academic OS 运行' in notices[0]
    report = json.loads((tmp_path / 'data' / 'moodle-login-result.json').read_text(encoding='utf-8'))
    assert report['error_code'] == 'local_backend_unavailable'


def listener():
    """A local HTTP server on a free port that records (path, Authorization) of every request."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get('Authorization')))
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


def test_local_mcp_reaches_the_actual_workbench_port_and_never_another_program(tmp_path, monkeypatch):
    from academic_os import mcp
    for name in ('ACADEMIC_OS_URL', 'ACADEMIC_OS_TOKEN_REF'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('ACADEMIC_OS_TOKEN', 'SYNTHETIC-AGENT-TOKEN')
    foreign, foreign_seen = listener()  # another program owns the configured port
    backend, backend_seen = listener()
    config = tmp_path / 'config.json'
    Settings(data_dir=tmp_path / 'data', port=foreign.server_address[1]).save(config)
    instance = {}
    monkeypatch.setattr(portable, 'running_instance', lambda path, **_: instance.get('now'))
    answers = []

    class Session:  # stands in for the stdio MCP session: the agent calls tools while the backend comes and goes
        def __init__(self, proxy, allow_confirm=False):
            self.proxy = proxy

        def run(self, transport):
            answers.append(self.proxy.request('GET', '/health'))  # MCP started before the backend
            instance['now'] = {'port': backend.server_address[1], 'dashboard_port': None, 'agent_gateway_port': None}
            answers.append(self.proxy.request('GET', '/health'))  # the desktop backend is up on a temporary port
    monkeypatch.setattr(mcp, 'build_server', Session)
    try:
        mcp.main(['--config', str(config)])
    finally:
        foreign.shutdown()
        backend.shutdown()
    assert answers == [{'error': 'management_api_unreachable'}, {'ok': True}]
    assert foreign_seen == []
    assert backend_seen == [('/api/v1/health', 'Bearer SYNTHETIC-AGENT-TOKEN')]
