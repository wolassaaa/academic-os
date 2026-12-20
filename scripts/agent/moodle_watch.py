#!/usr/bin/env python3
"""Read-only Moodle watcher for a personal agent that has its own always-on cloud computer (Meta Muse, etc.).

Standard library only, Python 3.8+, Linux / macOS / Windows, one file. It does not need Academic OS: the agent
copies this file into its cloud computer, keeps the Moodle token in its own credential store and runs
``python3 moodle_watch.py run`` on a schedule. Mail is left to the agent's own mail connector.

Commands
  login   (on your own computer, once) sign in through the school's normal browser login and receive a Moodle
          mobile-app token. Windows registers a temporary ``moodlewatch://`` handler; elsewhere use --paste.
  check   call core_webservice_get_site_info once and report the site and course count.
  run     read courses, assignments (with your own submission status), quizzes, the "needs action" timeline and
          your grades with the teacher's feedback, compare with the previous run and print what was added,
          changed or removed, new grades, the deadline reminders that are due now, and what is due in
          the next --days days.
  done    mark an item as done yourself (``done assign:101``; ``--undo`` to take it back): no more reminders for it.

Submission status is read for you, per assignment. In a group assignment a group member's submission counts. A
separate late / make-up assignment is its own item and is usually empty, which says nothing about the main one.
Grades are read per course; the grade or the teacher's feedback changing both count as a change, and the first run
that reads grades only records them. Course and category totals are marked as totals so nobody counts them twice.
A full mark written in the item's name, like "(full mark: 30)", wins over Moodle's maximum for the percentage.

Deadlines: assignment due dates, quiz close times, and timeline events of type due / close / closesubmission /
closeassessment. "Opens" events and a grader's "due to be graded" events are never deadlines. A workshop's
submission and assessment deadlines are separate items, so one does not hide the other. Other action events, such
as a teacher's "expect completed on" date, are not deadlines of their own: they mark the activity as still to do and
date it only when nothing else does. Items whose deadline is more than 30 days past are dropped quietly.

Reminders (run --remind, default 72,24,3 hours; add 0 for one "past due, still to do" note): each item gets each
tier at most once per due date, also when it was hidden for a while; an extension starts the ladder again. Before a
tier is sent for an item that is not in Moodle's "needs action" timeline, the school's own record is asked once
(assignment submission status, finished quiz attempts); submitted means no reminder. Not submitted still reminds,
with a note: Moodle also leaves out activities you marked complete or are not a student in. When the record cannot
be read, the reminder goes out with a note too, because a missed deadline costs more than an extra message. After a
computer was off, only the current tier is sent, never a burst of old ones. While Moodle cannot be read, reminders
continue from the last good read, marked as such. ``done <id>`` stops reminders for an item whatever Moodle says.
All of this lives in the state file.

Output: the last line of check and run is one JSON object (except run --quiet). ``notify`` says whether there is
something to tell the owner (a change, a reminder, a new error, or a recovery). The same error is told once per 24
hours; a temporary one (school site unreachable or a maintenance page, in any mix) only after it has lasted 3 hours.
``run --quiet`` prints only the Chinese text to tell and nothing otherwise (or --empty-output, e.g. NO_REPLY), never
writes to stderr, and exits 0 for every known error, a settings mistake (no https site, bad utc_offset, broken
config file, bad --remind) included: use it with schedulers that forward a script's output verbatim without a
model (Hermes ``--no-agent`` jobs, OpenClaw command payloads, plain cron plus a mailer). Running the file with no
arguments is the same as ``run --quiet``. An unexpected internal error prints one fixed line and exits 3; details go
to moodle-watch-error.log next to the state file.

Settings, first found wins for each value:
  site / token  environment MOODLE_SITE and MOODLE_TOKEN, then the JSON config file
  config file   --config, then $MOODLE_WATCH_HOME/config.json (default ~/.moodle-watch/config.json)
                {"site": "https://school.example.edu", "token": "...", "utc_offset": "+08:00"}
  state file    --state, then $MOODLE_WATCH_HOME/state.json (a .bak copy and a .lock file sit next to it)

Network: the usual proxy environment (HTTPS_PROXY, NO_PROXY, ...) is followed, for cloud computers that reach the
internet only through a proxy.

Only the read-only web-service functions in READ_ONLY are ever called. The token itself is a full Moodle app
token, so keep it in a credential store, never in chat or Git, and revoke it from Moodle's "Security keys" page
when you stop. The token is sent only in the POST body; it is never printed by run/check, logged, or stored in
the state file. One exception: a credential-store placeholder starting with ``hsurr:`` (Muse's surrogate, swapped
for the real token on the way out, but only in the URL) is sent as the ``wstoken`` query parameter of a GET.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import http.client
import json
import os
import re
import secrets
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

READ_ONLY = frozenset({
    'core_webservice_get_site_info', 'core_enrol_get_users_courses', 'mod_assign_get_assignments',
    'mod_quiz_get_quizzes_by_courses', 'core_calendar_get_action_events_by_timesort',
    'mod_assign_get_submission_status', 'mod_quiz_get_user_attempts', 'gradereport_user_get_grade_items',
})
OPTIONAL = {'mod_quiz_get_quizzes_by_courses', 'core_calendar_get_action_events_by_timesort',
            'mod_assign_get_submission_status', 'mod_quiz_get_user_attempts', 'gradereport_user_get_grade_items'}
FATAL = {'invalidtoken', 'accessexception', 'unreachable'}
SURROGATE_PREFIX = 'hsurr:'  # Muse's credential store swaps it for the real token, but only in the request URL
SCHEME = 'moodlewatch'
ERRORS = {
    'invalidtoken': '令牌已失效或被撤销，请在自己电脑上重新运行 login，再把新令牌交给 Agent。',
    'accessexception': '学校拒绝了这个令牌，请重新运行 login。',
    'webservice_access_exception': '学校没有为这个账号开放手机 App 接口。',
    'servicenotavailable': '学校没有开放 Moodle 手机 App 服务。',
    'unreachable': '连不上学校的 Moodle，可能是网络或学校站点暂时不可用，稍后会再试。',
    'bad_response': '学校返回了无法识别的内容，可能是维护页或登录页。',
    'not_configured': '缺少 MOODLE_SITE 或 MOODLE_TOKEN。',
    'bad_site': 'MOODLE_SITE 必须是完整的 https:// 学校站点地址，例如 https://school.example.edu',
    'bad_offset': 'utc_offset 写成 +08:00 这样的格式',
    'bad_config': '配置文件 config.json 不是有效的 JSON，请检查它的格式。',
    'bad_remind': '--remind 写成 72,24,3 这样不小于 0 的小时数，0 表示截止后还没交时提醒一次。这次先按默认的 72,24,3 提醒。',
}
# Temporary problems are told only after they have lasted this long; everything else is told at once.
TRANSIENT = {'unreachable', 'bad_response'}
TRANSIENT_GRACE_SECONDS = 3 * 3600
ERROR_REPEAT_SECONDS = 86400
# "todo" is not compared: it flips when an item enters the timeline window or is submitted, neither is news.
COMPARED = ('title', 'course', 'due', 'cutoff', 'submitted')
GRADE_COMPARED = ('score', 'feedback')
GRADE_FORMAT = 1  # state files without this marker (older versions) record grades as a baseline first
FULL_MARK = re.compile(r'(?:full\s*marks?|满分)\s*[:：=]?\s*(\d+(?:\.\d+)?)', re.I)
MAKE_UP = re.compile(r'make[\s_-]?up|\blate\b|补交', re.I)
# Only items read from the course APIs can "disappear"; timeline-only items leave the timeline when done or past.
COURSE_API_KEY = re.compile(r'(assign|quiz):\d+')
OPEN_EVENTS = ('open',)  # open, opensubmission, openassessment: when something starts, never a deadline
GRADER_EVENTS = {'gradingdue'}  # a teacher's or TA's grading date, not the owner's homework
MAIN_EVENTS = {'', 'due', 'close'}  # these merge with the course-API item of the same activity
OWN_EVENTS = {'closesubmission', 'closeassessment'}  # a second deadline of the same activity: its own item
DEFAULT_OFFSET = '+08:00'
WEEKDAYS = '一二三四五六日'
STATE_VERSION = 2
DEFAULT_TIERS = '72,24,3'
TIMELINE_PAGE = 50
TIMELINE_PAGES = 20
AGE_LIMIT_SECONDS = 30 * 86400  # deadlines further in the past are dropped quietly
OVERDUE_HOURS = 48  # tier 0 is sent only while the item is at most this late
CALL_TIMEOUT = 30


class MoodleError(RuntimeError):
    def __init__(self, code, function=''):
        super().__init__(code)
        self.code, self.function = code, function


class BadSetting(SystemExit):
    """A setting the owner has to fix. login and check stop with the message; run tells it like any other error."""

    def __init__(self, error):
        super().__init__(ERRORS[error])  # SystemExit.code is the message printed when it ends login or check
        self.error = error


def home():
    return Path(os.environ.get('MOODLE_WATCH_HOME') or Path.home() / '.moodle-watch')


def check_site(site):
    parts = urllib.parse.urlsplit(site or '')
    loopback = parts.hostname in {'127.0.0.1', 'localhost', '::1'}
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or \
            not (parts.scheme == 'https' or (parts.scheme == 'http' and loopback)):
        raise BadSetting('bad_site')
    return site.rstrip('/')


def load_settings(config=None):
    path = Path(config).expanduser() if config else home() / 'config.json'
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except ValueError:
            raise BadSetting('bad_config') from None
        if not isinstance(data, dict):
            raise BadSetting('bad_config')
    site = os.environ.get('MOODLE_SITE') or data.get('site')
    token = os.environ.get('MOODLE_TOKEN') or data.get('token')
    offset = os.environ.get('MOODLE_UTC_OFFSET') or data.get('utc_offset') or DEFAULT_OFFSET
    return site, token, parse_offset(offset)


def parse_offset(text):
    match = re.fullmatch(r'([+-])(\d{1,2}):?(\d{2})?', str(text).strip())
    if not match or int(match.group(2)) > 23 or int(match.group(3) or 0) > 59:
        raise BadSetting('bad_offset')
    sign = -1 if match.group(1) == '-' else 1
    return timezone(sign * timedelta(hours=int(match.group(2)), minutes=int(match.group(3) or 0)))


def flatten(params, prefix=''):
    """Moodle's REST form encoding: courseids[0]=1&courseids[1]=2."""
    pairs = []
    for key, value in params.items():
        name = f'{prefix}[{key}]' if prefix else str(key)
        if isinstance(value, dict):
            pairs += flatten(value, name)
        elif isinstance(value, (list, tuple)):
            pairs += flatten(dict(enumerate(value)), name)
        else:
            pairs.append((name, int(value) if isinstance(value, bool) else value))
    return pairs


