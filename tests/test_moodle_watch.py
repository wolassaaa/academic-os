"""Standalone read-only Moodle watcher for always-on personal agents (scripts/agent/moodle_watch.py), against a fake Moodle."""
import argparse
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
from datetime import datetime, timezone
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
                data = fake.html.encode() if fake.html else json.dumps(reply).encode()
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
        self.submitted, self.quiz_finished, self.assign_warnings, self.html = set(), set(), [], ''

    def reply(self, function, form=None):
        form = form or {}
        asked = {int(v) for k, v in form.items() if k.startswith('courseids[')}
        if function == 'core_webservice_get_site_info':
            return {'userid': 7, 'sitename': 'Demo Moodle', 'fullname': 'Demo Student'}
        if function == 'core_enrol_get_users_courses':
            return self.courses
        if function == 'mod_assign_get_assignments':
            return {'courses': [{'id': 1, 'fullname': 'DEMO 2020', 'assignments': self.assignments}] if 1 in asked else [],
                    'warnings': self.assign_warnings}
        if function == 'mod_assign_get_submission_status':
            assign_id = int(form['assignid'])
            if assign_id in self.submitted:
                return {'lastattempt': {'submission': {'status': 'submitted'}}}
            return {'lastattempt': self.submissions.get(assign_id, {'submission': {'status': 'new'}})}
        if function == 'mod_quiz_get_user_attempts':
            return {'attempts': [{'state': 'finished'}] if int(form['quizid']) in self.quiz_finished else []}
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


def run_script(args, fake, home, token=TOKEN, **settings):
    env = {k: v for k, v in os.environ.items() if not k.startswith('MOODLE_') and not k.lower().endswith('_proxy')}
    env.update({'NO_PROXY': '*', 'MOODLE_WATCH_HOME': str(home), 'MOODLE_SITE': fake.site, 'MOODLE_TOKEN': token, 'PYTHONIOENCODING': 'utf-8',
                **settings})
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
    # every enrolled course is asked for (an ended course can still have a deadline); Moodle's indexed form encoding
    assigns = next(form for function, form in fake.calls if function == 'mod_assign_get_assignments')
    assert {k: v for k, v in assigns.items() if k.startswith('courseids')} == {'courseids[0]': '1', 'courseids[1]': '2',
                                                                               'courseids[2]': '3'}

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


def quiz_close_event(fake):
    return {'id': 961, 'name': 'Week 5 quiz closes', 'modulename': 'quiz', 'instance': 21, 'eventtype': 'close',
            'timesort': fake.quizzes[0]['timeclose'], 'url': 'https://demo.example/mod/quiz/view.php?id=201',
            'course': {'id': 1, 'fullname': 'DEMO 2020'}, 'action': {'actionable': True}}


@pytest.mark.parametrize('function,code', [('mod_quiz_get_quizzes_by_courses', 'dml_read_exception'),
                                           ('core_calendar_get_action_events_by_timesort', 'moodle_exception')])
def test_a_part_that_fails_once_keeps_its_items(fake, tmp_path, function, code):
    fake.events.append(quiz_close_event(fake))  # Moodle names the timeline event "<quiz> closes"
    run_script(['run'], fake, tmp_path)
    fake.errors[function] = code
    hiccup = last(run_script(['run'], fake, tmp_path))
    assert hiccup['ok'] and hiccup['changed'] is False and hiccup['removed'] == [] and '消失' not in hiccup['summary']
    assert hiccup['updated'] == [] and hiccup['notify'] is False  # the quiz keeps its own title, not the event's
    assert {'quiz:201', 'forum:301'} <= {i['id'] for i in hiccup['upcoming']}
    assert hiccup['warnings'] == [f'{function}:{code}']
    del fake.errors[function]
    back = last(run_script(['run'], fake, tmp_path))
    assert back['added'] == [] and back['changed'] is False and back['notify'] is False


