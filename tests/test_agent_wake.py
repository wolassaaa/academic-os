"""#26: agent-neutral pre-run gate (scripts/agent/academic_os_wake.py) against a fake MCP endpoint."""
import importlib.util
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'agent' / 'academic_os_wake.py'
TOKEN = 'aos_test_secret_9f8e7d6c5b4a'


def wake_module():
    spec = importlib.util.spec_from_file_location('academic_os_agent_wake', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeMcp:
    """Answers tools/call with whatever the test queued per tool; records every call."""

    def __init__(self):
        self.replies, self.calls = {}, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                params = body['params']
                fake.calls.append({'auth': self.headers.get('Authorization'), 'name': params['name'], 'arguments': params['arguments']})
                reply = fake.replies[params['name']]
                if isinstance(reply, int):
                    self.send_response(reply)
                    self.end_headers()
                    return
                if isinstance(reply, str):  # a JSON-RPC error whose message the script must not trust
                    payload = {'jsonrpc': '2.0', 'id': body['id'], 'error': {'code': -32000, 'message': reply}}
                else:
                    payload = {'jsonrpc': '2.0', 'id': body['id'], 'result': {'content': [{'type': 'text', 'text': json.dumps(reply)}],
                                                                              'structuredContent': {'result': reply}, 'isError': False}}
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}/mcp'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake():
    server = FakeMcp()
    yield server
    server.close()


def page(cursor=0, high_water=0, items=(), authorizations=()):
    return {'items': list(items), 'cursor': cursor, 'high_water': high_water, 'next_cursor': high_water, 'has_more': False,
            'health': {'authorizations': list(authorizations)}}


def brief(**overrides):
    base = {'date': '2026-12-05', 'health': '正常', 'today_blocks': [], 'due_72h': [], 'missed_checkins': [], 'mail_pending': 0,
            'text': '2026-12-05 学业早报\n今天没有学习块，72 小时内没有截止。'}
    return {**base, **overrides}


def run_script(args, env_extra, home):
    env = {key: value for key, value in os.environ.items() if not key.startswith('ACADEMIC_OS_')}
    env.update({'ACADEMIC_OS_AGENT_HOME': str(home), 'PYTHONIOENCODING': 'utf-8', **env_extra})
    done = subprocess.run([sys.executable, '-I', str(SCRIPT), *args], env=env, capture_output=True, text=True, encoding='utf-8', timeout=60)
    return done


def last_line(stdout):
    return json.loads(stdout.strip().splitlines()[-1])


def test_mail_mode_wakes_on_new_mail_then_stays_quiet(fake):
    wake = wake_module()
    state = {}
    fake.replies['mail_feed'] = page(0, 3, [{'key': 'school:m1'}])
    awake, context = wake.decide(fake.url, TOKEN, state, consumer='openclaw', now=1000)
    assert awake and '新采集' in context
    assert fake.calls[-1]['name'] == 'mail_feed' and fake.calls[-1]['arguments']['consumer'] == 'openclaw'
    assert fake.calls[-1]['auth'] == 'Bearer ' + TOKEN
    assert wake.decide(fake.url, TOKEN, state, consumer='openclaw', now=1060) == (False, None)  # unchanged backlog
    fake.replies['mail_feed'] = page(3, 3)
    assert wake.decide(fake.url, TOKEN, state, consumer='openclaw', now=4000) == (False, None)  # acknowledged
    fake.replies['mail_feed'] = page(3, 3, authorizations=[{'account_id': 'acc', 'state': 'reauthorization_required', 'incident': 'i1'}])
    awake, context = wake.decide(fake.url, TOKEN, state, consumer='openclaw', now=4100)
    assert awake and '重新授权' in context
    assert wake.decide(fake.url, TOKEN, state, consumer='openclaw', now=4200) == (False, None)


def test_unreachable_reminder_is_throttled(fake):
    wake = wake_module()
    state = {}
    dead = 'http://127.0.0.1:1/mcp'
    awake, context = wake.decide(dead, TOKEN, state, now=1000)
    assert awake and '不可达' in context
    assert wake.decide(dead, TOKEN, state, now=1000 + 3600) == (False, None)
    assert wake.decide(dead, TOKEN, state, now=1000 + 7 * 3600)[0] is True
    fake.replies['mail_feed'] = 401  # revoked token: reported once, then throttled like an outage
    state = {}
    awake, context = wake.decide(fake.url, TOKEN, state, now=1000)
    assert awake and 'HTTP 401' in context
    assert wake.decide(fake.url, TOKEN, state, now=1100) == (False, None)


def test_brief_mode_wakes_once_per_day_and_only_with_content(fake):
    wake = wake_module()
    state = {}
    fake.replies['morning_brief'] = brief()
    assert wake.decide(fake.url, TOKEN, state, mode='brief', now=1000) == (False, None)  # quiet day: no model run
    assert fake.calls[-1]['name'] == 'morning_brief'
    missed = [{'item_id': 'it-1', 'title': 'Essay draft', 'start': '2026-12-04T09:00:00+00:00', 'end': '2026-12-04T10:00:00+00:00'}]
    fake.replies['morning_brief'] = brief(date='2026-12-06', missed_checkins=missed, text='2026-12-06 学业早报\n昨天有 1 个学习块还没打卡：Essay draft')
    awake, context = wake.decide(fake.url, TOKEN, state, mode='brief', now=90000)
    assert awake and '学业早报' in context and 'it-1' in context and '2026-12-04T09:00:00+00:00' in context
    assert 'study_block_checkin' in context
    assert wake.decide(fake.url, TOKEN, state, mode='brief', now=90100) == (False, None)  # same day: already sent
    fake.replies['morning_brief'] = brief(date='2026-12-07', health='Google 授权需要修复')
    assert wake.decide(fake.url, TOKEN, state, mode='brief', now=180000)[0] is True  # a health problem is content


