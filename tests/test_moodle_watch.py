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
SURROGATE = 'hsurr:demo_placeholder_77'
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
        self.calls, self.errors, self.requests, self.grade_errors = [], {}, [], {}
        self.assignments = [{'id': 11, 'cmid': 101, 'name': 'Reading report', 'duedate': now + 3 * DAY, 'cutoffdate': 0}]
        self.quizzes = [{'id': 21, 'coursemodule': 201, 'course': 1, 'name': 'Week 5 quiz', 'timeclose': now + 5 * DAY}]
        self.submissions = {11: {'submission': {'status': 'new'}}}
        # gradereport_user_get_grade_items per course id; feedback is HTML as Moodle sends it
        self.grades = {1: [
            {'id': 501, 'itemname': 'Quiz 1 (full mark: 30)', 'itemtype': 'mod', 'graderaw': 25.0, 'gradeformatted': '25.00',
             'grademax': 100.0, 'feedback': '<p>Good work.</p>', 'feedbackformat': 1},
            {'id': 502, 'itemname': 'Reading report', 'itemtype': 'mod', 'graderaw': None, 'gradeformatted': '-',
             'grademax': 20.0, 'feedback': '', 'feedbackformat': 1},
            {'id': 500, 'itemname': None, 'itemtype': 'course', 'graderaw': 25.0, 'gradeformatted': '25.00',
             'grademax': 120.0, 'feedback': None}], 2: []}
        self.events = [{'id': 900, 'name': 'Reading report is due', 'modulename': 'assign', 'instance': 11, 'timesort': now + 3 * DAY,
                        'url': 'https://demo.example/mod/assign/view.php?id=101', 'course': {'id': 1, 'fullname': 'DEMO 2020'},
                        'action': {'actionable': True}},
                       {'id': 901, 'name': 'Forum post', 'modulename': 'forum', 'instance': 5, 'timesort': now + 6 * DAY,
                        'url': 'https://demo.example/mod/forum/view.php?id=301', 'course': {'id': 2, 'fullname': 'DEMO 3030'},
                        'action': {'actionable': True}}]
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.answer('POST', dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers['Content-Length'])).decode())))

            def do_GET(self):
                self.answer('GET', dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query)))

            def answer(self, method, form):
                function = form['wsfunction']
                fake.calls.append((function, form))
                fake.requests.append((method, self.path))
                if form.get('wstoken') not in (TOKEN, SURROGATE):
                    reply = {'exception': 'moodle_exception', 'errorcode': 'invalidtoken', 'message': 'Invalid token'}
                elif function in fake.errors:
                    reply = {'exception': 'moodle_exception', 'errorcode': fake.errors[function]}
                else:
                    reply = fake.reply(function, form)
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

    def reply(self, function, form):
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
        if function == 'mod_assign_get_submission_status':
            assert form['userid'] == '7'
            return {'lastattempt': self.submissions.get(int(form['assignid']), {'submission': {'status': 'new'}})}
        if function == 'gradereport_user_get_grade_items':
            assert form['userid'] == '7'
            course = int(form['courseid'])
            if course in self.grade_errors:
                return {'exception': 'moodle_exception', 'errorcode': self.grade_errors[course]}
            return {'usergrades': [{'courseid': course, 'userid': 7, 'gradeitems': self.grades.get(course, [])}], 'warnings': []}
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
    env = {k: v for k, v in os.environ.items() if not k.startswith('MOODLE_') and not k.lower().endswith('_proxy')}
    env.update({'NO_PROXY': '*', 'MOODLE_WATCH_HOME': str(home), 'MOODLE_SITE': fake.site, 'MOODLE_TOKEN': token, 'PYTHONIOENCODING': 'utf-8'})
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


def grade_lines(result):
    return [line for line in result['summary'].splitlines() if 'Quiz' in line or 'Reading report' in line or '总分' in line]


def test_grades_baseline_then_new_grade_with_feedback_and_feedback_only_change(fake, tmp_path):
    first = last(run_script(['run'], fake, tmp_path))
    assert first['ok'] and first['grades'] == {'added': [], 'updated': [], 'removed': []}  # existing grades are a baseline
    assert '已有 1 项成绩' in first['summary']  # the course total is not counted
    state = json.loads((tmp_path / 'state.json').read_text(encoding='utf-8'))
    quiz = state['grades']['grade:1:501']
    # the full mark in the item's name wins over a grademax of 100
    assert (quiz['score'], quiz['out_of'], quiz['percent'], quiz['feedback']) == (25.0, 30.0, 83.3, 'Good work.')
    assert state['grades']['grade:1:500']['total'] == 'course'
    assert 'grade:1:502' not in state['grades']  # not graded yet, no feedback

    assert last(run_script(['run'], fake, tmp_path))['changed'] is False

    fake.grades[1][1].update(graderaw=0.0, gradeformatted='0.00', feedback='No submission.')  # newly graded, with a reason
    fake.grades[1][2].update(graderaw=25.0, feedback='')  # course total unchanged
    graded = last(run_script(['run'], fake, tmp_path))
    assert graded['changed'] is True
    assert [g['id'] for g in graded['grades']['added']] == ['grade:1:502']
    assert '新出分 1 项' in graded['summary']
    assert any('Reading report' in line and '0/20' in line and 'No submission.' in line for line in graded['summary'].splitlines())

    fake.grades[1][0]['feedback'] = '<p>Good work.</p><p>See rubric &amp; comments.</p>'  # feedback added after the mark
    noted = last(run_script(['run'], fake, tmp_path))
    assert noted['changed'] is True
    assert [(g['id'], g['changed']) for g in noted['grades']['updated']] == [('grade:1:501', ['feedback'])]
    assert any(line.startswith('评语更新：') and 'See rubric & comments.' in line for line in noted['summary'].splitlines())

    fake.grades[1][0].update(graderaw=27.0, gradeformatted='27.00')
    fake.grades[1][2].update(graderaw=27.0, gradeformatted='27.00')
    regraded = last(run_script(['run'], fake, tmp_path))
    assert sorted((g['id'], g['changed']) for g in regraded['grades']['updated']) == [('grade:1:500', ['score']), ('grade:1:501', ['score'])]
    assert '成绩或评语改动 1 项' in regraded['summary']  # the course total is not counted a second time
    total = next(line for line in regraded['summary'].splitlines() if '课程总分' in line and '27' in line)
    assert '不要重复计算' in total


