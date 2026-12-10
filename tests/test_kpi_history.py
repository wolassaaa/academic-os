"""Week 1 (#11/#13): history behind R1 missed deadlines, R6 daily use, H2 availability and H3 sync success."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from academic_os import history
from academic_os.api import create_app
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database
from academic_os.kpi import weekly_report
from academic_os.security import Auth
from academic_os.worker import Worker

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def hub(tmp_path):
    settings = Settings(data_dir=tmp_path, secure_cookies=False)
    return Core(Database(settings.database_path), settings)


def rows(core, sql):
    with core.db.connect() as db:
        return db.execute(sql).fetchall()


def test_every_sync_attempt_is_kept_and_rated(tmp_path):
    core = hub(tmp_path)
    for ok in (True, True, False, True):
        core.source_health('moodle', ok)
    core.source_health('gmail:main', False, error='timeout')
    assert len(rows(core, 'SELECT * FROM source_runs')) == 5
    h3 = weekly_report(core)['kpis']['H3_sync_success_rate']
    assert h3['value'] == 0.6 and h3['runs'] == 5 and h3['verdict'] == 'fail'
    assert h3['by_source'] == {'gmail:main': {'ok': 0, 'runs': 1}, 'moodle': {'ok': 3, 'runs': 4}}


def test_sync_history_outside_the_window_is_ignored_and_pruned(tmp_path):
    core = hub(tmp_path)
    with core.db.transaction() as db:
        history.record_source_run(db, 'moodle', False, now=NOW - timedelta(days=45))
        history.record_source_run(db, 'moodle', False, now=NOW - timedelta(days=10))
        history.record_source_run(db, 'moodle', True, now=NOW - timedelta(days=1))
    assert len(rows(core, 'SELECT * FROM source_runs')) == 2  # the 45-day-old row was pruned
    assert weekly_report(core, now=NOW)['kpis']['H3_sync_success_rate']['value'] == 1.0


def test_worker_heartbeat_records_uptime_minutes(tmp_path, monkeypatch):
    # Freeze the uptime clock: two real heartbeats can straddle a minute boundary and record two rows (flaky on CI).
    fixed = datetime.now(timezone.utc).replace(second=30, microsecond=0)
    monkeypatch.setattr(history, '_now', lambda now=None: now or fixed)
    core = hub(tmp_path)
    worker = Worker(core)
    assert worker.acquire()
    assert worker.heartbeat() and worker.heartbeat()
    assert len(rows(core, 'SELECT * FROM uptime_minutes')) == 1  # same minute, one row
    assert weekly_report(core, now=fixed)['kpis']['H2_availability']['value'] == 1.0


def test_availability_counts_gaps_from_the_first_heartbeat(tmp_path):
    core = hub(tmp_path)
    start = NOW - timedelta(minutes=99)
    with core.db.transaction() as db:
        for minute in range(100):
            if not 40 <= minute < 50:  # ten minutes down
                history.record_uptime(db, now=start + timedelta(minutes=minute))
    h2 = weekly_report(core, now=NOW)['kpis']['H2_availability']
    assert (h2['up_minutes'], h2['window_minutes'], h2['value']) == (90, 100, 0.9)
    assert h2['verdict'] == 'fail'


def test_board_and_agent_use_are_recorded_once_per_day(tmp_path):
    core = hub(tmp_path)
    auth = Auth(core.db, core.settings)
    auth.set_password('owner', 'a-strong-password-123')
    token = auth.issue_token('agent', ['read'])
    client = TestClient(create_app(core))
    client.get('/api/v1/kpi')  # anonymous: not use
    assert rows(core, 'SELECT * FROM usage_days') == []
    client.get('/api/v1/kpi', headers={'Authorization': 'Bearer ' + token})
    assert client.post('/api/v1/login', json={'username': 'owner', 'password': 'a-strong-password-123'}).status_code == 200
    for _ in range(3):
        assert client.get('/api/v1/kpi').status_code == 200
    assert sorted(r[0] for r in rows(core, 'SELECT channel FROM usage_days')) == ['agent', 'board']
    r6 = weekly_report(core)['kpis']['R6_daily_use']
    assert r6['value'] == 1 and len(r6['agent_days']) == 1


def test_daily_use_counts_board_days_in_the_owner_timezone(tmp_path):
    core = hub(tmp_path)  # Asia/Hong_Kong by default
    late = datetime(2026, 11, 29, 17, 0, tzinfo=timezone.utc)  # 01:00 on the 30th in Hong Kong
    assert history.local_day(core, late) == '2026-11-30'
    for offset in range(6):
        history.record_usage(core, 'board', now=NOW - timedelta(days=offset))
    history.record_usage(core, 'agent', now=NOW - timedelta(days=6))
    r6 = weekly_report(core, now=NOW)['kpis']['R6_daily_use']
    assert r6['value'] == 6 and r6['target'] == 6 and r6['verdict'] == 'pass'
    assert r6['agent_days'] == ['2026-11-24']


def test_missed_deadline_candidates_are_open_formal_items_past_due_in_the_window(tmp_path):
    core = hub(tmp_path)
    now = datetime.now(timezone.utc)

    def add(title, hours, status=None):
        item = core.create_item({'title': title, 'due_at': (now + timedelta(hours=hours)).isoformat()})
        if status:
            item = core.update_item(item['id'], {'status': status}, item['version'])
        return item

    missed = add('Missed essay', -30)
    add('Done on time', -20, 'completed')
    add('Still ahead', 20)
    add('Long ago', -24 * 10)
    r1 = weekly_report(core)['kpis']['R1_missed_deadlines']
    assert r1['value'] == 1 and r1['verdict'] == 'fail'
    assert [c['id'] for c in r1['candidates']] == [missed['id']]


def test_no_missed_deadlines_passes(tmp_path):
    core = hub(tmp_path)
    core.create_item({'title': 'Ahead', 'due_at': (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()})
    r1 = weekly_report(core)['kpis']['R1_missed_deadlines']
    assert r1['value'] == 0 and r1['verdict'] == 'pass'


def test_usage_days_are_pruned_like_the_other_history_tables(tmp_path):
    core = hub(tmp_path)
    now = datetime.now(timezone.utc)
    with core.db.transaction() as db:
        db.execute("INSERT INTO usage_days(day,channel) VALUES(?,?)", ((now - timedelta(days=history.KEEP_DAYS + 5)).date().isoformat(), "board"))
    history.record_usage(core, "board", now=now)
    days = [r["day"] for r in rows(core, "SELECT day FROM usage_days")]
    assert days == [history.local_day(core, now)]