def test_an_ended_course_is_still_watched_and_old_deadlines_drop_silently(fake, tmp_path):
    fake.courses[0]['enddate'] = int(time.time()) - 60 * DAY  # end date already passed, a deadline still ahead
    fake.assignments.append({'id': 13, 'cmid': 103, 'name': 'Old lab', 'duedate': int(time.time()) - 20 * DAY, 'cutoffdate': 0})
    first = last(run_script(['run'], fake, tmp_path))
    assert 'assign:101' in {i['id'] for i in first['upcoming']}
    state = json.loads((tmp_path / 'state.json').read_text(encoding='utf-8'))
    assert 'assign:101' in state['items'] and 'assign:103' in state['items']
    later = int(time.time()) + 15 * DAY  # Old lab is now more than 30 days past: dropped, never "gone"
    result = last(run_script(['run', '--now', str(later)], fake, tmp_path))
    assert result['removed'] == [] and '消失' not in result['summary']
    state = json.loads((tmp_path / 'state.json').read_text(encoding='utf-8'))
    assert 'assign:103' not in state['items'] and 'assign:101' in state['items']


def test_each_deadline_of_an_activity_is_its_own_item_and_opens_is_never_a_deadline(fake, tmp_path):
    now = int(time.time())
    fake.quizzes.clear()
    fake.errors['mod_quiz_get_quizzes_by_courses'] = 'wsfunctionnotavailable'
    workshop = {'modulename': 'workshop', 'instance': 5, 'url': 'https://demo.example/mod/workshop/view.php?id=501',
                'course': {'id': 2, 'fullname': 'DEMO 3030'}, 'action': {'actionable': True}}
    quiz = {'modulename': 'quiz', 'instance': 21, 'url': 'https://demo.example/mod/quiz/view.php?id=201',
            'course': {'id': 1, 'fullname': 'DEMO 2020'}, 'action': {'actionable': True}}
    fake.events = [dict(workshop, id=950, name='Peer review submission closes', eventtype='closesubmission', timesort=now - DAY),
                   dict(workshop, id=951, name='Peer review assessment closes', eventtype='closeassessment', timesort=now + 5 * DAY),
                   dict(quiz, id=960, name='Week 5 quiz opens', eventtype='open', timesort=now - 3600),
                   dict(quiz, id=961, name='Week 5 quiz closes', eventtype='close', timesort=now + 2 * DAY)]
    run_script(['run', '--now', str(now)], fake, tmp_path)
    result = last(run_script(['run', '--now', str(now + 2 * DAY + 3600)], fake, tmp_path))
    tiers = {(r['id'], r['tier']) for r in result['reminders']}
    assert ('workshop:501:closeassessment', 72) in tiers
    state = json.loads((tmp_path / 'state.json').read_text(encoding='utf-8'))
    assert state['items']['quiz:201']['due'] == now + 2 * DAY and state['items']['quiz:201']['title'] == 'Week 5 quiz closes'
    assert state['items']['workshop:501:closesubmission']['due'] == now - DAY


def test_an_expected_completion_date_is_not_a_deadline_of_its_own(fake, tmp_path):
    due, forum_due = fake.assignments[0]['duedate'], fake.events[1]['timesort']
    fake.quizzes.clear()
    report, forum = fake.events
    # The teacher's "expect completed on" date: Moodle puts it in the timeline as its own action event.
    fake.events = [report, dict(report, id=902, name='Reading report should be completed', eventtype='expectcompletionon',
                                timesort=due - 2 * DAY),
                   forum, dict(forum, id=903, name='Forum post should be completed', eventtype='expectcompletionon',
                               timesort=forum_due - DAY)]
    first = last(run_script(['run', *at(due, 100)], fake, tmp_path))
    upcoming = {i['id']: i for i in first['upcoming']}
    assert set(upcoming) == {'assign:101', 'forum:301'}
    assert upcoming['assign:101']['due'] == due and upcoming['forum:301']['due'] == forum_due  # the real date wins
    assert upcoming['forum:301']['title'] == 'Forum post'
    fake.errors['core_calendar_get_action_events_by_timesort'] = 'moodle_exception'
    hiccup = last(run_script(['run', *at(due, 99)], fake, tmp_path))
    assert hiccup['removed'] == [] and hiccup['added'] == []
    del fake.errors['core_calendar_get_action_events_by_timesort']
    fake.events = []  # completed: both events leave the timeline
    done = last(run_script(['run', *at(due, 98)], fake, tmp_path))
    assert done['removed'] == [] and done['added'] == [] and '消失' not in done['summary']


