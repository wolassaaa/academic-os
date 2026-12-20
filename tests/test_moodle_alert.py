"""A Moodle that cannot be read is pushed once per outage and once on recovery, never left only inside health()."""
import json
from datetime import datetime, timedelta, timezone

from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database
from academic_os.notifications import Notifications


def hub(tmp_path, **overrides):
    settings = Settings(data_dir=tmp_path, secure_cookies=False, moodle={'enabled': True}, **overrides)
    return Core(Database(settings.database_path), settings)


def queued(core, prefix):
    with core.db.connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM notifications WHERE unique_key LIKE ? ORDER BY created_at", (prefix + '%',))]


def last_success(core, hours_ago):
    when = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
    with core.db.transaction() as db:
        db.execute("UPDATE sources SET last_success=? WHERE id='moodle'", (when,))


def test_an_unreadable_moodle_is_pushed_once_then_recovery_once(tmp_path):
    core = hub(tmp_path, feishu={'chat_id': 'chat'})
    notices = Notifications(core)
    core.ingest('moodle', [])
    core.source_health('moodle', False, 'moodle_unreadable')
    last_success(core, 3)
    notices.health_alerts()
    notices.health_alerts()
    alerts = queued(core, 'source-failing:')
    assert {a['channel'] for a in alerts} == {'workbench', 'feishu'}
    document = json.loads(alerts[0]['document'])
    assert 'Moodle' in document['title']
    assert '不代表没有作业' in document['body']

    core.ingest('moodle', [])
    notices.health_alerts()
    notices.health_alerts()
    assert len(queued(core, 'source-recovered:')) == 2
    # A later, separate outage is a new incident.
    core.source_health('moodle', False, 'RuntimeError')
    last_success(core, 4)
    notices.health_alerts()
    assert len(queued(core, 'source-failing:')) == 4


def test_a_short_hiccup_is_not_pushed(tmp_path):
    core = hub(tmp_path)
    core.ingest('moodle', [])
    core.source_health('moodle', False, 'moodle_unreadable')
    last_success(core, 1)
    Notifications(core).health_alerts()
    assert queued(core, 'source-failing:') == []


def test_a_moodle_that_never_worked_is_pushed(tmp_path):
    core = hub(tmp_path)
    notices = Notifications(core)  # the running service, then its first read fails
    core.source_health('moodle', False, 'moodle_unreadable')
    notices.health_alerts()
    alerts = queued(core, 'source-failing:')
    assert len(alerts) == 1
    assert '从未' in json.loads(alerts[0]['document'])['body']


def test_a_disabled_moodle_is_not_pushed(tmp_path):
    settings = Settings(data_dir=tmp_path, secure_cookies=False, moodle={'enabled': False})
    core = Core(Database(settings.database_path), settings)
    core.source_health('moodle', False, 'moodle_unreadable')
    Notifications(core).health_alerts()
    assert queued(core, 'source-failing:') == []


def partial_read(core):
    # A snapshot with complete=False (one course's contents or a "warnings" reply): collect_moodle refreshes
    # last_success, then marks the source as an error. For some accounts that is the normal state.
    core.ingest('moodle', [])
    core.source_health('moodle', False, 'moodle_incomplete_snapshot')


def test_recovery_into_partial_reads_is_pushed_and_the_next_outage_too(tmp_path):
    core = hub(tmp_path)
    notices = Notifications(core)
    partial_read(core)
    notices.health_alerts()
    assert queued(core, 'source-') == []
    core.source_health('moodle', False, 'moodle_unreadable')  # token revoked
    last_success(core, 3)
    notices.health_alerts()
    assert len(queued(core, 'source-failing:')) == 1
    partial_read(core)  # token fixed: reads are partial again, as before
    notices.health_alerts()
    notices.health_alerts()
    assert len(queued(core, 'source-recovered:')) == 1
    core.source_health('moodle', False, 'moodle_unreadable')  # a second, separate outage
    last_success(core, 4)
    notices.health_alerts()
    assert len(queued(core, 'source-failing:')) == 2


def test_a_failed_read_from_before_this_start_is_not_pushed_at_start(tmp_path):
    core = hub(tmp_path, feishu={'chat_id': 'chat'})
    core.ingest('moodle', [])
    core.source_health('moodle', False, 'RuntimeError')  # the last read before the PC was switched off overnight
    last_success(core, 9)
    notices = Notifications(core)  # the service starts again; its first round runs before any new read
    notices.health_alerts()
    assert queued(core, 'source-') == []
    core.ingest('moodle', [])  # the first read of the morning works
    notices.health_alerts()
    assert queued(core, 'source-') == []
    core.source_health('moodle', False, 'moodle_unreadable')  # a read that fails while running is still pushed
    last_success(core, 3)
    notices.health_alerts()
    assert {a['channel'] for a in queued(core, 'source-failing:')} == {'workbench', 'feishu'}