def test_a_course_whose_grades_cannot_be_read_keeps_its_old_grades(fake, tmp_path):
    run_script(['run'], fake, tmp_path)
    fake.grade_errors[1] = 'nopermissions'
    result = last(run_script(['run'], fake, tmp_path))
    assert result['ok'] and result['changed'] is False and result['grades']['removed'] == []
    assert result['warnings'] == ['gradereport_user_get_grade_items:nopermissions']
    assert 'grade:1:501' in json.loads((tmp_path / 'state.json').read_text(encoding='utf-8'))['grades']


def test_state_from_the_version_without_grades_or_submissions_is_not_reported_as_changes(fake, tmp_path):
    run_script(['run'], fake, tmp_path)
    state = json.loads((tmp_path / 'state.json').read_text(encoding='utf-8'))
    for item in state['items'].values():
        item.pop('submitted', None)
        item.pop('submission_status', None)
    (tmp_path / 'state.json').write_text(json.dumps({'checked_at': state['checked_at'], 'items': state['items']}), encoding='utf-8')
    result = last(run_script(['run'], fake, tmp_path))
    assert result['changed'] is False and result['updated'] == [] and result['grades']['added'] == []
    assert '开始读成绩' in result['summary']


def test_submission_status_is_read_compared_and_make_up_is_explained(fake, tmp_path):
    fake.assignments.append({'id': 13, 'cmid': 103, 'name': 'Reading report (Make-up)', 'duedate': int(time.time()) + 4 * DAY, 'cutoffdate': 0})
    fake.assignments.append({'id': 14, 'cmid': 104, 'name': 'Group poster', 'duedate': int(time.time()) + 8 * DAY, 'cutoffdate': 0})
    fake.submissions[14] = {'submission': {'status': 'new'}, 'teamsubmission': {'status': 'submitted'}}  # a group member submitted
    first = last(run_script(['run'], fake, tmp_path))
    items = {i['id']: i for i in first['upcoming']}
    assert items['assign:101']['submitted'] is False and items['assign:101']['submission_status'] == 'new'
    assert items['assign:104']['submitted'] is True
    assert '不代表原作业未交' in next(line for line in first['summary'].splitlines() if 'Make-up' in line)
    assert '不代表原作业未交' not in next(line for line in first['summary'].splitlines() if 'Reading report：' in line)

    fake.submissions[11] = {'submission': {'status': 'submitted'}}
    done = last(run_script(['run'], fake, tmp_path))
    assert [(i['id'], i['changed']) for i in done['updated']] == [('assign:101', ['submitted'])]
    assert '未交 → 已交' in done['summary']


def test_school_without_submission_status_keeps_the_last_known_status(fake, tmp_path):
    fake.submissions[11] = {'submission': {'status': 'submitted'}}
    run_script(['run'], fake, tmp_path)
    fake.errors['mod_assign_get_submission_status'] = 'wsfunctionnotavailable'
    result = last(run_script(['run'], fake, tmp_path))
    assert result['ok'] and result['changed'] is False
    assert result['warnings'] == ['mod_assign_get_submission_status:wsfunctionnotavailable']  # told once, not per assignment
    assert sum(1 for function, _ in fake.calls if function == 'mod_assign_get_submission_status') == 2


def test_surrogate_token_goes_in_the_query_of_a_get(fake, tmp_path):
    done = run_script(['run'], fake, tmp_path, token=SURROGATE)
    assert done.returncode == 0, done.stderr
    assert {method for method, _ in fake.requests} == {'GET'}
    assert all(urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)['wstoken'] == [SURROGATE] for _, path in fake.requests)
    assert SURROGATE not in done.stdout + done.stderr


def test_proxy_settings_in_the_environment_are_followed(fake, monkeypatch):
    for name in [k for k in os.environ if k.lower().endswith('_proxy')]:
        monkeypatch.delenv(name)
    monkeypatch.setenv('HTTP_PROXY', fake.site)  # the fake answers as if it were the proxy
    client = watch_module().Moodle('http://localhost:9', TOKEN)  # nothing listens on port 9
    assert client.call('core_webservice_get_site_info')['sitename'] == 'Demo Moodle'
    assert fake.requests[-1][1].startswith('http://localhost:9/webservice/rest/server.php')