def test_a_graders_deadline_is_not_homework(fake, tmp_path):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    # A TA sees "due to be graded" in the timeline; it says nothing about the TA's own homework.
    fake.events = [dict(fake.events[0], id=904, name='Reading report is due to be graded', eventtype='gradingdue',
                        timesort=due + 7 * DAY)]
    first = last(run_script(['run', *at(due, 100)], fake, tmp_path))
    assert [(i['id'], i['todo'], i['due']) for i in first['upcoming']] == [('assign:101', False, due)]


def test_only_course_api_items_can_disappear():
    module = watch_module()
    assert module.removable('assign:101') and module.removable('quiz:201')
    assert not module.removable('assign:101:closesubmission') and not module.removable('forum:301')
    assert not module.removable('event:900')


def test_a_course_warning_keeps_that_courses_items(fake, tmp_path):
    run_script(['run'], fake, tmp_path)
    fake.assign_warnings = [{'item': 'course', 'itemid': 1, 'warningcode': '1', 'message': 'No access rights in module context'}]
    saved = list(fake.assignments)
    fake.assignments.clear()
    result = last(run_script(['run'], fake, tmp_path))
    assert result['removed'] == [] and 'assign:101' in {i['id'] for i in result['upcoming']}
    assert 'mod_assign_get_assignments:course 1:1' in result['warnings']
    # Also in the timeline ("Reading report is due"): the warning is not a change of title, nor is the recovery.
    assert result['updated'] == [] and result['notify'] is False
    fake.assign_warnings, fake.assignments[:] = [], saved
    back = last(run_script(['run'], fake, tmp_path))
    assert back['updated'] == [] and back['notify'] is False


@pytest.mark.parametrize('broken', ['quiz_api', 'course_warning'])
def test_an_item_that_left_a_complete_timeline_is_not_still_to_do(fake, tmp_path, broken):
    # The course API could not be read this time (no quiz API at this school, or a warning for one course), but the
    # timeline was read completely and no longer lists the item: it was finished or submitted. Its reminder must
    # not say plainly "still to do"; the school's record is asked, or the reminder says it may not apply.
    if broken == 'quiz_api':
        fake.errors['mod_quiz_get_quizzes_by_courses'] = 'wsfunctionnotavailable'
        fake.assignments.clear()
        fake.events = [quiz_close_event(fake)]
        due = fake.quizzes[0]['timeclose']
    else:
        fake.quizzes.clear()
        fake.events = [fake.events[0]]
        due = fake.assignments[0]['duedate']
    run_script(['run', *at(due, 100)], fake, tmp_path)
    fake.events = []
    fake.quiz_finished.add(21)
    fake.submitted.add(11)
    if broken == 'course_warning':
        fake.assign_warnings = [{'item': 'course', 'itemid': 1, 'warningcode': '1', 'message': 'No access rights'}]
        fake.assignments.clear()
    for hours in (20, 2, -5):
        result = last(run_script(['run', '--remind', '72,24,3,0', *at(due, hours)], fake, tmp_path))
        assert [r for r in result['reminders'] if r['basis'] == 'known'] == []
        assert all('如果已经交了' in line for line in result['summary'].splitlines() if line.startswith('提醒'))


def test_an_expected_completion_date_never_adds_a_deadline_next_to_a_workshops_own(fake, tmp_path):
    now = int(time.time())
    fake.quizzes.clear()
    fake.assignments.clear()
    workshop = {'modulename': 'workshop', 'instance': 5, 'url': 'https://demo.example/mod/workshop/view.php?id=501',
                'course': {'id': 2, 'fullname': 'DEMO 3030'}, 'action': {'actionable': True}}
    fake.events = [dict(workshop, id=950, name='Peer review submission closes', eventtype='closesubmission', timesort=now + 6 * DAY),
                   dict(workshop, id=951, name='Peer review assessment closes', eventtype='closeassessment', timesort=now + 10 * DAY),
                   dict(workshop, id=952, name='Peer review should be completed', eventtype='expectcompletionon', timesort=now + 4 * DAY)]
    first = last(run_script(['run', '--now', str(now)], fake, tmp_path))
    assert {i['id'] for i in first['upcoming']} == {'workshop:501:closesubmission', 'workshop:501:closeassessment'}
    result = last(run_script(['run', '--now', str(now + 4 * DAY - 20 * 3600)], fake, tmp_path))
    assert reminder_ids(result) == [('workshop:501:closesubmission', 72)]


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


