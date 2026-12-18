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
          changed or removed, new grades, plus what is due in the next --days days.

Submission status is read for you, per assignment. In a group assignment a group member's submission counts. A
separate late / make-up assignment is its own item and is usually empty, which says nothing about the main one.
Grades are read per course; the grade or the teacher's feedback changing both count as a change, and the first run
that reads grades only records them. Course and category totals are marked as totals so nobody counts them twice.
A full mark written in the item's name, like "(full mark: 30)", wins over Moodle's maximum for the percentage.

Settings, first found wins for each value:
  site / token  environment MOODLE_SITE and MOODLE_TOKEN, then the JSON config file
  config file   --config, then $MOODLE_WATCH_HOME/config.json (default ~/.moodle-watch/config.json)
                {"site": "https://school.example.edu", "token": "...", "utc_offset": "+08:00"}
  state file    --state, then $MOODLE_WATCH_HOME/state.json

Network: the usual proxy environment (HTTPS_PROXY, NO_PROXY, ...) is followed, for cloud computers that reach the
internet only through a proxy.

Only the read-only web-service functions in READ_ONLY are ever called. The token itself is a full Moodle app
token, so keep it in a credential store, never in chat or Git, and revoke it from Moodle's "Security keys" page
when you stop. The token is sent only in the POST body; it is never printed by run/check, logged, or stored in
the state file. One exception: a credential-store placeholder starting with ``hsurr:`` (Muse's surrogate, swapped
for the real token on the way out, but only in the URL) is sent as the ``wstoken`` query parameter of a GET.
The last line printed by check and run is always one JSON object.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

READ_ONLY = frozenset({
    'core_webservice_get_site_info', 'core_enrol_get_users_courses', 'mod_assign_get_assignments',
    'mod_quiz_get_quizzes_by_courses', 'core_calendar_get_action_events_by_timesort',
    'mod_assign_get_submission_status', 'gradereport_user_get_grade_items',
})
OPTIONAL = {'mod_quiz_get_quizzes_by_courses', 'core_calendar_get_action_events_by_timesort',
            'mod_assign_get_submission_status', 'gradereport_user_get_grade_items'}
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
}
COMPARED = ('title', 'course', 'due', 'cutoff', 'todo', 'submitted')
GRADE_COMPARED = ('score', 'feedback')
GRADE_FORMAT = 1  # state files without this marker (older versions) record grades as a baseline first
FULL_MARK = re.compile(r'(?:full\s*marks?|满分)\s*[:：=]?\s*(\d+(?:\.\d+)?)', re.I)
MAKE_UP = re.compile(r'make[\s_-]?up|\blate\b|补交', re.I)
WEEKDAYS = '一二三四五六日'


class MoodleError(RuntimeError):
    def __init__(self, code, function=''):
        super().__init__(code)
        self.code, self.function = code, function


def home():
    return Path(os.environ.get('MOODLE_WATCH_HOME') or Path.home() / '.moodle-watch')


def check_site(site):
    parts = urllib.parse.urlsplit(site or '')
    loopback = parts.hostname in {'127.0.0.1', 'localhost', '::1'}
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or \
            not (parts.scheme == 'https' or (parts.scheme == 'http' and loopback)):
        raise SystemExit('MOODLE_SITE 必须是完整的 https:// 学校站点地址，例如 https://school.example.edu')
    return site.rstrip('/')


def load_settings(config=None):
    path = Path(config).expanduser() if config else home() / 'config.json'
    data = {}
    if path.is_file():
        data = json.loads(path.read_text(encoding='utf-8'))
    site = os.environ.get('MOODLE_SITE') or data.get('site')
    token = os.environ.get('MOODLE_TOKEN') or data.get('token')
    offset = os.environ.get('MOODLE_UTC_OFFSET') or data.get('utc_offset') or '+08:00'
    return site, token, parse_offset(offset)


