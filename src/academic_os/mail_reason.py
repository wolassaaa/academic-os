"""Why a mail candidate exists and what to do with it: plain rules, no model.

Everything here is derived from what ingest already stored (the sender, the subject, the extracted date
node, the classification), so the reason can be shown for old candidates too and is never persisted.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from email.utils import parseaddr
from zoneinfo import ZoneInfo

from .mail_triage import linked_items, mail_evidence

TASK_WORDS = ('deadline', 'due', 'submit', 'submission', 'assignment', 'homework', 'quiz', 'exam', 'midterm', 'final',
              'project', 'essay', 'report', 'lab', 'registration', 'register',
              '截止', '作业', '提交', '测验', '考试', '报告', '报名', '实验')
NOTICE_WORDS = ('newsletter', 'seminar', 'workshop', 'webinar', 'talk', 'lecture', 'event', 'announcement', 'digest',
                '讲座', '活动', '通知', '公告', '周报', '简报')
ROLE_TEXT = {'deadline': '截止', 'submission': '提交', 'registration': '报名', 'event': '活动', 'unknown': ''}
ACTIONABLE_ROLES = {'deadline', 'submission', 'registration'}
ACTIONABLE_CATEGORIES = {'assignment', 'quiz', 'exam'}
SCHOOL_DOMAIN = re.compile(r'(?:^|\.)(?:edu|ac)(?:\.[a-z]{2})?$')


def _word(text, words):
    """The first listed word found in text; Latin words must stand alone ('due' is not 'duet')."""
    folded = text.casefold()
    for word in words:
        if word.isascii():
            if re.search(r'(?<![a-z])' + re.escape(word) + r'(?![a-z])', folded):
                return word
        elif word in folded:
            return word
    return None


def source_node(item):
    """Role and date of the extracted node, from the newest mail source id (mid:role:date:due|date)."""
    entries = mail_evidence(item)
    if not entries:
        return 'unknown', None
    parts = str(entries[-1].get('source_id', '')).split(':', 3)
    role = parts[1] if len(parts) > 1 and parts[1] in ROLE_TEXT else 'unknown'
    day = parts[2] if len(parts) > 2 and re.fullmatch(r'\d{4}-\d{2}-\d{2}', parts[2]) else None
    return role, day


def _when(value, zone):
    moment = datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(zone)
    return f'{moment.month}月{moment.day}日 {moment:%H:%M}'


def _day(value):
    year, month, day = value.split('-')
    return f'{int(month)}月{int(day)}日'


def explain(item, mail=None, timezone='UTC', sibling_roles=()):
    """Signals that made this mail a candidate, and one suggested action. Pure: same input, same answer.

    ``sibling_roles`` are the date roles of the other candidates from the same mail: a subject keyword speaks
    for the whole mail, so a date of unknown role next to an explicit deadline is most likely side information."""
    zone = ZoneInfo(timezone)
    mail = mail or {}
    signals = []
    sender = str(mail.get('from') or '')
    domain = parseaddr(sender)[1].casefold().rpartition('@')[2]
    if 'moodle' in sender.casefold():
        signals.append({'code': 'course_platform', 'text': '发件人是课程平台（Moodle）'})
    elif domain and SCHOOL_DOMAIN.search(domain):
        signals.append({'code': 'school_sender', 'text': '发件人是学校地址'})
    subject = str(mail.get('subject') or re.sub(r' · [a-z]+$', '', str(item.get('title', ''))))
    task_word = _word(subject, TASK_WORDS)
    notice_word = None if task_word else _word(subject, NOTICE_WORDS)
    if task_word:
        signals.append({'code': 'task_keyword', 'text': f'标题有“{task_word}”'})
    elif notice_word:
        signals.append({'code': 'notice_keyword', 'text': f'标题有“{notice_word}”'})
    role, day = source_node(item)
    due = item.get('source_due_at')
    label = ROLE_TEXT[role]
    if due:
        signals.append({'code': 'date_node', 'text': f'抽到{label}时间 {_when(due, zone)}'})
    elif day:
        signals.append({'code': 'date_node', 'text': f'抽到{label}日期 {_day(day)}（没写具体时间）'})
    classification = item.get('classification') or {}
    course = classification.get('course') or str(item.get('course') or '').strip()
    if course:
        source = '标题里有课程代码' if classification.get('course_status') == 'explicit_code' else '关联课程'
        signals.append({'code': 'course', 'text': f'{source} {course}'})
    category = classification.get('category') or item.get('kind')
    actionable = bool(task_word) or role in ACTIONABLE_ROLES or category in ACTIONABLE_CATEGORIES
    if item.get('review_state') == 'conflict':
        suggestion = {'code': 'resolve_conflict', 'action': 'review', 'text': '截止有冲突，先到工作台处理冲突再确认'}
    elif role == 'event':
        suggestion = {'code': 'ignore_event', 'action': 'ignore', 'text': '这个日期是活动或讲座，不是交作业的截止；不参加的话建议驳回'}
    elif role == 'unknown' and ACTIONABLE_ROLES & set(sibling_roles):
        suggestion = {'code': 'ignore_secondary', 'action': 'ignore', 'text': '同一封邮件已有明确的截止候选，这个日期多半是附带信息，建议驳回'}
    elif not actionable:
        text = '像是活动或讲座通知，不用交东西的话建议驳回' if role == 'event' or category == 'event' or notice_word \
            else '只是通知，没看到作业或截止字样，建议驳回'
        suggestion = {'code': 'ignore_notice', 'action': 'ignore', 'text': text}
    elif due:
        suggestion = {'code': 'confirm', 'action': 'confirm', 'text': f'建成待办，截止 {_when(due, zone)}'}
    elif day:
        suggestion = {'code': 'confirm_add_time', 'action': 'confirm', 'text': f'建成待办，截止 {_day(day)}；邮件没写时间，确认时请补上'}
    else:
        suggestion = {'code': 'confirm_add_date', 'action': 'confirm', 'text': '日期不明确，确认时请补日期'}
    summary = '；'.join(s['text'] for s in signals) or '学校来信里抽到了日期'
    return {'version': 1, 'signals': signals, 'summary': summary, 'suggestion': suggestion}


def attach(db, items, timezone):
    """Add ``mail_reason`` to each mail-backed item in place (read-only; nothing is stored)."""
    for item in items:
        if not mail_evidence(item):
            continue
        mail, siblings = None, []
        for key in item.get('mail_keys', [])[:1]:
            row = db.execute("SELECT json_remove(document,'$.body') FROM mail WHERE id=?", (key,)).fetchone()
            mail = json.loads(row[0]) if row else None
            siblings = [source_node(other)[0] for other in linked_items(db, key) if other['id'] != item['id']]
        item['mail_reason'] = explain(item, mail, timezone, siblings)
    return items
