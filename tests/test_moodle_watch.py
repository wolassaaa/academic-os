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

        self.courses = [{'id': 1, 'fullname': 'DEMO 2020', 'enddate': 0}, {'id': 2, 'fullname': 'DEMO 3030', 'enddate': 0},
                        {'id': 3, 'fullname': 'OLD 1000', 'enddate': now - 400 * DAY}]

    def reply(self, function, form=None):
        form = form or {}
        asked = {int(v) for k, v in form.items() if k.startswith('courseids[')}
        if function == 'core_webservice_get_site_info':
            return {'userid': 7, 'sitename': 'Demo Moodle', 'fullname': 'Demo Student'}
        if function == 'core_enrol_get_users_courses':
            return self.courses
        if function == 'mod_assign_get_assignments':
            return {'courses': [{'id': 1, 'fullname': 'DEMO 2020', 'assignments': self.assignments}] if 1 in asked else []}
        if function == 'mod_quiz_get_quizzes_by_courses':
            return {'quizzes': [q for q in self.quizzes if q['course'] in asked]}
        if function == 'core_calendar_get_action_events_by_timesort':
            # Moodle pages the timeline with limitnum and aftereventid (events sorted by timesort, then id).
            events = sorted(self.events, key=lambda e: (e['timesort'], e['id']))
            after = int(form.get('aftereventid') or 0)
            if after:
                ids = [e['id'] for e in events]
                events = events[ids.index(after) + 1:] if after in ids else []
            return {'events': events[:int(form.get('limitnum') or 50)]}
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
    assert result['notify'] is True
    assert 'revoked_demo_token' not in done.stdout + done.stderr
    # a failed read never looks like "everything was removed" or "everything is new": the next good read is a baseline
    assert 'items' not in json.loads((tmp_path / 'state.json').read_text(encoding='utf-8'))
    assert last(run_script(['run'], fake, tmp_path))['first_run'] is True


def test_check_in_window_is_not_a_change_and_done_timeline_items_are_not_removals(fake, tmp_path):
    fake.events = [e for e in fake.events if e['modulename'] != 'assign']  # report not yet in the timeline window
    run_script(['run'], fake, tmp_path)
    fake.events.append({'id': 900, 'name': 'Reading report is due', 'modulename': 'assign', 'instance': 11,
                        'timesort': fake.assignments[0]['duedate'], 'url': 'https://demo.example/mod/assign/view.php?id=101',
                        'course': {'id': 1, 'fullname': 'DEMO 2020'}, 'action': {'actionable': True}})
    entered = last(run_script(['run'], fake, tmp_path))
    assert entered['changed'] is False and entered['updated'] == []
    fake.events = [e for e in fake.events if e['modulename'] != 'forum']  # forum post done: it leaves the timeline
    done = last(run_script(['run'], fake, tmp_path))
    assert done['changed'] is False and done['removed'] == [] and '消失' not in done['summary']


@pytest.mark.parametrize('function,code', [('mod_quiz_get_quizzes_by_courses', 'dml_read_exception'),
                                           ('core_calendar_get_action_events_by_timesort', 'moodle_exception')])
def test_a_part_that_fails_once_keeps_its_items(fake, tmp_path, function, code):
    run_script(['run'], fake, tmp_path)
    fake.errors[function] = code
    hiccup = last(run_script(['run'], fake, tmp_path))
    assert hiccup['ok'] and hiccup['changed'] is False and hiccup['removed'] == [] and '消失' not in hiccup['summary']
    assert {'quiz:201', 'forum:301'} <= {i['id'] for i in hiccup['upcoming']}
    assert hiccup['warnings'] == [f'{function}:{code}']
    del fake.errors[function]
    back = last(run_script(['run'], fake, tmp_path))
    assert back['added'] == [] and back['changed'] is False


def test_items_of_an_ended_course_drop_silently(fake, tmp_path):
    run_script(['run'], fake, tmp_path)
    fake.courses[0]['enddate'] = int(time.time()) - 60 * DAY  # semester over
    fake.events = [e for e in fake.events if e['course']['id'] != 1]
    result = last(run_script(['run'], fake, tmp_path))
    assert result['removed'] == [] and result['changed'] is False


def test_timeline_is_read_page_by_page(fake, tmp_path):
    base = int(time.time()) + DAY
    fake.events = [{'id': 1000 + n, 'name': f'Forum {n}', 'modulename': 'forum', 'instance': n, 'timesort': base + n * 60,
                    'url': f'https://demo.example/mod/forum/view.php?id={2000 + n}', 'course': {'id': 2, 'fullname': 'DEMO 3030'},
                    'action': {'actionable': True}} for n in range(120)]
    result = last(run_script(['run'], fake, tmp_path))
    assert len([i for i in result['upcoming'] if i['id'].startswith('forum:')]) == 120
    assert not [w for w in result['warnings'] if 'truncated' in w]
    pages = [form for function, form in fake.calls if function == 'core_calendar_get_action_events_by_timesort']
    assert len(pages) == 3 and pages[1]['aftereventid'] == '1049'


def at(due, hours_before):
    return ['--now', str(due - hours_before * 3600)]


def reminder_ids(result):
    return [(r['id'], r['tier']) for r in result['reminders']]