def parse_offset(text):
    match = re.fullmatch(r'([+-])(\d{1,2}):?(\d{2})?', str(text).strip())
    if not match:
        raise SystemExit('utc_offset 写成 +08:00 这样的格式')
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
    def __init__(self, site, token, interval=0.2, opener=None):
        if not token:
            raise MoodleError('not_configured')
        self.endpoint = check_site(site) + '/webservice/rest/server.php'
        self.token, self.interval, self.last = token, interval, 0.0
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
            try:
                with self.opener.open(request, timeout=60) as response:
                    raw = response.read()
                break
            except (urllib.error.URLError, OSError):
                if attempt:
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
    """Return (info, items, grades, grade_courses, warnings).

    Items and grades carry only what an agent needs to tell you. grade_courses are the courses whose grades were read
    this time; the grades of the others are not known and must not look removed."""
    info = client.call('core_webservice_get_site_info')
    user = info['userid']
    courses = client.call('core_enrol_get_users_courses', {'userid': user})
    stale = now.timestamp() - 30 * 86400
    current = [c for c in courses if not (c.get('enddate') or 0) or c['enddate'] >= stale]
    names = {c['id']: c.get('fullname') or c.get('shortname') or str(c['id']) for c in current}
    items, grades, grade_courses, warnings, unavailable = {}, {}, set(), [], set()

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

    ids = sorted(names)
    if ids:
        for course in client.call('mod_assign_get_assignments', {'courseids': ids}).get('courses', []):
            for a in course.get('assignments', []):
                key = f"assign:{a['cmid']}"
                put(key, kind='作业', title=a.get('name', ''), course=names.get(course['id'], course.get('fullname', '')),
                    due=a.get('duedate') or None, cutoff=a.get('cutoffdate') or None, url=f"{site}/mod/assign/view.php?id={a['cmid']}")
                submitted, status = submission_of(optional('mod_assign_get_submission_status', {'assignid': a['id'], 'userid': user}))
                put(key, submitted=submitted, submission_status=status)
        quizzes = optional('mod_quiz_get_quizzes_by_courses', {'courseids': ids})
        for q in (quizzes or {}).get('quizzes', []):
            put(f"quiz:{q['coursemodule']}", kind='测验', title=q.get('name', ''), course=names.get(q.get('course'), ''),
                due=q.get('timeclose') or None, url=f"{site}/mod/quiz/view.php?id={q['coursemodule']}")
    events = optional('core_calendar_get_action_events_by_timesort', {
        'timesortfrom': int(now.timestamp()) - 14 * 86400, 'timesortto': int(now.timestamp()) + days * 86400, 'limitnum': 50})
    for e in (events or {}).get('events', []):
        module, cmid = e.get('modulename') or 'event', cmid_from(e.get('url'))
        key = f'{module}:{cmid}' if cmid else f"event:{e['id']}"
        course = e.get('course') or {}
        put(key, kind={'assign': '作业', 'quiz': '测验'}.get(module, module), title=items.get(key, {}).get('title') or e.get('name', ''),
            course=items.get(key, {}).get('course') or course.get('fullname', ''), due=items.get(key, {}).get('due') or e.get('timesort'),
            url=e.get('url'), todo=bool((e.get('action') or {}).get('actionable', True)))
    for item in items.values():
        item['url'] = item.get('url') or ''
        item.setdefault('due', None)
        item.setdefault('cutoff', None)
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
    return info, items, grades, grade_courses, warnings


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


def diff(old, new, fields=COMPARED):
    added = [new[k] for k in new if k not in old]
    removed = [old[k] for k in old if k not in new]
    changed = []
    for key in new.keys() & old.keys():
        # a field the previous version did not record yet is a baseline, not a change
        moved = [f for f in fields if f in old[key] and old[key].get(f) != new[key].get(f)]
        if moved:
            changed.append(dict(new[key], changed=moved, before={f: old[key].get(f) for f in moved}))
    order = lambda item: (item.get('due') or 1 << 62, item['id'])  # noqa: E731
    return sorted(added, key=order), sorted(changed, key=order), sorted(removed, key=order)


def grade_diff(old, new, read):
    """Grades of courses not read this time are not compared: they are neither new nor removed."""
    def seen(grades):
        return {k: v for k, v in grades.items() if v.get('course_id') in read}
    added, changed, removed = diff(seen(old), seen(new), GRADE_COMPARED)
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