class Moodle:
    def __init__(self, site, token, interval=0.2, opener=None, budget=240):
        if not token:
            raise MoodleError('not_configured')
        self.endpoint = check_site(site) + '/webservice/rest/server.php'
        self.token, self.interval, self.last = token, interval, 0.0
        self.deadline = time.monotonic() + budget  # the whole run must end before a scheduler's timeout
        # The default opener follows HTTPS_PROXY / NO_PROXY, which cloud computers behind a proxy need.
        self.opener = opener or urllib.request.build_opener()

    def call(self, function, params=None):
        if function not in READ_ONLY:
            raise ValueError(f'not a read-only function: {function}')
        query = urllib.parse.urlencode(flatten(params or {}) + [
            ('wstoken', self.token), ('wsfunction', function), ('moodlewsrestformat', 'json')])
        wait = self.interval - (time.monotonic() - self.last)
        if wait > 0:
            time.sleep(wait)
        headers = {'Connection': 'close', 'User-Agent': 'moodle-watch/1'}
        if self.token.startswith(SURROGATE_PREFIX):
            request = urllib.request.Request(self.endpoint + '?' + query, headers=headers)
        else:
            request = urllib.request.Request(self.endpoint, data=query.encode(), headers=dict(
                headers, **{'Content-Type': 'application/x-www-form-urlencoded'}))
        for attempt in range(2):
            left = self.deadline - time.monotonic()
            if left < 1:
                raise MoodleError('unreachable', function)
            try:
                with self.opener.open(request, timeout=min(CALL_TIMEOUT, left)) as response:
                    raw = response.read()
                break
            except (urllib.error.URLError, OSError, http.client.HTTPException):
                if attempt or self.deadline - time.monotonic() < 5:
                    raise MoodleError('unreachable', function) from None
                time.sleep(2)
            finally:
                self.last = time.monotonic()
        try:
            result = json.loads(raw)
        except ValueError:
            raise MoodleError('bad_response', function) from None
        if isinstance(result, dict) and 'exception' in result:
            raise MoodleError(str(result.get('errorcode') or 'moodle_exception'), function)
        return result


def cmid_from(url):
    match = re.search(r'[?&]id=(\d+)', url or '')
    return int(match.group(1)) if match else None