def test_brief_mode_wakes_for_overdue_work_that_is_not_submitted(fake):
    wake = wake_module()
    overdue = [{'item_id': 'it-3', 'title': 'Lab report', 'due_at': '2026-12-04T22:00:00+00:00', 'hours_overdue': 6.0}]
    fake.replies['morning_brief'] = brief(overdue=overdue, text='2026-12-05 学业早报\n已逾期未提交：\n- Lab report（无课程）已逾期 6.0 小时')
    awake, context = wake.decide(fake.url, TOKEN, {}, mode='brief', now=1000)
    assert awake and 'Lab report' in context
    fake.replies['morning_brief'] = brief(health='未连接任何来源（Moodle 或邮箱），无法判断有没有截止')
    assert wake.decide(fake.url, TOKEN, {}, mode='brief', now=1000)[0] is True  # "nothing connected" is not a quiet day


def test_cli_prints_gate_line_and_never_the_token(fake, tmp_path):
    fake.replies['mail_feed'] = 'gateway says: bad token ' + TOKEN  # even an echoing server cannot leak it
    done = run_script(['--consumer', 'agent'], {'ACADEMIC_OS_MCP_URL': fake.url, 'ACADEMIC_OS_TOKEN': TOKEN}, tmp_path)
    assert done.returncode == 0, done.stderr
    line = last_line(done.stdout)
    assert line['wakeAgent'] is True and line['context']
    assert TOKEN not in done.stdout + done.stderr
    assert list(tmp_path.glob('*.json'))  # state lives under the configured agent home
    for path in tmp_path.glob('*.json'):
        assert TOKEN not in path.read_text(encoding='utf-8')
    done = run_script([], {'ACADEMIC_OS_MCP_URL': 'http://127.0.0.1:1/mcp', 'ACADEMIC_OS_TOKEN': TOKEN}, tmp_path / 'other')
    assert last_line(done.stdout)['wakeAgent'] is True and TOKEN not in done.stdout + done.stderr


def test_cli_reads_config_file_and_runs_brief(fake, tmp_path):
    fake.replies['morning_brief'] = brief(due_72h=[{'item_id': 'it-2', 'title': 'Lab report', 'due_at': '2026-12-06T12:00:00+00:00'}],
                                          text='2026-12-05 学业早报\n72 小时内截止：\n- Lab report')
    config = tmp_path / 'cfg.json'
    config.write_text(json.dumps({'url': fake.url, 'token': TOKEN, 'consumer': 'qq-bot'}), encoding='utf-8')
    if os.name != 'nt':
        config.chmod(0o600)
    state = tmp_path / 'state' / 'brief.json'
    done = run_script(['--config', str(config), '--mode', 'brief', '--state', str(state)], {}, tmp_path / 'home')
    assert done.returncode == 0, done.stderr
    line = last_line(done.stdout)
    assert line['wakeAgent'] is True and 'Lab report' in line['context']
    assert state.exists() and TOKEN not in done.stdout + done.stderr
    fake.replies['mail_feed'] = page()
    run_script(['--config', str(config)], {}, tmp_path / 'home')
    assert fake.calls[-1]['arguments']['consumer'] == 'qq-bot'  # consumer may come from the config file


def test_missing_settings_and_plain_http_are_refused(tmp_path):
    done = run_script([], {}, tmp_path)
    assert done.returncode != 0 and 'ACADEMIC_OS_MCP_URL' in done.stderr
    done = run_script([], {'ACADEMIC_OS_MCP_URL': 'http://example.test/mcp', 'ACADEMIC_OS_TOKEN': TOKEN}, tmp_path)
    assert done.returncode != 0 and 'https' in done.stderr and TOKEN not in done.stdout + done.stderr


def test_permission_hint_is_platform_specific(tmp_path):
    wake = wake_module()
    path = tmp_path / 'config.json'
    assert 'icacls' in wake.permission_hint(path, 'nt')
    assert 'chmod 600' in wake.permission_hint(path, 'posix')


def test_on_wake_command_gets_context_but_not_the_token(fake, tmp_path):
    fake.replies['mail_feed'] = page(0, 2, [{'key': 'school:m2'}])
    sink = tmp_path / 'context.txt'
    command = f'"{sys.executable}" -c "import os,pathlib; pathlib.Path(r\'{sink}\').write_text(os.environ[\'ACADEMIC_OS_WAKE_CONTEXT\'] + \'|\' + os.environ.get(\'ACADEMIC_OS_TOKEN\', \'-\'), encoding=\'utf-8\')"'
    done = run_script(['--on-wake', command], {'ACADEMIC_OS_MCP_URL': fake.url, 'ACADEMIC_OS_TOKEN': TOKEN}, tmp_path)
    assert done.returncode == 0, done.stderr
    assert last_line(done.stdout)['wakeAgent'] is True
    written = sink.read_text(encoding='utf-8')
    assert '新采集' in written and TOKEN not in written