def test_reminders_fire_once_per_tier_and_restart_after_an_extension(fake, tmp_path):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    fake.events = [fake.events[0]]  # only the report, still to do
    first = last(run_script(['run', *at(due, 100)], fake, tmp_path))
    assert first['first_run'] and first['reminders'] == []
    r72 = last(run_script(['run', *at(due, 50)], fake, tmp_path))
    assert reminder_ids(r72) == [('assign:101', 72)] and r72['notify'] is True and r72['changed'] is False
    assert 'Reading report' in r72['summary'] and '提醒' in r72['summary']
    quiet = last(run_script(['run', *at(due, 49)], fake, tmp_path))
    assert quiet['reminders'] == [] and quiet['notify'] is False
    assert reminder_ids(last(run_script(['run', *at(due, 20)], fake, tmp_path))) == [('assign:101', 24)]
    assert reminder_ids(last(run_script(['run', *at(due, 2)], fake, tmp_path))) == [('assign:101', 3)]
    assert last(run_script(['run', *at(due, 1)], fake, tmp_path))['reminders'] == []
    fake.assignments[0]['duedate'] = fake.events[0]['timesort'] = due + 48 * 3600  # extension
    moved = last(run_script(['run', *at(due, 1)], fake, tmp_path))
    assert [i['id'] for i in moved['updated']] == ['assign:101'] and reminder_ids(moved) == [('assign:101', 72)]


def test_machine_off_for_a_while_sends_only_the_current_tier(fake, tmp_path):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    fake.events = [fake.events[0]]
    run_script(['run', *at(due, 100)], fake, tmp_path)
    assert reminder_ids(last(run_script(['run', *at(due, 2)], fake, tmp_path))) == [('assign:101', 3)]


def test_no_reminder_once_submitted_but_remind_when_status_is_unknown(fake, tmp_path):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    fake.events = []  # submitted: the action event is gone from the timeline
    run_script(['run', *at(due, 100)], fake, tmp_path)
    assert last(run_script(['run', *at(due, 20)], fake, tmp_path))['reminders'] == []
    fake.errors['core_calendar_get_action_events_by_timesort'] = 'wsfunctionnotavailable'
    unknown = last(run_script(['run', *at(due, 2)], fake, tmp_path))
    assert reminder_ids(unknown) == [('assign:101', 3)] and '如果已经交了' in unknown['summary']


def test_overdue_reminder_only_when_asked_and_still_to_do(fake, tmp_path):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    fake.events = [fake.events[0]]
    run_script(['run', *at(due, 100)], fake, tmp_path)
    assert last(run_script(['run', *at(due, -1)], fake, tmp_path))['reminders'] == []  # default tiers 72,24,3
    late = last(run_script(['run', '--remind', '72,24,3,0', *at(due, -2)], fake, tmp_path))
    assert reminder_ids(late) == [('assign:101', 0)] and '已过截止' in late['summary']


def test_same_error_is_told_once_a_day_and_recovery_once(fake, tmp_path):
    now = int(time.time())
    run_script(['run', '--now', str(now)], fake, tmp_path)
    bad = 'revoked_demo_token'
    assert last(run_script(['run', '--now', str(now + 3600)], fake, tmp_path, token=bad))['notify'] is True
    again = run_script(['run', '--now', str(now + 7200)], fake, tmp_path, token=bad)
    assert last(again)['notify'] is False and again.returncode == 2
    silent = run_script(['run', '--quiet', '--now', str(now + 7300)], fake, tmp_path, token=bad)
    assert silent.stdout == '' and silent.returncode == 0
    assert last(run_script(['run', '--now', str(now + 3600 + 25 * 3600)], fake, tmp_path, token=bad))['notify'] is True
    back = last(run_script(['run', '--now', str(now + 30 * 3600)], fake, tmp_path))
    assert back['notify'] is True and back['recovered'] == 'invalidtoken' and '恢复' in back['summary']
    assert back['first_run'] is False and back['added'] == []
    assert last(run_script(['run', '--now', str(now + 31 * 3600)], fake, tmp_path))['notify'] is False


def test_quiet_mode_prints_only_what_to_tell(fake, tmp_path):
    first = run_script(['run', '--quiet'], fake, tmp_path)
    assert first.returncode == 0 and first.stdout.startswith('第一次读取 Moodle') and '{' not in first.stdout
    nothing = run_script([], fake, tmp_path)  # no arguments = run --quiet, for schedulers that cannot pass any
    assert nothing.returncode == 0 and nothing.stdout == ''
    nothing = run_script(['run', '--quiet'], fake, tmp_path)
    assert nothing.returncode == 0 and nothing.stdout == ''
    fake.assignments.append({'id': 12, 'cmid': 102, 'name': 'Essay draft', 'duedate': int(time.time()) + 9 * DAY, 'cutoffdate': 0})
    news = run_script(['run', '--quiet'], fake, tmp_path)
    assert '新增：DEMO 2020 · Essay draft' in news.stdout and '接下来' not in news.stdout


def test_state_from_the_first_version_is_not_all_new(fake, tmp_path):
    run_script(['run'], fake, tmp_path)
    state = json.loads((tmp_path / 'state.json').read_text(encoding='utf-8'))
    old = {'checked_at': state['checked_at'], 'items': {k: {f: v[f] for f in ('id', 'todo', 'kind', 'title', 'course', 'due', 'cutoff', 'url')
                                                          if f in v} for k, v in state['items'].items()}}
    (tmp_path / 'state.json').write_text(json.dumps(old), encoding='utf-8')
    result = last(run_script(['run'], fake, tmp_path))
    assert result['first_run'] is False and result['changed'] is False and result['added'] == []


def test_unreadable_state_is_set_aside_not_a_crash(fake, tmp_path):
    (tmp_path / 'state.json').write_text('{"items": ', encoding='utf-8')
    done = run_script(['run'], fake, tmp_path)
    assert done.returncode == 0
    result = last(done)
    assert result['first_run'] is True and 'state_reset' in result['warnings']
    assert list(tmp_path.glob('state.json.broken-*'))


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