def plain(value):
    """Moodle's HTML (feedback, names) as one line of text; None when nothing is left."""
    if not isinstance(value, str):
        return None
    text = re.sub(r'<\s*(br|/p|/div|/li|/tr)\b[^>]*>', ' ', value, flags=re.I)
    text = ' '.join(html.unescape(re.sub(r'<[^>]+>', '', text)).split())
    return text or None


def number(value):
    try:
        return None if value is None or value == '' else float(value)
    except (TypeError, ValueError):
        return None


def grade_entry(site, course_id, course, g):
    """One grade item worth remembering (graded, or with feedback), else None."""
    raw = number(g.get('graderaw'))
    shown = plain(str(g.get('gradeformatted') or ''))
    shown = None if shown in (None, '-') else shown
    feedback = plain(g.get('feedback'))
    if raw is None and shown is None and feedback is None:
        return None
    kind = g.get('itemtype') or ''
    total = kind if kind in ('course', 'category') else None
    name = plain(g.get('itemname'))
    full = FULL_MARK.search(name or '')
    full = number(full.group(1)) if full else None
    out_of = full if full and raw is not None and raw <= full else number(g.get('grademax'))
    return {'id': f"grade:{course_id}:{g['id']}", 'course_id': course_id, 'course': course,
            'title': name or {'course': '课程总分', 'category': '分类小计'}.get(kind, '未命名成绩项'),
            'score': raw if raw is not None else shown, 'shown': shown, 'out_of': out_of,
            'percent': round(raw / out_of * 100, 1) if raw is not None and out_of else None,
            'feedback': feedback, 'total': total, 'url': f'{site}/grade/report/user/index.php?id={course_id}'}


def submission_of(reply):
    """(submitted, status) from mod_assign_get_submission_status; (None, None) when Moodle shows no attempt."""
    attempt = (reply or {}).get('lastattempt') or {}
    own = (attempt.get('submission') or {}).get('status')
    team = (attempt.get('teamsubmission') or {}).get('status')
    if not own and not team:
        return None, None
    if team == 'submitted' and own != 'submitted':
        return True, team
    return 'submitted' in (own, team), own or team


def collect(client, site, now, days):
    """Return (items, grades, grade_courses, warnings, failed, failed_courses, enrolled).

    Items and grades carry only what an agent needs to tell you. ``failed`` holds "quiz" and/or "timeline" when that
    optional part could not be read completely; courses in ``failed_courses`` came back with a per-course warning.
    Items of a failed part are unknown this time, not gone, and ``todo`` (in the needs-action timeline) is unknown
    too. ``grade_courses`` are the courses whose grades were read this time; the grades of the others are not known
    and must not look removed."""
    info = client.call('core_webservice_get_site_info')
    if not isinstance(info, dict) or not isinstance(info.get('userid'), int):
        raise MoodleError('bad_response', 'core_webservice_get_site_info')
    user = info['userid']
    courses = client.call('core_enrol_get_users_courses', {'userid': user})
    if not isinstance(courses, list):
        raise MoodleError('bad_response', 'core_enrol_get_users_courses')
    oldest = now.timestamp() - AGE_LIMIT_SECONDS
    names = {c['id']: c.get('fullname') or c.get('shortname') or str(c['id']) for c in courses}
    running = {names[c['id']] for c in courses if not (c.get('enddate') or 0) or c['enddate'] >= oldest}
    items, grades, grade_courses, warnings, failed, failed_courses, unavailable = {}, {}, set(), [], set(), set(), set()

    def put(key, **fields):
        item = items.setdefault(key, {'id': key, 'todo': False})
        item.update({k: v for k, v in fields.items() if v is not None})

    def optional(function, params):
        if function in unavailable:
            return None
        try:
            return client.call(function, params)
        except MoodleError as error:
            if function not in OPTIONAL or error.code in FATAL:
                raise
            if f'{function}:{error.code}' not in warnings:
                warnings.append(f'{function}:{error.code}')
            if error.code in {'wsfunctionnotavailable', 'servicenotavailable'}:
                unavailable.add(function)  # asked once, not once per assignment or course
            return None

    def course_warnings(function, reply):
        for w in (reply or {}).get('warnings') or []:
            if w.get('item') == 'course' and w.get('itemid') in names:
                failed_courses.add(names[w['itemid']])
                warnings.append(f"{function}:course {w['itemid']}:{w.get('warningcode', 'warning')}")

    ids = sorted(names)
    if ids:
        assigns = client.call('mod_assign_get_assignments', {'courseids': ids})
        course_warnings('mod_assign_get_assignments', assigns)
        for course in assigns.get('courses', []):
            for a in course.get('assignments', []):
                key = f"assign:{a['cmid']}"
                put(key, kind='作业', title=a.get('name', ''), course=names.get(course['id'], course.get('fullname', '')),
                    due=a.get('duedate') or None, cutoff=a.get('cutoffdate') or None, instance=a.get('id'),
                    url=f"{site}/mod/assign/view.php?id={a['cmid']}")
                submitted, status = submission_of(optional('mod_assign_get_submission_status', {'assignid': a['id'], 'userid': user}))
                put(key, submitted=submitted, submission_status=status)
        quizzes = optional('mod_quiz_get_quizzes_by_courses', {'courseids': ids})
        if quizzes is None or not isinstance(quizzes, dict):
            failed.add('quiz')
        else:
            course_warnings('mod_quiz_get_quizzes_by_courses', quizzes)
            for q in quizzes.get('quizzes', []):
                put(f"quiz:{q['coursemodule']}", kind='测验', title=q.get('name', ''), course=names.get(q.get('course'), ''),
                    due=q.get('timeclose') or None, instance=q.get('id'), url=f"{site}/mod/quiz/view.php?id={q['coursemodule']}")
    events, after = [], None
    window = {'timesortfrom': int(now.timestamp()) - 14 * 86400, 'timesortto': int(now.timestamp()) + days * 86400,
              'limitnum': TIMELINE_PAGE}
    for _ in range(TIMELINE_PAGES):
        page = optional('core_calendar_get_action_events_by_timesort', dict(window, **({'aftereventid': after} if after else {})))
        if not isinstance(page, dict):
            failed.add('timeline')
            break
        batch = page.get('events', [])
        events += batch
        if len(batch) < TIMELINE_PAGE:
            break
        after = batch[-1]['id']
    else:
        failed.add('timeline')
        warnings.append('timeline:truncated')
    # Deadline events first: an activity's real date wins over its "expected completion" date.
    for e in sorted(events, key=lambda e: str(e.get('eventtype') or '') not in MAIN_EVENTS | OWN_EVENTS):
        eventtype = str(e.get('eventtype') or '')
        if eventtype.startswith(OPEN_EVENTS) or eventtype in GRADER_EVENTS:
            continue
        module, cmid = e.get('modulename') or 'event', cmid_from(e.get('url'))
        if cmid and eventtype not in MAIN_EVENTS | OWN_EVENTS and any(f'{module}:{cmid}:{t}' in items for t in OWN_EVENTS):
            continue  # e.g. a workshop's "expect completed on": its own deadlines are already items
        key = f"event:{e['id']}" if not cmid else f'{module}:{cmid}:{eventtype}' if eventtype in OWN_EVENTS else f'{module}:{cmid}'
        known = items.get(key, {})
        course = e.get('course') or {}
        # The course APIs know the real title, course and due date; the timeline adds "still to do".
        put(key, kind={'assign': '作业', 'quiz': '测验'}.get(module, module), title=known.get('title') or e.get('name', ''),
            course=known.get('course') or course.get('fullname', ''), due=known.get('due') or e.get('timesort'),
            url=e.get('url'), todo=True)
    for key in list(items):
        item = items[key]
        item['url'] = item.get('url') or ''
        item.setdefault('due', None)
        item.setdefault('cutoff', None)
        if (item['due'] and item['due'] < oldest) or (not item['due'] and item.get('course') not in running):
            del items[key]
    for course_id in ids:
        reply = optional('gradereport_user_get_grade_items', {'courseid': course_id, 'userid': user})
        if reply is None:
            continue
        grade_courses.add(course_id)
        for report in reply.get('usergrades') or []:
            for g in report.get('gradeitems') or []:
                entry = grade_entry(site, course_id, names[course_id], g)
                if entry:
                    grades[entry['id']] = entry
    return items, grades, grade_courses, warnings, failed, failed_courses, set(names.values())


