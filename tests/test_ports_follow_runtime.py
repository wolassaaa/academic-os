"""The desktop launcher may run the workbench on a temporary port that config.json does not contain.

Every local client must then reach the verified running instance (data/runtime.json), never the
configured port, which another program may own.
"""
import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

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


def test_local_mcp_reaches_the_actual_workbench_port(tmp_path, monkeypatch):
    from academic_os import mcp
    for name in ('ACADEMIC_OS_URL', 'ACADEMIC_OS_TOKEN_REF', 'ACADEMIC_OS_TOKEN'):
        monkeypatch.delenv(name, raising=False)
    config = configured(tmp_path)
    monkeypatch.setattr(portable, 'running_instance', lambda path: {'port': ACTUAL, 'dashboard_port': None, 'agent_gateway_port': None})
    seen = []

    class Started(Exception):
        pass

    def proxy(base_url, token):
        seen.append(base_url)
        raise Started
    monkeypatch.setattr(mcp, 'APIProxy', proxy)
    with pytest.raises(Started):
        mcp.main(['--config', str(config)])
    assert seen == [f'http://127.0.0.1:{ACTUAL}']
