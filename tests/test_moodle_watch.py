"""Standalone read-only Moodle watcher for always-on personal agents (scripts/agent/moodle_watch.py), against a fake Moodle."""
import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'agent' / 'moodle_watch.py'
TOKEN = 'demo_moodle_token_5e4d3c2b1a'
DAY = 86400


def watch_module():
    spec = importlib.util.spec_from_file_location('moodle_watch', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeMoodle:
    """Answers /webservice/rest/server.php by wsfunction; records every call (function, flat form)."""

    def __init__(self):
        now = int(time.time())
        self.calls, self.errors = [], {}
        self.assignments = [{'id': 11, 'cmid': 101, 'name': 'Reading report', 'duedate': now + 3 * DAY, 'cutoffdate': 0}]
        self.quizzes = [{'id': 21, 'coursemodule': 201, 'course': 1, 'name': 'Week 5 quiz', 'timeclose': now + 5 * DAY}]
        self.events = [{'id': 900, 'name': 'Reading report is due', 'modulename': 'assign', 'instance': 11, 'timesort': now + 3 * DAY,
                        'url': 'https://demo.example/mod/assign/view.php?id=101', 'course': {'id': 1, 'fullname': 'DEMO 2020'},
                        'action': {'actionable': True}},
                       {'id': 901, 'name': 'Forum post', 'modulename': 'forum', 'instance': 5, 'timesort': now + 6 * DAY,
                        'url': 'https://demo.example/mod/forum/view.php?id=301', 'course': {'id': 2, 'fullname': 'DEMO 3030'},
                        'action': {'actionable': True}}]
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers['Content-Length'])).decode()))
                function = form['wsfunction']
                fake.calls.append((function, form))
                if form.get('wstoken') != TOKEN:
                    reply = {'exception': 'moodle_exception', 'errorcode': 'invalidtoken', 'message': 'Invalid token'}
                elif function in fake.errors:
                    reply = {'exception': 'moodle_exception', 'errorcode': fake.errors[function]}
                else:
                    reply = fake.reply(function)
                data = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.site = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reply(self, function):
        if function == 'core_webservice_get_site_info':
            return {'userid': 7, 'sitename': 'Demo Moodle', 'fullname': 'Demo Student'}
        if function == 'core_enrol_get_users_courses':
            return [{'id': 1, 'fullname': 'DEMO 2020', 'enddate': 0}, {'id': 2, 'fullname': 'DEMO 3030', 'enddate': 0},
                    {'id': 3, 'fullname': 'OLD 1000', 'enddate': int(time.time()) - 400 * DAY}]
        if function == 'mod_assign_get_assignments':
            return {'courses': [{'id': 1, 'fullname': 'DEMO 2020', 'assignments': self.assignments}]}
        if function == 'mod_quiz_get_quizzes_by_courses':
            return {'quizzes': self.quizzes}
        if function == 'core_calendar_get_action_events_by_timesort':
            return {'events': self.events}
        raise AssertionError(function)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake():
    server = FakeMoodle()
    yield server
    server.close()


def run_script(args, fake, home, token=TOKEN):
    env = {k: v for k, v in os.environ.items() if not k.startswith('MOODLE_')}
    env.update({'MOODLE_WATCH_HOME': str(home), 'MOODLE_SITE': fake.site, 'MOODLE_TOKEN': token, 'PYTHONIOENCODING': 'utf-8'})
    return subprocess.run([sys.executable, '-I', str(SCRIPT), *args], env=env, capture_output=True, text=True, encoding='utf-8', timeout=60)