def aged(item, now_ts):
    return bool(item.get('due')) and item['due'] < now_ts - AGE_LIMIT_SECONDS


def removable(key):
    """An assignment or quiz read from the course APIs: the only kind of item that can be reported as gone."""
    return bool(COURSE_API_KEY.fullmatch(key))


def keep_unread(old, items, failed, failed_courses, now_ts):
    """Carry over what a failed part would have reported, so a hiccup is neither "gone" nor "new" nor "changed"."""
    for key, item in old.items():
        if aged(item, now_ts):
            continue
        unread = removable(key) and (item.get('course') in failed_courses or ('quiz' in failed and key.startswith('quiz:')))
        if key in items:
            if unread and item.get('instance'):  # read from the course API last time; this time only the timeline
                items[key] = dict(item, todo=items[key]['todo'])  # has it, under the event's name ("... closes")
            continue
        if unread or ('timeline' in failed and not removable(key)):
            items[key] = dict(item)
            if unread and 'timeline' not in failed:
                items[key]['todo'] = False  # the timeline was read completely and no longer lists it
    if 'timeline' in failed:  # "still to do" is unknown: keep what the last good read said
        for key, item in items.items():
            if key in old:
                item['todo'] = bool(old[key].get('todo'))
    for key, item in items.items():  # submission status not readable this time: keep what was known
        previous = old.get(key) or {}
        if 'submitted' not in item and 'submitted' in previous:
            if previous.get('submitted') and previous.get('due') == item.get('due'):
                item['submitted'] = True
                item['submission_status'] = previous.get('submission_status')
            elif 'submission_status' in previous:
                item['submitted'] = previous['submitted']
                item['submission_status'] = previous.get('submission_status')
    return items


def when(ts, tz):
    if not ts:
        return '没有截止时间'
    moment = datetime.fromtimestamp(ts, tz)
    return f"{moment:%m/%d} 周{WEEKDAYS[moment.weekday()]} {moment:%H:%M}"


def submitted_text(value):
    return {True: '已交', False: '未交'}.get(value, '不知道')


def describe(item, tz):
    if item.get('submitted') is True:
        mark = '（已交）'
    elif item.get('submitted') is False:
        mark = '（补交/make-up 通道里没有提交，不代表原作业未交）' if MAKE_UP.search(item.get('title') or '') else '（未交）'
    else:
        mark = '（待完成）' if item.get('todo') else ''
    return f"{item.get('course') or '未知课程'} · {item['title']}：{when(item.get('due'), tz)} 截止{mark}"


def number_text(value):
    return f'{value:g}' if isinstance(value, float) else str(value)


def score_text(g):
    score = g.get('score')
    if isinstance(score, float):
        text = f"{number_text(score)}/{number_text(g['out_of'])}" if g.get('out_of') else number_text(score)
        if g.get('percent') is not None:
            text += f"（{number_text(g['percent'])}%）"
        return text
    return score or '未出分'


def describe_grade(g):
    total = {'course': '（课程总分，已含各单项，不要重复计算）', 'category': '（分类小计，已含其中各项，不要重复计算）'}.get(g.get('total'), '')
    feedback = g.get('feedback') or ''
    if len(feedback) > 200:
        feedback = feedback[:200] + '…'
    return f"{g.get('course') or '未知课程'} · {g['title']}：{score_text(g)}{total}" + (f'｜评语：{feedback}' if feedback else '')


def diff(old, new, enrolled, now_ts, fields=COMPARED):
    """Added, changed and removed items. Only course-API items of a course you are enrolled in can be "removed"."""
    added = [new[k] for k in new if k not in old]
    removed = [old[k] for k in old if k not in new and removable(k) and old[k].get('course') in enrolled
               and not aged(old[k], now_ts)]
    changed = []
    for key in new.keys() & old.keys():
        # a field the previous version did not record yet is a baseline, not a change
        moved = [f for f in fields if f in old[key] and old[key].get(f) != new[key].get(f)]
        if moved:
            changed.append(dict(new[key], changed=moved, before={f: old[key].get(f) for f in moved}))
    order = lambda item: (item.get('due') or 1 << 62, item['id'])  # noqa: E731
    return sorted(added, key=order), sorted(changed, key=order), sorted(removed, key=order)


def parse_tiers(text):
    try:
        tiers = sorted({int(part) for part in str(text).split(',') if part.strip()}, reverse=True)
    except ValueError:
        raise BadSetting('bad_remind') from None
    if any(t < 0 for t in tiers):
        raise BadSetting('bad_remind')
    return tiers