def test_no_reminder_once_the_school_says_submitted(fake, tmp_path):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    fake.events = []  # submitted: the action event is gone from the timeline
    fake.submitted.add(11)
    run_script(['run', *at(due, 100)], fake, tmp_path)
    assert last(run_script(['run', *at(due, 20)], fake, tmp_path))['reminders'] == []
    checks = [f for f, _ in fake.calls if f == 'mod_assign_get_submission_status']
    assert len(checks) >= 1  # submission status read from the school
    fake.errors['core_calendar_get_action_events_by_timesort'] = 'wsfunctionnotavailable'
    assert last(run_script(['run', *at(due, 2)], fake, tmp_path))['reminders'] == []  # the seen submission is kept


def test_gone_from_the_timeline_but_not_submitted_still_reminds_with_a_note(fake, tmp_path):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    # e.g. completion "view": opening the page removes the event without a submission. Moodle also leaves an activity
    # out of the timeline when you are not a student in that course (a TA) or marked it complete yourself, so the
    # reminder says why it may not apply.
    fake.events = []
    run_script(['run', *at(due, 100)], fake, tmp_path)
    result = last(run_script(['run', *at(due, 20)], fake, tmp_path))
    assert reminder_ids(result) == [('assign:101', 24)] and result['reminders'][0]['basis'] == 'absent'
    assert '不在 Moodle 的“需要处理”时间线里' in result['summary'] and '如果已经交了' not in result['summary']


def test_remind_with_a_note_when_the_submission_cannot_be_read(fake, tmp_path):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    fake.events = []
    fake.errors['mod_assign_get_submission_status'] = 'wsfunctionnotavailable'
    run_script(['run', *at(due, 100)], fake, tmp_path)
    unknown = last(run_script(['run', *at(due, 20)], fake, tmp_path))
    assert reminder_ids(unknown) == [('assign:101', 24)] and '如果已经交了' in unknown['summary']
    assert 'mod_assign_get_submission_status:wsfunctionnotavailable' in unknown['warnings']


def test_a_finished_quiz_attempt_stops_its_reminders(fake, tmp_path):
    close = fake.quizzes[0]['timeclose']
    fake.events = []
    run_script(['run', *at(close, 100)], fake, tmp_path)
    fake.quiz_finished.add(21)
    assert last(run_script(['run', *at(close, 20)], fake, tmp_path))['reminders'] == []


def test_reminders_continue_from_the_last_good_read_while_moodle_fails(fake, tmp_path):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    fake.events = [fake.events[0]]
    run_script(['run', *at(due, 100)], fake, tmp_path)
    cut_off = run_script(['run', '--quiet', *at(due, 20)], fake, tmp_path, token='revoked_demo_token')
    assert cut_off.returncode == 0 and '令牌已失效' in cut_off.stdout
    assert 'Reading report' in cut_off.stdout and '读到的数据提醒' in cut_off.stdout
    again = run_script(['run', '--quiet', *at(due, 19)], fake, tmp_path, token='revoked_demo_token')
    assert again.stdout == '' and again.stderr == ''
    late = run_script(['run', '--quiet', *at(due, 2)], fake, tmp_path, token='revoked_demo_token')
    assert 'Reading report' in late.stdout and '令牌已失效' not in late.stdout  # error told once a day, tiers go on


