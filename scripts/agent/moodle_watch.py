#!/usr/bin/env python3
"""Read-only Moodle watcher for a personal agent that has its own always-on cloud computer (Meta Muse, etc.).

Standard library only, Python 3.8+, Linux / macOS / Windows, one file. It does not need Academic OS: the agent
copies this file into its cloud computer, keeps the Moodle token in its own credential store and runs
``python3 moodle_watch.py run`` on a schedule. Mail is left to the agent's own mail connector.

Commands
  login   (on your own computer, once) sign in through the school's normal browser login and receive a Moodle
          mobile-app token. Windows registers a temporary ``moodlewatch://`` handler; elsewhere use --paste.
  check   call core_webservice_get_site_info once and report the site and course count.
  run     read courses, assignments, quizzes and the "needs action" timeline, compare with the previous run and
          print what was added, changed or removed, the deadline reminders that are due now, and what is due in
          the next --days days.

Reminders (run --remind, default 72,24,3 hours; add 0 for one "past due, still to do" note): each item gets each
tier at most once per due date, an extension starts the ladder again, and an item that has left Moodle's "needs
action" timeline (submitted, attempted, done) gets none. When the timeline cannot be read, reminders still go out
with a note, because a missed deadline costs more than an extra message. After a computer was off, only the
current tier is sent, never a burst of old ones. All of this lives in the state file, not in an agent's memory.

Output: the last line of check and run is one JSON object (except run --quiet). ``notify`` says whether there is something to
tell the owner (a change, a reminder, a new error, or a recovery). The same error is told once per 24 hours.
``run --quiet`` prints only the Chinese text to tell and nothing otherwise, and always exits 0: use it with
schedulers that forward a script's output verbatim without a model (Hermes ``--no-agent`` jobs, OpenClaw command
payloads, plain cron plus a mailer). Running the file with no arguments is the same as ``run --quiet``.

Settings, first found wins for each value:
  site / token  environment MOODLE_SITE and MOODLE_TOKEN, then the JSON config file
  config file   --config, then $MOODLE_WATCH_HOME/config.json (default ~/.moodle-watch/config.json)
                {"site": "https://school.example.edu", "token": "...", "utc_offset": "+08:00"}
  state file    --state, then $MOODLE_WATCH_HOME/state.json

Only the read-only web-service functions in READ_ONLY are ever called. The token itself is a full Moodle app
token, so keep it in a credential store, never in chat or Git, and revoke it from Moodle's "Security keys" page
when you stop. The token is sent only in the POST body; it is never printed by run/check, logged, or stored in
the state file.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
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
})
OPTIONAL = {'mod_quiz_get_quizzes_by_courses', 'core_calendar_get_action_events_by_timesort'}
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
# "todo" is not compared: it flips when an item enters the timeline window or is submitted, neither is news.
COMPARED = ('title', 'course', 'due', 'cutoff')
# Only items read from the course APIs can "disappear"; timeline-only items leave the timeline when done or past.
REMOVABLE = ('assign:', 'quiz:')
WEEKDAYS = '一二三四五六日'
STATE_VERSION = 2
DEFAULT_TIERS = '72,24,3'
TIMELINE_PAGE = 50
TIMELINE_PAGES = 20
ERROR_REPEAT_SECONDS = 86400
OVERDUE_HOURS = 48  # tier 0 is sent only while the item is at most this late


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
        # Ignore proxy environment: some school firewalls reset proxied web-service calls.
        self.opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, function, params=None):
        if function not in READ_ONLY:
            raise ValueError(f'not a read-only function: {function}')
        body = urllib.parse.urlencode(flatten(params or {}) + [
            ('wstoken', self.token), ('wsfunction', function), ('moodlewsrestformat', 'json')]).encode()
        wait = self.interval - (time.monotonic() - self.last)
        if wait > 0:
            time.sleep(wait)
        request = urllib.request.Request(self.endpoint, data=body, headers={
            'Content-Type': 'application/x-www-form-urlencoded', 'Connection': 'close', 'User-Agent': 'moodle-watch/1'})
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


def collect(client, site, now, days):
    """Return (info, items keyed by stable id, warnings, failed parts, current course names).

    Items carry only what an agent needs to tell you. ``failed`` holds "quiz" and/or "timeline" when that optional
    part could not be read completely: its items are unknown this time, not gone, and ``todo`` is unknown too."""
    info = client.call('core_webservice_get_site_info')
    courses = client.call('core_enrol_get_users_courses', {'userid': info['userid']})
    stale = now.timestamp() - 30 * 86400
    current = [c for c in courses if not (c.get('enddate') or 0) or c['enddate'] >= stale]
    names = {c['id']: c.get('fullname') or c.get('shortname') or str(c['id']) for c in current}
    items, warnings = {}, []

    def put(key, **fields):
        item = items.setdefault(key, {'id': key, 'todo': False})
        item.update({k: v for k, v in fields.items() if v is not None})

    def optional(function, params):
        try:
            return client.call(function, params)
        except MoodleError as error:
            if function not in OPTIONAL or error.code in {'invalidtoken', 'accessexception', 'unreachable'}:
                raise
            warnings.append(f'{function}:{error.code}')
            return None

    ids, failed = sorted(names), set()
    if ids:
        for course in client.call('mod_assign_get_assignments', {'courseids': ids}).get('courses', []):
            for a in course.get('assignments', []):
                put(f"assign:{a['cmid']}", kind='作业', title=a.get('name', ''), course=names.get(course['id'], course.get('fullname', '')),
                    due=a.get('duedate') or None, cutoff=a.get('cutoffdate') or None, url=f"{site}/mod/assign/view.php?id={a['cmid']}")
        quizzes = optional('mod_quiz_get_quizzes_by_courses', {'courseids': ids})
        if quizzes is None:
            failed.add('quiz')
        for q in (quizzes or {}).get('quizzes', []):
            put(f"quiz:{q['coursemodule']}", kind='测验', title=q.get('name', ''), course=names.get(q.get('course'), ''),
                due=q.get('timeclose') or None, url=f"{site}/mod/quiz/view.php?id={q['coursemodule']}")
    events, after = [], None
    window = {'timesortfrom': int(now.timestamp()) - 14 * 86400, 'timesortto': int(now.timestamp()) + days * 86400,
              'limitnum': TIMELINE_PAGE}
    for _ in range(TIMELINE_PAGES):
        page = optional('core_calendar_get_action_events_by_timesort', dict(window, **({'aftereventid': after} if after else {})))
        if page is None:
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
    for e in events:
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
    return info, items, warnings, failed, set(names.values())


def keep_unread(old, items, failed, current_courses):
    """Carry over what a failed optional part would have reported, so a hiccup is neither "gone" nor "new"."""
    for key, item in old.items():
        if key in items or item.get('course') not in current_courses:
            continue
        if ('quiz' in failed and key.startswith('quiz:')) or ('timeline' in failed and not key.startswith(REMOVABLE)):
            items[key] = dict(item)
    if 'timeline' in failed:  # "still to do" is unknown: show what the last good read said
        for key, item in items.items():
            if key in old:
                item['todo'] = bool(old[key].get('todo'))
    return items


def when(ts, tz):
    if not ts:
        return '没有截止时间'
    moment = datetime.fromtimestamp(ts, tz)
    return f"{moment:%m/%d} 周{WEEKDAYS[moment.weekday()]} {moment:%H:%M}"


def describe(item, tz):
    mark = '（待完成）' if item.get('todo') else ''
    return f"{item.get('course') or '未知课程'} · {item['title']}：{when(item.get('due'), tz)} 截止{mark}"


def diff(old, new, current_courses):
    """Added, changed and removed items. Only course-API items of a course you still take can be "removed"."""
    added = [new[k] for k in new if k not in old]
    removed = [old[k] for k in old if k not in new and k.startswith(REMOVABLE) and old[k].get('course') in current_courses]
    changed = []
    for key in new.keys() & old.keys():
        fields = [f for f in COMPARED if old[key].get(f) != new[key].get(f)]
        if fields:
            changed.append(dict(new[key], changed=fields, before={f: old[key].get(f) for f in fields}))
    order = lambda item: (item.get('due') or 1 << 62, item['id'])  # noqa: E731
    return sorted(added, key=order), sorted(changed, key=order), sorted(removed, key=order)


def parse_tiers(text):
    try:
        tiers = sorted({int(part) for part in str(text).split(',') if part.strip()}, reverse=True)
    except ValueError:
        raise SystemExit('--remind 写成 72,24,3 这样的小时数，0 表示截止后还没交时提醒一次') from None
    if any(t < 0 for t in tiers):
        raise SystemExit('--remind 的小时数不能是负数')
    return tiers


def reminders(items, reminded, now_ts, tiers, timeline_ok, baseline):
    """Deadline reminders due now and the new reminder record.

    The record maps item id -> {"due": due, "tiers": [sent tiers]}. A tier is sent once per due date; a new due date
    starts over. Only the tightest tier already reached is sent, so a computer that was off sends one message, not a
    burst. On a baseline run the reached tiers are recorded without a message (the baseline lists them anyway)."""
    due_now, record = [], {}
    for key, item in items.items():
        due = item.get('due')
        if not due:
            continue
        previous = reminded.get(key) or {}
        sent = list(previous.get('tiers', [])) if previous.get('due') == due else []
        record[key] = {'due': due, 'tiers': sent}
        todo = bool(item.get('todo')) or not timeline_ok
        hours = (due - now_ts) / 3600
        if not todo or (hours < 0 and (0 not in tiers or hours < -OVERDUE_HOURS)):
            continue
        reached = [t for t in tiers if hours <= t and (t > 0 or hours < 0)]
        if not reached:
            continue
        tier = min(reached)
        if any(s <= tier for s in sent):
            continue
        record[key]['tiers'] = sorted(set(sent) | {tier}, reverse=True)
        if not baseline:
            due_now.append(dict(item, tier=tier, hours=round(hours, 1), status_known=timeline_ok))
    due_now.sort(key=lambda i: (i['due'], i['id']))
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
    note = '' if item['status_known'] else '（没能读到提交状态，如果已经交了请忽略）'
    return f"提醒：{item.get('course') or '未知课程'} · {item['title']}：{when(item['due'], tz)} 截止，{remaining(item['hours'])}{note}"


def summary(first, added, changed, removed, upcoming, due_now, recovered, tz, days, brief=False):
    """Chinese text for the owner. ``brief`` (quiet mode) leaves out "no change" and, after the baseline, the list."""
    lines = []
    if recovered:
        lines.append(f"Moodle 已恢复正常读取。之前的问题（{recovered}）不用再处理。")
    lines += [remind_line(i, tz) for i in due_now]
    if first:
        lines.append(f'第一次读取 Moodle：现在有 {len(upcoming)} 项在接下来 {days} 天内截止。')
    elif added or changed or removed:
        lines.append(f'Moodle 有变化：新增 {len(added)} 项，改动 {len(changed)} 项，消失 {len(removed)} 项。')
        lines += ['新增：' + describe(i, tz) for i in added]
        for i in changed:
            before = i['before']
            note = f"（原来 {when(before['due'], tz)}）" if 'due' in i['changed'] else ''
            lines.append('改动：' + describe(i, tz) + note)
        lines += ['消失（可能被老师删除或隐藏）：' + describe(i, tz) for i in removed]
    elif not brief and not due_now and not recovered:
        lines.append('Moodle 没有变化。')
    if upcoming and (first or not brief):
        lines.append(f'接下来 {days} 天：')
        lines += ['- ' + describe(i, tz) for i in upcoming]
    return '\n'.join(lines)


def read_state(path, warnings):
    """The previous state, or {} for a missing file. An unreadable file is set aside, never fatal."""
    if not path.is_file():
        return {}
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(state, dict):
            raise ValueError('state is not an object')
        return state
    except (ValueError, OSError):
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        os.replace(path, path.with_name(f'{path.name}.broken-{stamp}'))
        warnings.append('state_reset')
        return {}


def write_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(dict(state, version=STATE_VERSION), ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(temp, path)


def emit(result, args):
    if args.quiet:
        if result.get('notify') and result.get('summary'):
            print(result['summary'])
        return 0
    if args.format == 'text':
        print(result['summary'])
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['ok'] else 2


def run(args):
    site, token, tz = load_settings(args.config)
    state_path = Path(args.state).expanduser() if args.state else home() / 'state.json'
    now = datetime.fromtimestamp(args.now, timezone.utc) if args.now is not None else datetime.now(timezone.utc)
    tiers = parse_tiers(args.remind)
    warnings = []
    state = read_state(state_path, warnings)
    days = max(args.days, -(-max(tiers or [0]) // 24))  # the timeline must cover the widest reminder tier
    try:
        if not site:
            raise MoodleError('not_configured')
        site = check_site(site)
        _, items, read_warnings, failed, current = collect(Moodle(site, token), site, now, days)
    except MoodleError as error:
        return emit(failure(error, state, state_path, now), args)
    warnings += read_warnings
    first = 'checked_at' not in state
    old = state.get('items', {})
    items = keep_unread(old, items, failed, current)
    timeline_ok = 'timeline' not in failed
    added, changed, removed = ([], [], []) if first else diff(old, items, current)
    due_now, record = reminders(items, state.get('reminded', {}), now.timestamp(), tiers, timeline_ok, baseline=first)
    horizon = now.timestamp() + args.days * 86400
    upcoming = sorted((i for i in items.values() if i.get('due') and now.timestamp() <= i['due'] <= horizon),
                      key=lambda i: (i['due'], i['id']))
    recovered = (state.get('last_error') or {}).get('code')
    write_state(state_path, {'checked_at': int(now.timestamp()), 'items': items, 'reminded': record})
    changed_any = first or bool(added or changed or removed)
    result = {'ok': True, 'first_run': first, 'changed': changed_any, 'notify': changed_any or bool(due_now or recovered),
              'summary': summary(first, added, changed, removed, upcoming, due_now, recovered, tz, args.days, brief=args.quiet),
              'reminders': due_now, 'recovered': recovered, 'added': added, 'updated': changed, 'removed': removed,
              'upcoming': upcoming, 'warnings': warnings}
    return emit(result, args)


def failure(error, state, state_path, now):
    """A failed read keeps the previous items untouched; the same error is told at most once per 24 hours."""
    message = ERRORS.get(error.code, f'Moodle 返回错误 {error.code}。')
    last = state.get('last_error') or {}
    repeat = last.get('code') == error.code and now.timestamp() - last.get('notified_at', 0) < ERROR_REPEAT_SECONDS
    notified_at = last.get('notified_at', 0) if repeat else int(now.timestamp())
    write_state(state_path, dict(state, last_error={'code': error.code, 'since': last.get('since') if last.get('code') == error.code
                                                    else int(now.timestamp()), 'notified_at': notified_at}))
    return {'ok': False, 'changed': False, 'notify': not repeat, 'error': error.code, 'function': error.function,
            'summary': message}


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
    p.add_argument('--remind', default=DEFAULT_TIERS, help='reminder tiers in hours before the due time, 0 = once after it')
    p.add_argument('--quiet', action='store_true', help='print only the text to tell, nothing when there is nothing new')
    p.add_argument('--now', type=float, help=argparse.SUPPRESS)  # tests: pretend it is this Unix time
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
    argv = sys.argv[1:] if argv is None else argv
    # Script-only schedulers (Hermes --no-agent) may not pass arguments: a bare run is "run --quiet".
    args = parser.parse_args(argv or ['run', '--quiet'])
    return args.handler(args)


if __name__ == '__main__':
    raise SystemExit(main())