def school_status(client, item, warnings):
    """'submitted', 'open', or None when the school's record cannot be read. One call, only when a tier is due."""
    kind, instance = item['id'].split(':', 1)[0], item.get('instance')
    if not client or not instance or kind not in ('assign', 'quiz'):
        return None
    try:
        if kind == 'assign':
            reply = client.call('mod_assign_get_submission_status', {'assignid': instance})
            submitted, _ = submission_of(reply)
            return 'submitted' if submitted else 'open'
        reply = client.call('mod_quiz_get_user_attempts', {'quizid': instance, 'status': 'finished'})
        return 'submitted' if (reply or {}).get('attempts') else 'open'
    except MoodleError as error:
        if error.code in {'invalidtoken', 'accessexception'}:
            raise
        note = f'{error.function}:{error.code}'
        if note not in warnings:
            warnings.append(note)
        return None


def reminders(items, state, now_ts, tiers, timeline_ok, baseline, client=None, warnings=None, cached_at=None):
    """Deadline reminders due now and the new reminder record.

    The record maps item id -> {"due": due, "tiers": [sent tiers]}. A tier is sent once per due date; a new due date
    starts over. Only the tightest tier already reached is sent, so a computer that was off sends one message, not a
    burst. On a baseline run the reached tiers are recorded without a message (the baseline lists them anyway).
    ``cached_at`` means Moodle could not be read now and ``items`` are from that time."""
    warnings = [] if warnings is None else warnings
    done, reminded = state.get('done') or {}, state.get('reminded') or {}
    # Kept while not aged, also for an item that is missing now: hidden for a while and back, it is not reminded twice.
    record = {key: entry for key, entry in reminded.items() if isinstance(entry, dict)
              and isinstance(entry.get('due'), (int, float)) and entry['due'] >= now_ts - AGE_LIMIT_SECONDS}
    due_now = []
    for key, item in sorted(items.items(), key=lambda pair: (pair[1].get('due') or 0, pair[0])):
        due = item.get('due')
        if not due:
            continue
        previous = reminded.get(key) or {}
        sent = list(previous.get('tiers', [])) if previous.get('due') == due else []
        record[key] = {'due': due, 'tiers': sent}
        hours = (due - now_ts) / 3600
        if key in done or (hours < 0 and (0 not in tiers or hours < -OVERDUE_HOURS)):
            continue
        reached = [t for t in tiers if hours <= t and (t > 0 or hours < 0)]
        if not reached or any(s <= min(reached) for s in sent):
            continue
        tier = min(reached)
        if baseline:
            record[key]['tiers'] = sorted(set(sent) | {tier}, reverse=True)
            continue
        if cached_at:
            basis = 'cached' if (item.get('todo') or removable(key)) and not item.get('submitted') else None
        elif item.get('todo') and timeline_ok:
            basis = 'known'
            item.pop('submitted', None)  # back in the timeline: reopened
        elif item.get('submitted') is True:
            basis = None
        else:
            # If it is no longer in the timeline, double-check the school's record even when the saved status is False
            # (the item may have been submitted since the last read, or carried over by a course warning).
            status = ('open' if item.get('submitted') is False and item.get('todo')
                      else school_status(client, item, warnings))
            if status == 'submitted':
                item['submitted'] = True
            if status == 'open':
                # Not submitted, but not in the "needs action" timeline either (at the last good read of it). Moodle
                # leaves out an activity you marked complete or are not a student in (a TA), so say so.
                basis = 'known' if item.get('todo') else 'absent'
            elif status == 'submitted' or (status is None and timeline_ok and not removable(key)):
                basis = None  # submitted, or not an assignment or quiz and not in a complete timeline: done
            else:
                basis = 'unknown'
        record[key]['tiers'] = sorted(set(sent) | {tier}, reverse=True)
        if basis:
            due_now.append(dict(item, tier=tier, hours=round(hours, 1), basis=basis, cached_at=cached_at))
    return due_now, record


def remaining(hours):
    if hours < 0:
        return f'已过截止 {max(1, round(-hours))} 小时，还没交（如果允许迟交，抓紧）'
    if hours >= 48:
        return f'还有约 {round(hours / 24)} 天'
    if hours >= 1:
        return f'还有约 {round(hours)} 小时'
    return '不到 1 小时'


def remind_line(item, tz):
    note = {'known': '', 'unknown': '（没能读到提交状态，如果已经交了请忽略）',
            'absent': '（它已不在 Moodle 的“需要处理”时间线里，但没查到提交记录；如果已经完成或不用你交，请忽略）',
            'cached': f"（Moodle 暂时读不到，按 {when(item.get('cached_at'), tz)} 读到的数据提醒）"}[item['basis']]
    return f"提醒：{item.get('course') or '未知课程'} · {item['title']}：{when(item['due'], tz)} 截止，{remaining(item['hours'])}{note}"


def grade_diff(old, new, read, now_ts):
    """Grades of courses not read this time are not compared: they are neither new nor removed."""
    def seen(grades):
        return {k: v for k, v in grades.items() if v.get('course_id') in read}
    seen_old, seen_new = seen(old), seen(new)
    added = [seen_new[k] for k in seen_new if k not in seen_old]
    removed = [seen_old[k] for k in seen_old if k not in seen_new]
    changed = []
    for key in seen_new.keys() & seen_old.keys():
        moved = [f for f in GRADE_COMPARED if f in seen_old[key] and seen_old[key].get(f) != seen_new[key].get(f)]
        if moved:
            changed.append(dict(seen_new[key], changed=moved, before={f: seen_old[key].get(f) for f in moved}))
    order = lambda g: (g.get('course') or '', bool(g.get('total')), g['title'], g['id'])  # noqa: E731
    return sorted(added, key=order), sorted(changed, key=order), sorted(removed, key=order)


def grade_lines(added, changed, removed):
    lines = []
    for g in added:
        lines.append(('总分更新：' if g.get('total') else '新出分：') + describe_grade(g))
    for g in changed:
        if 'score' in g['changed']:
            before = score_text(dict(g, score=g['before']['score'], percent=None if not isinstance(g['before']['score'], float)
                                     or not g.get('out_of') else round(g['before']['score'] / g['out_of'] * 100, 1)))
            lines.append(('总分更新：' if g.get('total') else '改分：') + describe_grade(g) + f'（原来 {before}）')
        else:
            lines.append('评语更新：' + describe_grade(g))
    lines += ['成绩不再显示（可能被老师隐藏）：' + describe_grade(g) for g in removed]
    return lines