def test_a_temporary_problem_is_told_only_after_three_hours(fake, tmp_path):
    now = int(time.time())
    run_script(['run', '--now', str(now)], fake, tmp_path)
    fake.html = '<html>Site maintenance</html>'
    for hours in (1, 2):
        quiet = run_script(['run', '--quiet', '--now', str(now + hours * 3600)], fake, tmp_path)
        assert quiet.stdout == '' and quiet.returncode == 0
    told = run_script(['run', '--quiet', '--now', str(now + 4 * 3600 + 1)], fake, tmp_path)
    assert '无法识别' in told.stdout and '已持续约 3 小时' in told.stdout
    fake.html = ''
    assert '恢复' in run_script(['run', '--quiet', '--now', str(now + 5 * 3600)], fake, tmp_path).stdout


def test_temporary_problems_that_alternate_are_one_outage(tmp_path, capsys):
    # A school site going down often answers "unreachable" and a maintenance page in turn.
    module = watch_module()
    args = argparse.Namespace(quiet=True, empty_output='', format='json')
    path, start, told = tmp_path / 'state.json', 1_800_000_000, []
    for step in range(10):  # every 30 minutes for 4.5 hours
        code = 'unreachable' if step % 2 == 0 else 'bad_response'
        now = datetime.fromtimestamp(start + step * 1800, timezone.utc)
        module.failure(module.MoodleError(code), module.read_state(path, []), path, now, [72, 24, 3], timezone.utc, args)
        told.append(capsys.readouterr().out)
    assert not any(told[:6]) and '已持续约 3 小时' in told[6] and not any(told[7:])


def test_an_item_hidden_for_a_while_does_not_repeat_a_tier(fake, tmp_path):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    fake.events = [fake.events[0]]
    run_script(['run', *at(due, 100)], fake, tmp_path)
    assert reminder_ids(last(run_script(['run', *at(due, 50)], fake, tmp_path))) == [('assign:101', 72)]
    hidden, event = fake.assignments.pop(), fake.events.pop()  # the teacher hides the assignment for a moment
    assert [i['id'] for i in last(run_script(['run', *at(due, 49)], fake, tmp_path))['removed']] == ['assign:101']
    fake.assignments.append(hidden)
    fake.events.append(event)
    back = last(run_script(['run', *at(due, 48)], fake, tmp_path))
    assert [i['id'] for i in back['added']] == ['assign:101'] and back['reminders'] == []


@pytest.mark.parametrize('setting,value,text', [('MOODLE_SITE', 'http://school.example.edu', 'https://'),
                                                ('MOODLE_UTC_OFFSET', '8 hours', '+08:00'),
                                                ('MOODLE_UTC_OFFSET', '+80', '+08:00'),
                                                ('MOODLE_UTC_OFFSET', '+24:00', '+08:00'),
                                                ('MOODLE_UTC_OFFSET', '+08:60', '+08:00')])
def test_quiet_mode_tells_a_settings_mistake_like_any_other_error(fake, tmp_path, setting, value, text):
    now = int(time.time())
    first = run_script(['run', '--quiet', '--now', str(now)], fake, tmp_path, **{setting: value})
    assert first.returncode == 0 and first.stderr == '' and text in first.stdout
    again = run_script(['run', '--quiet', '--now', str(now + 3600)], fake, tmp_path, **{setting: value})
    assert again.returncode == 0 and again.stdout == '' and again.stderr == ''  # told once a day
    loud = run_script(['run', '--now', str(now + 7200)], fake, tmp_path, **{setting: value})
    assert loud.returncode == 2 and last(loud)['ok'] is False and loud.stderr == ''


@pytest.mark.parametrize('remind', ['72,-1', '72,24h'])
def test_quiet_mode_tells_a_bad_remind_value_and_keeps_reminding(fake, tmp_path, remind):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    fake.events = [fake.events[0]]
    run_script(['run', *at(due, 100)], fake, tmp_path)
    told = run_script(['run', '--quiet', '--remind', remind, *at(due, 20)], fake, tmp_path)
    assert told.returncode == 0 and told.stderr == ''
    assert '--remind' in told.stdout and 'Reading report' in told.stdout  # default tiers from the last good read
    again = run_script(['run', '--quiet', '--remind', remind, *at(due, 19)], fake, tmp_path)
    assert again.returncode == 0 and again.stdout == '' and again.stderr == ''  # told once a day


