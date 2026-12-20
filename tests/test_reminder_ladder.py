"""End-to-end reminder ladder: one formal item followed from 8 days before its deadline to 4 days after.

Every tier fires exactly once, repeated or restarted generation adds nothing, a deadline change restarts the ladder
and supersedes unsent reminders, a school "submitted" reading stops it (also after the owner saved a personal
status), and overdue reminders come only on local calendar days 0, 1 and 3. Synthetic data only."""
import json
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database
from academic_os.notifications import Notifications

HK = ZoneInfo('Asia/Hong_Kong')
BEFORE = ['7d', '5d', '3d', '1d', '3h', 'due']
RECORD = {'source_id': 'moodle:activity:assign:900', 'title': 'Fictional essay', 'course': 'DEMO1001',
          'kind': 'assignment', 'submission_status': 'not_started'}


def hub(tmp_path, **settings):
    config = Settings(data_dir=tmp_path, secure_cookies=False, **settings)
    return Core(Database(config.database_path), config)


def school(core, due, **changes):
    return core.ingest('moodle', [{**RECORD, 'due_at': due.isoformat(), **changes}])[0]


def rows(core, channel=None):
    with core.db.connect() as db:
        found = db.execute('SELECT id,channel,state,document FROM notifications WHERE item_id IS NOT NULL ORDER BY rowid').fetchall()
    return [{'id': r['id'], 'channel': r['channel'], 'state': r['state'], **json.loads(r['document'])}
            for r in found if channel is None or r['channel'] == channel]


def moments(due, start, end, step=timedelta(minutes=89)):
    """Generation times: a step that never lines up with the tiers, plus every tier boundary and the deadline."""
    found, at = set(), start
    while at <= end:
        found.add(at)
        at += step
    found |= {due - timedelta(hours=h) for h in (168, 120, 72, 24, 3, 0)}
    return sorted(t for t in found if start <= t <= end)


def count(core):
    with core.db.connect() as db:
        return db.execute('SELECT COUNT(*) FROM notifications').fetchone()[0]


def walk(core, times):
    notices = Notifications(core)
    for at in times:
        before = count(core)
        notices.generate(at)
        after = count(core)
        if after != before:  # a tier fired: the same moment again, or a restart (a fresh instance), adds nothing
            notices.generate(at)
            Notifications(core).generate(at)
            assert count(core) == after, at


def overdue_days(levels, due):
    return [(datetime.fromisoformat(level.split(':', 1)[1]).date() - due.astimezone(HK).date()).days
            for level in levels if level.startswith('overdue:')]


def test_one_item_gets_every_tier_exactly_once(tmp_path):
    core = hub(tmp_path)
    due = datetime(2026, 12, 18, 18, 0, tzinfo=HK)
    school(core, due)
    walk(core, moments(due, due - timedelta(days=8), due + timedelta(days=4)))
    levels = [r['level'] for r in rows(core, 'workbench')]
    assert levels[:len(BEFORE)] == BEFORE
    assert overdue_days(levels, due) == [0, 1, 3]
    assert len(levels) == len(BEFORE) + 3
    assert len({r['group_key'] for r in rows(core)}) == len(levels)


def test_deadline_change_restarts_the_ladder_and_supersedes_unsent_reminders(tmp_path):
    core = hub(tmp_path, feishu={'chat_id': 'fixture-chat'})
    due = datetime(2026, 12, 18, 18, 0, tzinfo=HK)
    school(core, due)
    moved_at = due - timedelta(hours=47)
    walk(core, moments(due, due - timedelta(days=8), moved_at))
    old = rows(core, 'feishu')
    assert [r['level'] for r in old] == ['7d', '5d', '3d'] and {r['state'] for r in old} == {'queued'}
    later = due + timedelta(days=3)
    school(core, later)  # the school moves the deadline; nothing old was sent to Feishu yet
    assert {r['state'] for r in rows(core, 'feishu')} == {'superseded'}
    walk(core, moments(later, moved_at, later + timedelta(days=4)))
    fresh = [r for r in rows(core, 'workbench') if datetime.fromisoformat(r['source_due_at']) == later]
    levels = [r['level'] for r in fresh]
    assert levels[:5] == ['5d', '3d', '1d', '3h', 'due']  # 119 h left when it moved: the ladder restarts at 5d
    assert overdue_days(levels, later) == [0, 1, 3] and len(levels) == 8
    assert len(rows(core, 'workbench')) == 3 + 8  # the old deadline got nothing after the move