def summary(first, added, changed, removed, upcoming, due_now, recovered, tz, days, brief=False, state_path=None,
            grades=((), (), ()), grade_baseline=None):
    """Chinese text for the owner. ``brief`` (quiet mode) leaves out "no change" and, after the baseline, the list."""
    lines = []
    g_added, g_changed, g_removed = grades
    singles = lambda gs: [g for g in gs if not g.get('total')]  # noqa: E731
    if recovered:
        lines.append(f"Moodle 已恢复正常读取。之前的问题（{recovered}）不用再处理。")
    lines += [remind_line(i, tz) for i in due_now]
    if first:
        lines.append(f'第一次读取 Moodle：现在有 {len(upcoming)} 项在接下来 {days} 天内截止。')
        if state_path:
            lines.append(f'（如果每次都看到这一条，说明状态文件没有保存下来：{state_path}）')
    elif added or changed or removed or g_added or g_changed or g_removed:
        parts = []
        if added or changed or removed:
            parts.append(f'新增 {len(added)} 项，改动 {len(changed)} 项，消失 {len(removed)} 项')
        if singles(g_added) or singles(g_changed) or singles(g_removed):
            parts.append(f'新出分 {len(singles(g_added))} 项，成绩或评语改动 {len(singles(g_changed))} 项'
                         + (f'，成绩消失 {len(singles(g_removed))} 项' if singles(g_removed) else ''))
        elif g_added or g_changed or g_removed:
            parts.append('课程总分有更新')
        lines.append('Moodle 有变化：' + '；'.join(parts) + '。')
        lines += ['新增：' + describe(i, tz) for i in added]
        for i in changed:
            before = i['before']
            note = f"（原来 {when(before['due'], tz)}）" if 'due' in i['changed'] else ''
            if 'submitted' in i['changed']:
                note += f"（提交状态：{submitted_text(before['submitted'])} → {submitted_text(i.get('submitted'))}）"
            lines.append('改动：' + describe(i, tz) + note)
        lines += ['消失（可能被老师删除或隐藏）：' + describe(i, tz) for i in removed]
        lines += grade_lines(g_added, g_changed, g_removed)
    elif not brief and not due_now and not recovered:
        lines.append('Moodle 没有变化。')
    if grade_baseline is not None:
        lines.append(f'开始读成绩：已有 {grade_baseline} 项成绩，先记下来，以后出新分或老师改评语会告诉你。')
    if upcoming and (first or not brief):
        lines.append(f'接下来 {days} 天：')
        lines += ['- ' + describe(i, tz) for i in upcoming]
    return '\n'.join(lines)


def load_json(path):
    state = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(state, dict):
        raise ValueError('state is not an object')
    return state


def read_state(path, warnings):
    """The previous state, or {} when there is none. A broken file falls back to the .bak copy, never fatal."""
    backup = path.with_name(path.name + '.bak')
    for candidate in (path, backup):
        if not candidate.is_file():
            continue
        try:
            state = load_json(candidate)
        except (ValueError, OSError):
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            os.replace(candidate, candidate.with_name(f'{candidate.name}.broken-{stamp}'))
            warnings.append('state_reset' if candidate == path else 'state_backup_reset')
            continue
        if candidate == backup:
            warnings.append('state_from_backup')
        return state
    return {}


class StateWriter:
    """Write the new state next to the old one, print, then switch: a failed print never loses a change."""

    def __init__(self, path, state):
        self.path, self.temp = path, path.with_name(path.name + '.tmp')
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.temp, 'w', encoding='utf-8') as handle:
            handle.write(json.dumps(dict(state, version=STATE_VERSION), ensure_ascii=False, indent=1))
            handle.flush()
            os.fsync(handle.fileno())

    def commit(self):
        if self.path.is_file():
            os.replace(self.path, self.path.with_name(self.path.name + '.bak'))
        os.replace(self.temp, self.path)

    def discard(self):
        self.temp.unlink(missing_ok=True)


def save(path, state, result, args):
    writer = StateWriter(path, state)
    try:
        code = emit(result, args)
        sys.stdout.flush()
    except BaseException:
        writer.discard()
        raise
    writer.commit()
    return code


def emit(result, args):
    if args.quiet:
        text = result.get('summary') if result.get('notify') else ''
        if text or args.empty_output:
            print(text or args.empty_output)
        return 0
    if args.format == 'text':
        print(result['summary'])
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['ok'] else 2


class Lock:
    """One run at a time per state file; a lock older than the stale age is from a crashed run."""

    def __init__(self, path, stale_seconds):
        self.path, self.stale, self.held = path.with_name(path.name + '.lock'), stale_seconds, False

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                self.held = True
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime < self.stale:
                        return self
                    self.path.unlink()
                except OSError:
                    return self
        return self

    def __exit__(self, *exc):
        if self.held:
            self.path.unlink(missing_ok=True)


def run(args):
    state_path = Path(args.state).expanduser() if args.state else home() / 'state.json'
    try:
        site, token, tz = load_settings(args.config)
        problem = None
    except BadSetting as bad:  # told like a Moodle error, so a --quiet scheduler still forwards what to fix
        site = token = None
        tz, problem = parse_offset(DEFAULT_OFFSET), bad.error
    with Lock(state_path, 2 * args.budget_seconds) as lock:
        if not lock.held:
            return emit({'ok': True, 'skipped': 'locked', 'changed': False, 'notify': False,
                         'summary': '另一次运行还没结束，这次跳过。'}, args)
        return watch(args, site, token, tz, state_path, problem)