def test_a_failed_print_does_not_lose_the_news(fake, tmp_path, monkeypatch, capsys):
    run_script(['run'], fake, tmp_path)
    before = (tmp_path / 'state.json').read_text(encoding='utf-8')
    fake.assignments.append({'id': 12, 'cmid': 102, 'name': 'Essay draft', 'duedate': int(time.time()) + 9 * DAY, 'cutoffdate': 0})
    module = watch_module()
    for key, value in {'MOODLE_WATCH_HOME': str(tmp_path), 'MOODLE_SITE': fake.site, 'MOODLE_TOKEN': TOKEN}.items():
        monkeypatch.setenv(key, value)

    def broken_pipe(result, args):
        raise BrokenPipeError

    monkeypatch.setattr(module, 'emit', broken_pipe)
    assert module.main(['run']) == 3
    assert (tmp_path / 'state.json').read_text(encoding='utf-8') == before
    assert 'internal' in capsys.readouterr().out and (tmp_path / 'moodle-watch-error.log').is_file()
    again = last(run_script(['run'], fake, tmp_path))
    assert [i['id'] for i in again['added']] == ['assign:102']


def test_a_second_run_while_one_holds_the_lock_stays_silent(fake, tmp_path):
    run_script(['run'], fake, tmp_path)
    (tmp_path / 'state.json.lock').write_text('', encoding='utf-8')
    fake.assignments.append({'id': 12, 'cmid': 102, 'name': 'Essay draft', 'duedate': int(time.time()) + 9 * DAY, 'cutoffdate': 0})
    skipped = run_script(['run', '--quiet'], fake, tmp_path)
    assert skipped.stdout == '' and skipped.returncode == 0
    (tmp_path / 'state.json.lock').unlink()
    assert 'Essay draft' in run_script(['run', '--quiet'], fake, tmp_path).stdout


def test_owner_can_mark_an_item_done(fake, tmp_path):
    due = fake.assignments[0]['duedate']
    fake.quizzes.clear()
    fake.events = [fake.events[0]]
    run_script(['run', *at(due, 100)], fake, tmp_path)
    assert last(run_script(['done', 'assign:101'], fake, tmp_path))['ok'] is True
    assert last(run_script(['run', *at(due, 20)], fake, tmp_path))['reminders'] == []
    run_script(['done', 'assign:101', '--undo'], fake, tmp_path)
    assert reminder_ids(last(run_script(['run', *at(due, 2)], fake, tmp_path))) == [('assign:101', 3)]


def test_empty_output_for_schedulers_that_need_a_silent_marker(fake, tmp_path):
    run_script(['run'], fake, tmp_path)
    quiet = run_script(['run', '--quiet', '--empty-output', 'NO_REPLY'], fake, tmp_path)
    assert quiet.stdout.strip() == 'NO_REPLY' and quiet.stderr == ''


def test_a_broken_state_file_falls_back_to_the_backup(fake, tmp_path):
    run_script(['run'], fake, tmp_path)
    run_script(['run'], fake, tmp_path)  # second save leaves a .bak
    assert (tmp_path / 'state.json.bak').is_file()
    (tmp_path / 'state.json').write_text('{"items": ', encoding='utf-8')
    result = last(run_script(['run'], fake, tmp_path))
    assert result['first_run'] is False and result['added'] == [] and 'state_from_backup' in result['warnings']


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


def test_the_saved_token_file_is_readable_only_by_its_owner(tmp_path):
    module = watch_module()
    path = tmp_path / 'private' / 'config.json'
    assert module.write_private(path, '{"token": "demo"}') is True
    assert json.loads(path.read_text(encoding='utf-8')) == {'token': 'demo'}
    if os.name == 'nt':
        acl = subprocess.run(['icacls', str(path)], capture_output=True, text=True).stdout.replace(str(path), '')
        entries = [
            line.strip()
            for line in acl.splitlines()
            if ':(' in line and not line.strip().startswith('Mandatory Label\\')
        ]
        non_owner = [e for e in entries if e != 'OWNER RIGHTS:(F)']
        assert len(non_owner) == 1 and non_owner[0].endswith(':(F)')  # only the owner; nothing inherited from the folder
    else:
        assert path.stat().st_mode & 0o777 == 0o600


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