@pytest.mark.parametrize('edit', [None, {'estimate_minutes': 120, 'status': 'pending'}, {'status': 'in_progress'}])
def test_school_submission_stops_reminders_even_after_a_personal_status_edit(tmp_path, edit):
    core = hub(tmp_path, feishu={'chat_id': 'fixture-chat'})
    due = datetime(2026, 12, 18, 18, 0, tzinfo=HK)
    item = school(core, due)
    notices = Notifications(core)
    notices.generate(due - timedelta(hours=47))
    if edit:
        item = core.update_item(item['id'], edit, item['version'])  # the board's edit form always sends status
    notices.generate(due - timedelta(hours=20))
    unsent = next(r for r in rows(core, 'feishu') if r['level'] == '1d')
    assert unsent['state'] == 'queued'
    submitted = school(core, due, submission_status='submitted')
    assert submitted['status'] == (edit or {}).get('status', 'submitted')  # the owner's own status is untouched
    while notices.dispatch_one(now=time.time() + 60):
        pass
    assert next(r for r in rows(core) if r['id'] == unsent['id'])['state'] == 'completed'
    count = len(rows(core))
    walk(core, moments(due, due - timedelta(hours=19), due + timedelta(days=6)))
    assert len(rows(core)) == count
    document = {'title': 'Fictional reminder', 'source_due_at': submitted['source_due_at'],
                'deadline_revision': submitted['deadline_revision'], 'mail_review_revision': 0}
    assert notices.queue('feishu', document, 'fixture-late-key', submitted['id']) is None
    school(core, due, submission_status='unknown')  # a failed read is not a reopened submission
    Notifications(core).generate(due + timedelta(hours=8))  # local day 1 after the deadline
    assert len(rows(core)) == count
    school(core, due, submission_status='not_started')  # the teacher reopened it: reminders resume
    Notifications(core).generate(due + timedelta(hours=8))
    assert len(rows(core)) > count


def test_first_full_sync_reminds_only_recently_overdue_items(tmp_path):
    core = hub(tmp_path)
    now = datetime(2026, 12, 15, 12, 0, tzinfo=HK)
    ages = {'day0': now - timedelta(hours=1), 'day1': datetime(2026, 12, 14, 10, 0, tzinfo=HK),
            'day2': datetime(2026, 12, 13, 10, 0, tzinfo=HK), 'day3': datetime(2026, 12, 12, 10, 0, tzinfo=HK),
            'day10': datetime(2026, 12, 5, 10, 0, tzinfo=HK), 'day40': datetime(2026, 11, 5, 10, 0, tzinfo=HK)}
    core.ingest('moodle', [{**RECORD, 'source_id': 'moodle:activity:assign:' + name, 'title': 'Fictional ' + name,
                            'due_at': due.isoformat()} for name, due in ages.items()])
    Notifications(core).generate(now)
    titles = sorted(r['title'].split(' · ', 1)[1] for r in rows(core, 'workbench'))
    assert titles == ['Fictional day0', 'Fictional day1', 'Fictional day3']


def test_overdue_days_follow_the_configured_timezone(tmp_path):
    core = hub(tmp_path)
    due = datetime(2026, 12, 18, 23, 0, tzinfo=HK)  # 15:00 UTC: the UTC date and the local date differ after 01:00 HK
    school(core, due)
    Notifications(core).generate(due + timedelta(hours=1, minutes=30))  # 00:30 HK on the 19th: local day 1
    Notifications(core).generate(due + timedelta(days=2, hours=1, minutes=30))  # local day 3
    Notifications(core).generate(due + timedelta(days=1, hours=1, minutes=30))  # local day 2: nothing
    assert overdue_days([r['level'] for r in rows(core, 'workbench')], due) == [1, 3]


def test_mail_deadline_without_a_time_is_reminded_at_end_of_day(tmp_path):
    core = hub(tmp_path)
    record = {'source_id': 'fixture-mail:deadline:2026-12-18:date', 'title': 'Fictional form · deadline', 'kind': 'task',
              'due_at': None, 'review_state': 'needs_analysis', 'evidence_text': 'Submit the form by 2026-12-18.'}
    item = core.ingest('gmail:school', [record])[0]
    Notifications(core).generate(datetime(2026, 12, 17, 12, 0, tzinfo=HK))
    assert rows(core) == []  # an unconfirmed candidate never reminds
    confirmed = core.review_mail_item(item['id'], 'confirm', item['version'], 'fixture-confirm')
    assert confirmed['review_state'] == 'needs_date' and confirmed['source_due_at'] is None
    Notifications(core).generate(datetime(2026, 12, 18, 0, 30, tzinfo=HK))
    reminder = rows(core, 'workbench')[0]
    assert reminder['level'] == '1d'  # 23.5 h before 23:59 on the 18th
    assert '时间未知' in reminder['body'] and '2026-12-18 23:59' in reminder['body']
    Notifications(core).generate(datetime(2026, 12, 18, 0, 30, tzinfo=HK))
    assert len(rows(core)) == 1
    timed = core.update_item(item['id'], {'source_due_at': '2026-12-18T10:00:00+08:00'}, confirmed['version'])
    Notifications(core).generate(datetime(2026, 12, 18, 8, 0, tzinfo=HK))
    assert [r['level'] for r in rows(core, 'workbench')] == ['1d', '3h']
    assert rows(core, 'workbench')[1]['source_due_at'] == timed['source_due_at']