def summary(first, added, changed, removed, upcoming, tz, days, grades=((), (), ()), grade_baseline=None):
    lines = []
    g_added, g_changed, g_removed = grades
    singles = lambda gs: [g for g in gs if not g.get('total')]  # noqa: E731
    if first:
        lines.append(f'第一次读取 Moodle：现在有 {len(upcoming)} 项在接下来 {days} 天内截止。')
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
    else:
        lines.append('Moodle 没有变化。')
    if grade_baseline is not None:
        lines.append(f'开始读成绩：已有 {grade_baseline} 项成绩，先记下来，以后出新分或老师改评语会告诉你。')
    if upcoming:
        lines.append(f'接下来 {days} 天：')
        lines += ['- ' + describe(i, tz) for i in upcoming]
    return '\n'.join(lines)


def run(args):
    site, token, tz = load_settings(args.config)
    state_path = Path(args.state).expanduser() if args.state else home() / 'state.json'
    now = datetime.now(timezone.utc)
    try:
        site = check_site(site)
        _, items, grades, read, warnings = collect(Moodle(site, token), site, now, args.days)
    except MoodleError as error:
        return fail(error)
    first = not state_path.is_file()
    state = {} if first else json.loads(state_path.read_text(encoding='utf-8'))
    old = state.get('items', {})
    for key, item in items.items():  # submission status not readable this time: keep what was known
        if 'submitted' not in item and 'submitted' in old.get(key, {}):
            item['submitted'] = old[key]['submitted']
            item['submission_status'] = old[key].get('submission_status')
    old_grades = state.get('grades', {}) if state.get('grade_format') == GRADE_FORMAT else None
    if old_grades is not None:  # courses not read this time keep their grades
        grades.update({k: v for k, v in old_grades.items() if v.get('course_id') not in read and k not in grades})
    added, changed, removed = diff(old, items)
    grade_changes = ([], [], []) if old_grades is None else grade_diff(old_grades, grades, read)
    graded = old_grades is not None or bool(read)  # a run that read no grades at all is not a baseline
    horizon = now.timestamp() + args.days * 86400
    upcoming = sorted((i for i in items.values() if i.get('due') and now.timestamp() <= i['due'] <= horizon),
                      key=lambda i: (i['due'], i['id']))
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temp = state_path.with_suffix('.tmp')
    saved = {'checked_at': int(now.timestamp()), 'items': items, 'grades': grades}
    if graded:
        saved['grade_format'] = GRADE_FORMAT
    temp.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(temp, state_path)
    baseline = sum(1 for g in grades.values() if not g.get('total')) if old_grades is None and graded else None
    text = summary(first, added, changed, removed, upcoming, tz, args.days, grade_changes, baseline)
    news = bool(added or changed or removed or any(grade_changes))
    result = {'ok': True, 'first_run': first, 'changed': first or news, 'summary': text,
              'added': added, 'updated': changed, 'removed': removed, 'upcoming': upcoming,
              'grades': dict(zip(('added', 'updated', 'removed'), grade_changes)), 'warnings': warnings}
    if args.format == 'text':
        print(text)
    print(json.dumps(result, ensure_ascii=False))
    return 0


def fail(error):
    message = ERRORS.get(error.code, f'Moodle 返回错误 {error.code}。')
    print(json.dumps({'ok': False, 'changed': True, 'error': error.code, 'function': error.function,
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
    path.write_text(json.dumps({'site': site, 'token': token, 'utc_offset': args.utc_offset}, indent=1), encoding='utf-8')
    hint = f'icacls "{path}" /inheritance:r /grant:r "%USERNAME%:F"' if os.name == 'nt' else f'chmod 600 "{path}"'
    if os.name != 'nt':
        os.chmod(path, 0o600)
    print(f"已连上 {info.get('sitename', site)}（{info.get('fullname', '')}）。令牌已存到 {path}")
    print(f'只让自己能读这个文件：{hint}')
    print('下面这行是令牌，只显示这一次。把它放进 Agent 的凭据存储（Muse 的 Secure Credentials Store），名字叫 MOODLE_TOKEN；')
    print('不要贴到聊天、截图或 Git 里。以后不用了，去 Moodle 个人资料 → 安全密钥 页面撤销。')
    print(token)
    return 0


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
    p.set_defaults(handler=run)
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
    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == '__main__':
    raise SystemExit(main())