def watch(args, site, token, tz, state_path, problem=None):
    now = datetime.fromtimestamp(args.now, timezone.utc) if args.now is not None else datetime.now(timezone.utc)
    try:
        tiers = parse_tiers(args.remind)
    except BadSetting as bad:  # told like a settings mistake; reminders go on with the default tiers
        tiers, problem = parse_tiers(DEFAULT_TIERS), problem or bad.error
    warnings = []
    state = read_state(state_path, warnings)
    days = max(args.days, -(-max(tiers or [0]) // 24))  # the timeline must cover the widest reminder tier
    client = None
    try:
        if problem:
            raise MoodleError(problem)
        if not site:
            raise MoodleError('not_configured')
        try:
            site = check_site(site)
        except BadSetting as bad:
            raise MoodleError(bad.error) from None
        client = Moodle(site, token, budget=args.budget_seconds)
        try:
            items, grades, read, read_warnings, failed, failed_courses, enrolled = collect(client, site, now, days)
        except (KeyError, TypeError, AttributeError, ValueError):
            raise MoodleError('bad_response') from None
    except MoodleError as error:
        return failure(error, state, state_path, now, tiers, tz, args)
    warnings += read_warnings
    first = 'checked_at' not in state
    old = state.get('items', {})
    items = keep_unread(old, items, failed, failed_courses, now.timestamp())
    old_grades = state.get('grades', {}) if state.get('grade_format') == GRADE_FORMAT else None
    if old_grades is not None:  # courses not read this time keep their grades
        grades.update({k: v for k, v in old_grades.items() if v.get('course_id') not in read and k not in grades})
    timeline_ok = 'timeline' not in failed
    added, changed, removed = ([], [], []) if first else diff(old, items, enrolled, now.timestamp())
    grade_changes = ([], [], []) if old_grades is None else grade_diff(old_grades, grades, read, now.timestamp())
    graded = old_grades is not None or bool(read)  # a run that read no grades at all is not a baseline
    try:
        due_now, record = reminders(items, state, now.timestamp(), tiers, timeline_ok, first, client, warnings)
    except MoodleError as error:
        return failure(error, state, state_path, now, tiers, tz, args)
    horizon = now.timestamp() + args.days * 86400
    upcoming = sorted((i for i in items.values() if i.get('due') and now.timestamp() <= i['due'] <= horizon),
                      key=lambda i: (i['due'], i['id']))
    recovered = (state.get('last_error') or {}).get('code') if (state.get('last_error') or {}).get('notified_at') else None
    baseline = sum(1 for g in grades.values() if not g.get('total')) if old_grades is None and graded else None
    changed_any = first or bool(added or changed or removed or any(grade_changes))
    result = {'ok': True, 'first_run': first, 'changed': changed_any,
              'notify': changed_any or bool(due_now or recovered or baseline is not None),
              'summary': summary(first, added, changed, removed, upcoming, due_now, recovered, tz, args.days,
                                 brief=args.quiet, state_path=state_path if first else None,
                                 grades=grade_changes, grade_baseline=baseline),
              'reminders': due_now, 'recovered': recovered, 'added': added, 'updated': changed, 'removed': removed,
              'upcoming': upcoming, 'grades': dict(zip(('added', 'updated', 'removed'), grade_changes)),
              'warnings': warnings}
    new_state = {'checked_at': int(now.timestamp()), 'items': items, 'grades': grades, 'reminded': record,
                 'done': state.get('done') or {}}
    if graded:
        new_state['grade_format'] = GRADE_FORMAT
    return save(state_path, new_state, result, args)


def failure(error, state, state_path, now, tiers, tz, args):
    """A failed read keeps the previous items and keeps reminding from them; errors are told without spamming."""
    message = ERRORS.get(error.code, f'Moodle 返回错误 {error.code}。')
    last = state.get('last_error') or {}
    # One outage often alternates between "unreachable" and a maintenance page: that is still one problem.
    same = last.get('code') == error.code or (last.get('code') in TRANSIENT and error.code in TRANSIENT)
    since = last.get('since', int(now.timestamp())) if same else int(now.timestamp())
    notified = last.get('notified_at') if same else None
    due_to_tell = now.timestamp() - since >= TRANSIENT_GRACE_SECONDS if error.code in TRANSIENT else True
    tell = due_to_tell and (not notified or now.timestamp() - notified >= ERROR_REPEAT_SECONDS)
    lasting = int((now.timestamp() - since) // 3600)
    if tell:
        notified = int(now.timestamp())
        if lasting >= 1:
            message += f'（已持续约 {lasting} 小时）'
    due_now, record = [], state.get('reminded') or {}
    if 'checked_at' in state:
        due_now, record = reminders(dict(state.get('items') or {}), state, now.timestamp(), tiers, False, False,
                                    cached_at=state['checked_at'])
    lines = ([message] if tell else []) + [remind_line(i, tz) for i in due_now]
    new_state = dict(state, reminded=record, last_error={'code': error.code, 'since': since, 'notified_at': notified})
    result = {'ok': False, 'changed': False, 'notify': bool(lines), 'error': error.code, 'function': error.function,
              'summary': '\n'.join(lines) or message, 'reminders': due_now}
    return save(state_path, new_state, result, args)


def mark_done(args):
    state_path = Path(args.state).expanduser() if args.state else home() / 'state.json'
    with Lock(state_path, 600) as lock:
        if not lock.held:
            print(json.dumps({'ok': False, 'summary': '另一次运行还没结束，请稍后再试。'}, ensure_ascii=False))
            return 1
        state = read_state(state_path, [])
        done = dict(state.get('done') or {})
        if args.undo:
            done.pop(args.id, None)
            text = f'已恢复 {args.id} 的提醒。'
        else:
            done[args.id] = {'by': 'owner', 'at': int(time.time())}
            text = f'已标记 {args.id} 完成，不再提醒。'
        writer = StateWriter(state_path, dict(state, done=done))
        writer.commit()
    print(json.dumps({'ok': True, 'summary': text}, ensure_ascii=False))
    return 0


def fail(error):
    """One JSON line for check, which keeps no state."""
    message = ERRORS.get(error.code, f'Moodle 返回错误 {error.code}。')
    print(json.dumps({'ok': False, 'changed': True, 'notify': True, 'error': error.code, 'function': error.function,
                      'summary': message}, ensure_ascii=False))
    return 2


def check(args):
    site, token, _ = load_settings(args.config)
    try:
        site = check_site(site)
        client = Moodle(site, token)
        info = client.call('core_webservice_get_site_info')
        courses = client.call('core_enrol_get_users_courses', {'userid': info['userid']})
    except MoodleError as error:
        return fail(error)
    print(json.dumps({'ok': True, 'site': info.get('sitename', ''), 'user': info.get('fullname', ''),
                      'courses': len(courses), 'summary': f"已连上 {info.get('sitename', site)}，{len(courses)} 门课。"},
                     ensure_ascii=False))
    return 0


def decode_callback(uri, site, passport):
    """moodlewatch://token=BASE64(md5(site+passport):::token[:::private]) -> token, or SystemExit."""
    if not isinstance(uri, str) or not uri.startswith(SCHEME + '://token=') or len(uri) > 8192:
        raise SystemExit('这不是 moodlewatch://token= 开头的登录回调链接。')
    payload = urllib.parse.unquote(uri.split('=', 1)[1]).strip()
    if len(payload) % 4 == 1 and payload.endswith('/'):
        payload = payload[:-1]  # Windows may append a slash after the authority
    try:
        fingerprint, token, *_ = base64.b64decode(payload, validate=True).decode().split(':::')
    except (ValueError, UnicodeError):
        raise SystemExit('登录回调链接已损坏，请重新运行 login。') from None
    if fingerprint != hashlib.md5((site + passport).encode()).hexdigest() or not token:
        raise SystemExit('登录回调不属于这次登录，请重新运行 login。')
    return token


def register_scheme(callback_file):
    import winreg
    command = subprocess.list2cmdline([sys.executable, str(Path(__file__).resolve()), 'callback', '%1', '--to', str(callback_file)])
    base = rf'Software\Classes\{SCHEME}'
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base) as key:
        winreg.SetValueEx(key, '', 0, winreg.REG_SZ, 'URL:Moodle Watch Login')
        winreg.SetValueEx(key, 'URL Protocol', 0, winreg.REG_SZ, '')
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r'\shell\open\command') as key:
        winreg.SetValueEx(key, '', 0, winreg.REG_SZ, command)


def unregister_scheme():
    import winreg
    for sub in (r'\shell\open\command', r'\shell\open', r'\shell', ''):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, rf'Software\Classes\{SCHEME}{sub}')
        except OSError:
            pass


