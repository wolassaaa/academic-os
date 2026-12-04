"""Build a disposable demo instance with fictional courses, mail and study blocks.

For screenshots and screen recordings only. Every course, person, address and mail
below is invented; nothing is read from Gmail, Moodle, a calendar or Credential Manager.

    python scripts/demo-data.py --output demo
    python -m academic_os.cli --config demo/config.json run      # source checkout
    AcademicOS.exe --cli --config demo/config.json run           # portable package

The output directory must not exist yet: the script never touches an existing
configuration or database. Ports default to 8775/8776 so a demo can run next to a
real instance on 8765/8766.
"""
from __future__ import annotations

import argparse
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from academic_os.config import Settings  # noqa: E402
from academic_os.core import Core  # noqa: E402
from academic_os.db import Database, dumps  # noqa: E402
from academic_os.planner import generate_plan  # noqa: E402
from academic_os.security import Auth  # noqa: E402

ACCOUNT = 'demo'  # mail keys are "demo:<id>", candidates come from source "gmail:demo"
TEACHER = 'course-office@school.example'  # RFC 2606 reserved domain

COURSES = {
    'DEMO 1010': '数据结构（虚构课程）',
    'DEMO 2020': '学术英语写作（虚构课程）',
    'DEMO 3030': '线性代数（虚构课程）',
}


def local(tz, days, hour, minute=0, now=None):
    base = (now or datetime.now(timezone.utc)).astimezone(tz)
    day = (base + timedelta(days=days)).date()
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)


def add_mail(core, mid, subject, body, received):
    doc = {'id': mid, 'key': f'{ACCOUNT}:{mid}', 'account': ACCOUNT, 'subject': subject,
           'from': f'DEMO 课程办公室 <{TEACHER}>', 'body': body,
           'received_at': received.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'), 'date_nodes': []}
    with core.db.transaction() as db:
        db.execute('INSERT INTO mail VALUES(?,?,?,?)', (doc['key'], ACCOUNT, dumps(doc), doc['received_at']))
    return doc


def build(output: Path, port: int, password: str):
    output = output.resolve()
    if output.exists():
        raise SystemExit(f'{output} already exists; choose a new directory (the script never reuses data).')
    settings = Settings(data_dir=output / 'data', port=port, dashboard_port=port + 1, secure_cookies=False,
                        availability={'weekdays': [0, 1, 2, 3, 4, 5, 6], 'start': '09:00', 'end': '22:00', 'block_minutes': 60})
    output.mkdir(parents=True)
    core = Core(Database(settings.database_path), settings)
    Auth(core.db, settings).set_password('demo', password)
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(timezone.utc)

    # 1) Formal assignments and an exam (what Moodle sync would produce).
    formal = [
        {'title': '作业 3：二叉搜索树实现', 'course': 'DEMO 1010', 'kind': 'assignment', 'due_at': local(tz, 3, 23, 59), 'estimate_minutes': 240},
        {'title': 'Essay draft: Campus sustainability', 'course': 'DEMO 2020', 'kind': 'assignment', 'due_at': local(tz, 5, 18), 'estimate_minutes': 180},
        {'title': '小测 2：特征值与特征向量', 'course': 'DEMO 3030', 'kind': 'quiz', 'due_at': local(tz, 2, 10), 'estimate_minutes': 60},
        {'title': '期中考试复习', 'course': 'DEMO 3030', 'kind': 'exam', 'due_at': local(tz, 6, 9, 30), 'estimate_minutes': 180},
        {'title': '阅读报告：Peer review 互评', 'course': 'DEMO 2020', 'kind': 'assignment', 'due_at': local(tz, 1, 12), 'estimate_minutes': 45},
        {'title': '实验 2：链表调试', 'course': 'DEMO 1010', 'kind': 'assignment', 'due_at': local(tz, -1, 23, 59), 'estimate_minutes': 90, 'status': 'completed'},
    ]
    for spec in formal:
        core.create_item({**spec, 'due_at': spec['due_at'].isoformat()}, 'demo')

    # 2) Mail: one plain notice and two that carry deadlines (pending candidates to review).
    add_mail(core, 'notice-1', '[DEMO 1010] 本周答疑时间调整',
             '同学们好，本周四的答疑改到周五 14:00–15:00，地点不变（虚构教室 A101）。\n这是一封演示邮件。', now - timedelta(hours=20))
    add_mail(core, 'lab-3', '[DEMO 1010] Lab 3 released — submit by next Monday',
             'Lab 3 (hash tables) is now on the course site. Please submit before next Monday 23:59.\nThis is a fictional demo message.', now - timedelta(hours=6))
    add_mail(core, 'seminar', '[DEMO 2020] 写作工作坊报名',
             '学术写作工作坊下周三晚上举行，请在本周五前报名。名额 30 人。\n这是一封演示邮件。', now - timedelta(hours=3))
    core.ingest(f'gmail:{ACCOUNT}', [
        {'source_id': 'lab-3:deadline:date', 'title': 'Lab 3: hash tables', 'course': 'DEMO 1010', 'kind': 'assignment',
         'due_at': local(tz, 7, 23, 59).isoformat(), 'estimate_minutes': 120, 'review_state': 'needs_analysis',
         'evidence_text': 'Please submit before next Monday 23:59.'},
        {'source_id': 'seminar:registration:date', 'title': '写作工作坊报名', 'course': 'DEMO 2020', 'kind': 'task',
         'due_at': local(tz, 4, 23, 59).isoformat(), 'estimate_minutes': 10, 'review_state': 'needs_analysis',
         'evidence_text': '请在本周五前报名。'},
    ])

    # 3) Planner v2: split work into study blocks and confirm the draft, as the owner would.
    plan = generate_plan(core.list_items(), [], settings, now, 7)
    if plan['changes']:
        draft = core.create_draft(plan['changes'], 'demo-plan', 'demo', {'unplaced': plan['unplaced'], 'notes': plan['notes']})
        core.confirm_draft(draft['id'], 'demo-plan', 'demo')

    settings.save(output / 'config.json')
    blocks = sum(len(c.get('blocks') or [c]) for c in plan['changes'])
    return output, blocks, len(plan['unplaced'])


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--output', type=Path, required=True, help='New directory for config.json and data/')
    parser.add_argument('--port', type=int, default=8775, help='Workbench port; the read-only board uses port+1')
    parser.add_argument('--password', help='Demo login password (default: random, printed once)')
    args = parser.parse_args()
    password = args.password or secrets.token_urlsafe(9)
    if len(password) < 8:
        raise SystemExit('Password must be at least 8 characters')
    output, blocks, unplaced = build(args.output, args.port, password)
    print(f'Demo instance: {output / "config.json"}')
    print(f'Study blocks scheduled: {blocks}; unplaced items: {unplaced}')
    print(f'Login: demo / {password}   ->  http://127.0.0.1:{args.port}/board/')


if __name__ == '__main__':
    main()
