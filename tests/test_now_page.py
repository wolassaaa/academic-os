"""The resident "now" page (R6): one screen of what needs attention, installable on a phone, iPad or desktop.

The page shell, manifest and icons are static board files; the data comes from the morning brief and the weekly
digest, which need a signed-in session. The service worker may keep only the shell, never API responses.
"""
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from academic_os.api import create_app
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database
from academic_os.security import Auth

BOARD = Path(__file__).parents[1] / 'src' / 'academic_os' / 'web' / 'board'
PASSWORD = 'a-strong-password-123'
TAILNET = {'Tailscale-User-Login': 'owner@example.test'}
NOW_DATA = ('/api/v1/brief/morning', '/api/v1/digest/weekly', '/api/v1/board-context')


def client(tmp_path, remote=False, **overrides):
    settings = Settings(data_dir=tmp_path, secure_cookies=False, **overrides)
    core = Core(Database(settings.database_path), settings)
    Auth(core.db, settings).set_password('owner', PASSWORD)
    return TestClient(create_app(core, remote=remote))


def login(app, headers=None):
    assert app.post('/api/v1/login', json={'username': 'owner', 'password': PASSWORD}, headers=headers or {}).status_code == 200


def secure(response):
    csp = response.headers['content-security-policy']
    assert "script-src 'self'" in csp and "'unsafe-inline'" not in csp
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert response.headers['x-frame-options'] == 'DENY'


def test_now_page_is_served_with_security_headers_and_no_inline_code(tmp_path):
    app = client(tmp_path)
    page = app.get('/board/now.html')
    assert page.status_code == 200 and page.headers['content-type'].startswith('text/html')
    secure(page)
    html = page.text
    assert 'style=' not in html
    assert not re.search(r'<script(?![^>]*\bsrc=)[^>]*>', html), 'inline <script> would be blocked by the CSP'
    for needed in ('now.js', 'now-model.js', 'now.css', 'material.css', 'rel="manifest" href="manifest.webmanifest"',
                   'rel="apple-touch-icon"', 'name="apple-mobile-web-app-capable"', 'name="theme-color"', 'viewport-fit=cover'):
        assert needed in html, needed
    for asset in ('now.js', 'now-model.js', 'now-sw.js'):
        response = app.get('/board/' + asset)
        assert response.status_code == 200 and 'javascript' in response.headers['content-type'], asset
        secure(response)
    assert app.get('/board/now.css').headers['content-type'].startswith('text/css')


def test_manifest_content_type_and_install_fields(tmp_path):
    app = client(tmp_path)
    response = app.get('/board/manifest.webmanifest')
    assert response.status_code == 200
    assert response.headers['content-type'].split(';')[0] == 'application/manifest+json'
    secure(response)
    manifest = json.loads(response.content)
    assert manifest['display'] == 'standalone'
    assert manifest['start_url'] == '/board/now.html'
    assert manifest['scope'] == '/'  # login lives at "/": leaving the scope would drop the installed app's cookie jar
    sizes = {icon['sizes']: icon for icon in manifest['icons']}
    assert {'192x192', '512x512'} <= set(sizes)
    for icon in manifest['icons']:
        image = app.get('/board/' + icon['src'])
        assert image.status_code == 200 and image.headers['content-type'] == icon['type'], icon
        if icon['type'] == 'image/png':
            width, height = int.from_bytes(image.content[16:20], 'big'), int.from_bytes(image.content[20:24], 'big')
            assert image.content[:8] == b'\x89PNG\r\n\x1a\n' and f'{width}x{height}' == icon['sizes']
    touch = app.get('/board/apple-touch-icon.png')
    assert touch.status_code == 200 and touch.headers['content-type'] == 'image/png'
    assert int.from_bytes(touch.content[16:20], 'big') == 180


def test_service_worker_caches_only_the_shell_never_the_api():
    worker = (BOARD / 'now-sw.js').read_text(encoding='utf-8')
    shell = re.search(r'const SHELL=\[(.*?)\];', worker, re.S)
    assert shell, 'the shell list must be explicit'
    entries = re.findall(r"'([^']+)'", shell.group(1))
    assert 'now.html' in entries and entries and not any('api' in entry for entry in entries)
    # The fetch handler leaves /api/ untouched (no respondWith, no cache) before anything else happens.
    handler = worker[worker.index("addEventListener('fetch'"):]
    bypass = handler.index("startsWith('/api/')")
    assert bypass < handler.index('respondWith')
    assert re.search(r"startsWith\('/api/'\)\)\s*return", handler)
    # Only listed shell files are ever written to the cache.
    assert worker.count('.put(') + worker.count('.addAll(') >= 1
    assert re.search(r'SHELL_PATHS\.has\(', handler)
    assert 'navigator.serviceWorker' not in worker
    page = (BOARD / 'now.js').read_text(encoding='utf-8')
    assert "serviceWorker.register('now-sw.js'" in page


def test_now_data_needs_a_session_and_on_the_tailnet_full_mode(tmp_path):
    local = client(tmp_path / 'local')
    for path in NOW_DATA:
        assert local.get(path).status_code == 401, path
    login(local)
    for path in NOW_DATA:
        assert local.get(path).status_code == 200, path
    full = client(tmp_path / 'full', remote=True, remote_access='full')
    for path in NOW_DATA:
        assert full.get(path, headers=TAILNET).status_code == 401, path
    login(full, TAILNET)
    brief = full.get('/api/v1/brief/morning', headers=TAILNET)
    assert brief.status_code == 200 and {'today_blocks', 'due_72h', 'mail_pending', 'health'} <= set(brief.json())
    assert full.get('/api/v1/digest/weekly', headers=TAILNET).json()['counts']['missing'] == 0
    for method in ('post', 'put', 'delete'):
        assert getattr(full, method)('/api/v1/brief/morning', headers=TAILNET).status_code == 405
    # Without the tailnet identity (Funnel, or a read-only dashboard) the brief stays hidden.
    assert full.get('/api/v1/brief/morning').status_code == 404
    dashboard = client(tmp_path / 'dashboard', remote=True)
    login(dashboard, TAILNET)
    assert dashboard.get('/api/v1/brief/morning', headers=TAILNET).status_code == 404
    assert dashboard.get('/board/now.html').status_code == 200


def test_board_home_links_to_the_now_page(tmp_path):
    home = client(tmp_path).get('/board/index.html').text
    assert 'href="now.html"' in home


def test_login_returns_only_to_a_board_page():
    app = (BOARD.parent / 'app.js').read_text(encoding='utf-8')
    rule = re.search(r"function nextPage\(\)\{(.*?)\n\}", app, re.S)
    assert rule, 'login must know where to return'
    # A board page, optionally with a plain query (task.html?item=...); never another origin or path.
    assert r"/^\/board\/[a-z-]+\.html(\?[\w%=&.*~+-]*)?$/" in rule.group(1)
