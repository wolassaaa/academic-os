"""The morning brief never calls a day quiet when no source was ever read ("never read" is not "no homework"),
and it lists work that is past due and not submitted, up to local day 3. Synthetic data only."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from academic_os.brief import morning_brief
from academic_os.config import Settings
from academic_os.core import Core, utcnow
from academic_os.db import Database

HK = ZoneInfo('Asia/Hong_Kong')
QUIET = '72 小时内没有截止'


def hub(tmp_path, **settings):
    config = Settings(data_dir=tmp_path, secure_cookies=False, **settings)
    core = Core(Database(config.database_path), config)
    core.db.set_meta('heartbeat', utcnow())  # a live worker, so only the source state can make the brief unhealthy
    return core


def record(title, due, **changes):
    return {'source_id': 'moodle:activity:assign:' + title, 'title': title, 'course': 'DEMO1001', 'kind': 'assignment',
            'due_at': due.isoformat(), 'submission_status': 'not_started', **changes}


def test_nothing_connected_is_not_a_quiet_day(tmp_path):
    brief = morning_brief(hub(tmp_path))
    assert brief['health'] != '正常' and '未连接任何来源' in brief['health']
    assert QUIET not in brief['text'] and '无法判断' in brief['text']


def test_configured_source_that_never_succeeded_is_not_a_quiet_day(tmp_path):
    core = hub(tmp_path, moodle={'enabled': True})
    assert '从未同步成功' in morning_brief(core)['health']  # configured, never run
    core.source_health('moodle', False, 'fixture_error')
    brief = morning_brief(core)
    assert '从未同步成功' in brief['health'] and 'Moodle' in brief['health']
    assert QUIET not in brief['text'] and '无法判断' in brief['text']


def test_one_successful_source_allows_a_quiet_day(tmp_path):
    core = hub(tmp_path, moodle={'enabled': True})
    core.ingest('moodle', [])
    brief = morning_brief(core)
    assert brief['health'] == '正常'
    assert brief['text'].splitlines()[-1] == '今天没有学习块，72 小时内没有截止。'


def test_unsynced_configured_source_is_named_next_to_a_working_one(tmp_path):
    core = hub(tmp_path, moodle={'enabled': True})
    core.ingest('gmail:fixture', [])
    assert morning_brief(core)['health'] == '从未同步成功：Moodle'


def test_a_source_that_worked_once_and_fails_now_is_not_a_quiet_day(tmp_path):
    core = hub(tmp_path, moodle={'enabled': True})
    core.ingest('moodle', [])
    with core.db.transaction() as db:  # the last good read was two weeks ago (token revoked, site down since)
        db.execute("UPDATE sources SET last_success=? WHERE id='moodle'", ('2026-12-01T00:00:00+00:00',))
    core.source_health('moodle', False, 'moodle_unreadable')
    brief = morning_brief(core)
    assert brief['health'] == '读取失败：Moodle'
    assert QUIET not in brief['text'] and '无法确认' in brief['text']


def test_a_failure_minutes_after_a_good_read_is_named(tmp_path):
    core = hub(tmp_path, moodle={'enabled': True})
    core.ingest('moodle', [])
    core.source_health('moodle', False, 'moodle_unreadable')  # not stale yet: the last success was just now
    brief = morning_brief(core)
    assert brief['health'] == '读取失败：Moodle' and QUIET not in brief['text']


def test_one_working_source_does_not_vouch_for_a_failing_one(tmp_path):
    core = hub(tmp_path, moodle={'enabled': True})
    core.ingest('moodle', [])
    core.ingest('gmail:fixture', [])
    core.source_health('moodle', False, 'moodle_unreadable')
    assert QUIET not in morning_brief(core)['text']


def test_recent_overdue_work_is_listed_until_day_three(tmp_path):
    core = hub(tmp_path)
    now = datetime(2026, 12, 15, 8, 30, tzinfo=HK)
    late = now - timedelta(hours=6)
    items = core.ingest('moodle', [record('Six hours late', late), record('Three days late', datetime(2026, 12, 12, 10, 0, tzinfo=HK)),
                                   record('Four days late', datetime(2026, 12, 11, 10, 0, tzinfo=HK)),
                                   record('Handed in', late, submission_status='submitted'), record('Handed in after edit', late)])
    edited = core.update_item(items[4]['id'], {'status': 'pending', 'estimate_minutes': 60}, items[4]['version'])
    core.ingest('moodle', [record('Handed in after edit', late, submission_status='submitted')])
    assert core.get_item(edited['id'])['status'] == 'pending'  # the owner's status stays; the school fact still counts
    brief = morning_brief(core, now.astimezone(timezone.utc))
    assert [o['title'] for o in brief['overdue']] == ['Three days late', 'Six hours late']
    assert brief['overdue'][1]['hours_overdue'] == 6.0
    text = brief['text']
    assert '已逾期未提交' in text and 'Six hours late' in text and 'Three days late' in text
    assert 'Four days late' not in text and 'Handed in' not in text and QUIET not in text


def test_confirmed_mail_date_without_time_is_listed_as_time_unknown(tmp_path):
    core = hub(tmp_path)
    record = {'source_id': 'fixture-mail:deadline:2026-12-16:date', 'title': 'Fictional form · deadline', 'kind': 'task',
              'due_at': None, 'review_state': 'needs_analysis', 'evidence_text': 'Return the form by 2026-12-16.'}
    item = core.ingest('gmail:school', [record])[0]
    core.review_mail_item(item['id'], 'confirm', item['version'], 'fixture-confirm')
    brief = morning_brief(core, datetime(2026, 12, 15, 8, 30, tzinfo=HK).astimezone(timezone.utc))
    assert [(d['title'], d['due_at'], d['time_unknown'], d['hours_remaining']) for d in brief['due_72h']] == \
        [('Fictional form · deadline', None, True, 39.5)]
    assert '时间未知' in brief['text']


def test_a_source_switched_off_in_settings_does_not_block_a_quiet_day(tmp_path):
    mailbox = [{'id': 'fixture', 'username': 'student@example.invalid', 'host': 'imap.example.invalid', 'secret_ref': 'fixture-ref'}]
    core = hub(tmp_path, moodle={'enabled': True}, imap_accounts=mailbox)
    core.ingest('moodle', [])
    with core.db.transaction() as db:  # Moodle was switched off two weeks ago; its health row is kept
        db.execute("UPDATE sources SET last_success=? WHERE id='moodle'", ('2026-12-01T00:00:00+00:00',))
    core.source_health('moodle', False, 'moodle_unreadable')
    core = hub(tmp_path, moodle={'enabled': False}, imap_accounts=mailbox)
    core.ingest('gmail:fixture', [])  # the only source in use reads fine
    brief = morning_brief(core)
    assert brief['health'] == '正常'
    assert brief['text'].splitlines()[-1] == '今天没有学习块，72 小时内没有截止。'
