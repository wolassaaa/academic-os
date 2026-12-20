"""Every study block is visible on the board, and the task detail has no stray "null" row (DEMO.md gaps 2 and 3)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import argparse
import asyncio
import socket
import sys
import tempfile
import threading
import time

import uvicorn
from playwright.sync_api import sync_playwright, expect

p = argparse.ArgumentParser()
p.add_argument('--source-root', type=Path, default=Path(__file__).resolve().parents[1])
p.add_argument('--screenshots', type=Path, required=True)
args = p.parse_args()
args.screenshots.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(args.source_root / 'src'))
from academic_os.api import create_app  # noqa: E402
from academic_os.connections import Connections  # noqa: E402
from academic_os.config import Settings  # noqa: E402
from academic_os.core import Core  # noqa: E402
from academic_os.db import Database  # noqa: E402
from academic_os.security import Auth  # noqa: E402
from test_connections import MemorySecrets  # noqa: E402  # never the real Credential Manager: these scripts run outside pytest


def serve(core):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(core, connections=Connections(core, core.settings.data_dir / 'config.json', MemorySecrets())), host='127.0.0.1', port=port, log_level='error'))

    def runner():
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as loop:
            loop.run(server.serve())
    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            return server, thread, f'http://127.0.0.1:{port}'
        time.sleep(.05)
    raise AssertionError('test server did not start')


with tempfile.TemporaryDirectory(prefix='board-blocks-') as directory:
    settings = Settings(data_dir=Path(directory), secure_cookies=False)
    core = Core(Database(settings.database_path), settings)
    Auth(core.db, settings).set_password('owner', 'fixture-password-123')
    day = datetime.now(timezone.utc).replace(hour=6, minute=0, second=0, microsecond=0) + timedelta(days=1)
    spans = [(day + timedelta(days=n), day + timedelta(days=n, minutes=60 + 30 * n)) for n in range(3)]
    item = core.create_item({'title': '虚构课程论文 · 分三块写', 'course': 'TEST101', 'kind': 'assignment', 'due_at': (day + timedelta(days=5)).isoformat()})
    change = {'item_id': item['id'], 'expected_version': item['version'], 'start': spans[0][0].isoformat(), 'end': spans[0][1].isoformat(),
              'blocks': [{'start': a.isoformat(), 'end': b.isoformat()} for a, b in spans]}
    core.confirm_draft(core.create_draft([change], 'blocks-fixture')['id'], 'blocks-fixture')
    server, thread, url = serve(core)
    errors = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, height in [(1440, 1000), (390, 844)]:
                context = browser.new_context(viewport={'width': width, 'height': height}, reduced_motion='reduce')
                context.request.post(url + '/api/v1/login', data={'username': 'owner', 'password': 'fixture-password-123'})
                page = context.new_page()
                page.on('pageerror', lambda e: errors.append(str(e)))
                page.goto(url + '/board/task.html?item=' + item['id'])
                page.wait_for_function("()=>window.AcademicServiceView?.state==='ready'&&window.AcademicBoardPreview")
                panel = page.locator('.detail-panel')
                expect(panel.locator('.study-blocks li')).to_have_count(3)
                expect(panel.locator('.study-blocks li').first).to_contain_text('60 分钟')
                expect(panel.locator('.study-blocks li.next')).to_have_count(1)
                expect(panel.locator('dd.study-plan-fact')).to_contain_text('3 个学习块')
                text = panel.inner_text()
                assert 'null' not in text and 'undefined' not in text, text
                page.screenshot(path=str(args.screenshots / f'study-blocks-detail-{width}.png'), full_page=True)
                page.goto(url + '/board/tasks.html')
                page.wait_for_function("()=>window.AcademicServiceView?.state==='ready'&&window.AcademicBoardPreview")
                expect(page.locator('.arranged, .row-state').filter(has_text='已安排 3 块').first).to_be_attached()
                assert page.evaluate('()=>document.documentElement.scrollWidth<=innerWidth')
                context.close()
            browser.close()
        assert not errors, errors
        print('PASS: desktop1440/mobile390 task detail lists all 3 study blocks with next marked, cards show the block count, no stray null row.')
    finally:
        server.should_exit = True
        thread.join(10)