def login(args):
    site = check_site(args.site)
    passport = secrets.token_urlsafe(24)
    url = site + '/admin/tool/mobile/launch.php?' + urllib.parse.urlencode(
        {'service': 'moodle_mobile_app', 'passport': passport, 'urlscheme': SCHEME})
    callback_file = home() / 'login-callback.txt'
    callback_file.parent.mkdir(parents=True, exist_ok=True)
    callback_file.unlink(missing_ok=True)
    automatic = os.name == 'nt' and not args.paste
    if automatic:
        register_scheme(callback_file)
    print('在浏览器里用学校账号登录，完成后浏览器会问是否打开 moodlewatch，选“打开”。')
    print(url)
    webbrowser.open(url)
    try:
        if automatic:
            deadline = time.time() + 600
            while not callback_file.is_file() and time.time() < deadline:
                time.sleep(1)
            if not callback_file.is_file():
                raise SystemExit('10 分钟内没有收到登录回调。可以加 --paste 改成手动粘贴。')
            uri = callback_file.read_text(encoding='utf-8').strip()
        else:
            uri = input('把浏览器最后跳转的 moodlewatch://token=... 链接粘贴到这里：').strip()
    finally:
        if automatic:
            unregister_scheme()
        callback_file.unlink(missing_ok=True)
    token = decode_callback(uri, site, passport)
    info = Moodle(site, token).call('core_webservice_get_site_info')
    path = Path(args.config).expanduser() if args.config else home() / 'config.json'
    private = write_private(path, json.dumps({'site': site, 'token': token, 'utc_offset': args.utc_offset}, indent=1))
    print(f"已连上 {info.get('sitename', site)}（{info.get('fullname', '')}）。令牌已存到 {path}")
    if not private:
        print(f'没能自动收紧这个文件的权限，请自己运行：icacls "{path}" /inheritance:r /grant:r "%USERNAME%:F"')
    print('下面这行是令牌，只显示这一次。把它放进 Agent 的凭据存储（Muse 的 Secure Credentials Store），名字叫 MOODLE_TOKEN；')
    print('不要贴到聊天、截图或 Git 里。以后不用了，去 Moodle 个人资料 → 安全密钥 页面撤销。')
    print(token)
    return 0


def write_private(path, text):
    """Write a file only its owner can read. True when that is ensured (POSIX mode 600, or icacls on Windows)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != 'nt':
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # never readable by others, not even briefly
        with os.fdopen(handle, 'w', encoding='utf-8') as out:
            out.write(text)
        os.chmod(path, 0o600)
        return True
    path.write_text(text, encoding='utf-8')
    user = os.environ.get('USERNAME')
    if not user:
        return False
    try:
        done = subprocess.run(['icacls', str(path), '/inheritance:r', '/grant:r', f'{user}:F',
                               '/remove:g', '*S-1-5-18', '*S-1-5-32-544'],
                              capture_output=True, timeout=30, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def callback(args):
    Path(args.to).write_text(args.uri, encoding='utf-8')
    return 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):  # agents read UTF-8 whatever the console code page is
            stream.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description='Read-only Moodle watcher for personal agents.')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('run', help='read Moodle and report changes')
    p.add_argument('--config')
    p.add_argument('--state')
    p.add_argument('--days', type=int, default=14)
    p.add_argument('--format', choices=['json', 'text'], default='json')
    p.add_argument('--remind', default=DEFAULT_TIERS, help='reminder tiers in hours before the due time, 0 = once after it')
    p.add_argument('--quiet', action='store_true', help='print only the text to tell, nothing when there is nothing new')
    p.add_argument('--empty-output', default='', help='with --quiet, print this when there is nothing to tell (e.g. NO_REPLY)')
    p.add_argument('--budget-seconds', type=int, default=240, help='finish the whole run within this many seconds')
    p.add_argument('--now', type=float, help=argparse.SUPPRESS)  # tests: pretend it is this Unix time
    p.set_defaults(handler=run)
    p = sub.add_parser('done', help='mark an item done yourself: no more reminders for it')
    p.add_argument('id', help='the item id shown in run output, e.g. assign:101')
    p.add_argument('--undo', action='store_true')
    p.add_argument('--state')
    p.set_defaults(handler=mark_done)
    p = sub.add_parser('check', help='test the site and token')
    p.add_argument('--config')
    p.set_defaults(handler=check)
    p = sub.add_parser('login', help='get a token through the school login page (run on your own computer)')
    p.add_argument('--site', required=True)
    p.add_argument('--config')
    p.add_argument('--utc-offset', default='+08:00')
    p.add_argument('--paste', action='store_true', help='paste the moodlewatch:// link instead of registering a handler')
    p.set_defaults(handler=login)
    p = sub.add_parser('callback', help=argparse.SUPPRESS)
    p.add_argument('uri')
    p.add_argument('--to', required=True)
    p.set_defaults(handler=callback)
    argv = sys.argv[1:] if argv is None else argv
    # Script-only schedulers (Hermes --no-agent) may not pass arguments: a bare run is "run --quiet".
    args = parser.parse_args(argv or ['run', '--quiet'])
    if args.command != 'run':
        return args.handler(args)
    try:
        return args.handler(args)
    except Exception:  # never a traceback in a chat: one fixed line, details in a local log
        try:
            log = (Path(args.state).expanduser().parent if args.state else home()) / 'moodle-watch-error.log'
            log.parent.mkdir(parents=True, exist_ok=True)
            with open(log, 'a', encoding='utf-8') as handle:
                handle.write(f'{datetime.now(timezone.utc).isoformat()}\n{traceback.format_exc()}\n')
        except OSError:
            pass
        text = 'moodle_watch 出了内部错误，这次没有读到 Moodle。详情在 moodle-watch-error.log。'
        print(text if args.quiet else json.dumps({'ok': False, 'error': 'internal', 'notify': True, 'summary': text},
                                                 ensure_ascii=False))
        return 3


if __name__ == '__main__':
    raise SystemExit(main())