def last(done):
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_run_reports_baseline_then_only_real_changes(fake, tmp_path):
    first = run_script(['run'], fake, tmp_path)
    assert first.returncode == 0, first.stderr
    result = last(first)
    assert result['first_run'] and result['changed']
    ids = [i['id'] for i in result['upcoming']]
    assert ids == ['assign:101', 'quiz:201', 'forum:301']
    report = next(i for i in result['upcoming'] if i['id'] == 'assign:101')
    assert report['todo'] is True and report['course'] == 'DEMO 2020' and report['title'] == 'Reading report'
    # old courses are not asked for; courseids use Moodle's indexed form encoding
    assigns = next(form for function, form in fake.calls if function == 'mod_assign_get_assignments')
    assert {k: v for k, v in assigns.items() if k.startswith('courseids')} == {'courseids[0]': '1', 'courseids[1]': '2'}

    again = last(run_script(['run'], fake, tmp_path))
    assert again['changed'] is False and again['summary'].startswith('Moodle 没有变化')

    fake.assignments[0]['duedate'] += 2 * DAY  # teacher extends the deadline
    fake.events[0]['timesort'] += 2 * DAY
    fake.quizzes.clear()  # quiz hidden
    fake.assignments.append({'id': 12, 'cmid': 102, 'name': 'Essay draft', 'duedate': int(time.time()) + 9 * DAY, 'cutoffdate': 0})
    moved = last(run_script(['run'], fake, tmp_path))
    assert moved['changed'] is True
    assert [i['id'] for i in moved['added']] == ['assign:102']
    assert [i['id'] for i in moved['removed']] == ['quiz:201']
    assert [(i['id'], i['changed']) for i in moved['updated']] == [('assign:101', ['due'])]
    assert '新增 1 项，改动 1 项，消失 1 项' in moved['summary'] and '原来' in moved['summary']


def test_token_never_leaves_the_post_body(fake, tmp_path):
    done = run_script(['run', '--format', 'text'], fake, tmp_path)
    assert done.returncode == 0
    assert TOKEN not in done.stdout + done.stderr
    assert TOKEN not in (tmp_path / 'state.json').read_text(encoding='utf-8')
    assert all(form['wstoken'] == TOKEN for _, form in fake.calls)


def test_only_read_only_functions_can_be_called(fake):
    client = watch_module().Moodle(fake.site, TOKEN)
    with pytest.raises(ValueError):
        client.call('mod_assign_save_submission', {'assignmentid': 11})
    assert fake.calls == []


def test_revoked_token_gives_one_clear_line_and_exit_2(fake, tmp_path):
    done = run_script(['run'], fake, tmp_path, token='revoked_demo_token')
    assert done.returncode == 2
    result = last(done)
    assert result['ok'] is False and result['error'] == 'invalidtoken' and 'login' in result['summary']
    assert 'revoked_demo_token' not in done.stdout + done.stderr
    assert not (tmp_path / 'state.json').exists()  # a failed read never looks like "everything was removed"


def test_school_without_quiz_api_still_reports_assignments(fake, tmp_path):
    fake.errors['mod_quiz_get_quizzes_by_courses'] = 'wsfunctionnotavailable'
    result = last(run_script(['run'], fake, tmp_path))
    assert result['ok'] and result['warnings'] == ['mod_quiz_get_quizzes_by_courses:wsfunctionnotavailable']
    assert 'assign:101' in [i['id'] for i in result['upcoming']]


def test_check_reports_site_and_courses(fake, tmp_path):
    result = last(run_script(['check'], fake, tmp_path))
    assert result == {'ok': True, 'site': 'Demo Moodle', 'user': 'Demo Student', 'courses': 3, 'summary': '已连上 Demo Moodle，3 门课。'}


def test_plain_http_is_refused_except_loopback():
    module = watch_module()
    with pytest.raises(SystemExit):
        module.check_site('http://school.example.edu')
    assert module.check_site('https://school.example.edu/') == 'https://school.example.edu'


def test_login_callback_must_match_this_login():
    module = watch_module()
    site, passport = 'https://school.example.edu', 'demo-passport'
    good = base64.b64encode((hashlib.md5((site + passport).encode()).hexdigest() + ':::' + TOKEN + ':::private').encode()).decode()
    assert module.decode_callback(f'moodlewatch://token={good}/', site, passport) == TOKEN  # Windows trailing slash
    with pytest.raises(SystemExit):
        module.decode_callback(f'moodlewatch://token={good}', site, 'another-passport')
    with pytest.raises(SystemExit):
        module.decode_callback('academicos://token=' + good, site, passport)
