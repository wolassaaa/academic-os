"""Week 1 (#13): reminders carry course-side context; school submission closes them; Moodle calls are paced."""
import json
from datetime import datetime, timedelta, timezone

from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database
from academic_os.notifications import Notifications, summary_text
from academic_os.vendor.moodle_client import MoodleClient


def hub(tmp_path):
    settings = Settings(data_dir=tmp_path, secure_cookies=False)
    return Core(Database(settings.database_path), settings)


def moodle_item(core, due, submission='not_started', intro='<p>Write <b>1500</b> words &amp; cite sources.</p>'):
    evidence = {'activity': {'id': 20, 'cmid': 200, 'name': 'Essay', 'intro': intro}}
    return core.ingest('moodle', [{'source_id': 'moodle:activity:assign:200', 'title': 'Essay', 'course': 'Writing', 'kind': 'assignment',
                                   'due_at': due, 'submission_status': submission, 'url': 'https://moodle.example.test/mod/assign/view.php?id=200',
                                   'evidence_text': json.dumps(evidence)}])[0]


def bodies(core):
    return [n['document']['body'] for n in Notifications(core).list()]


def test_reminder_includes_course_submission_summary_and_link(tmp_path):
    core = hub(tmp_path)
    now = datetime.now(timezone.utc)
    moodle_item(core, (now + timedelta(hours=20)).isoformat())
    Notifications(core).generate(now)
    body = bodies(core)[0]
    assert '课程：Writing · 作业' in body
    assert '剩余 20.0 小时' in body
    assert '学校提交状态：未提交' in body
    assert '要求：Write 1500 words & cite sources.' in body
    assert '链接：https://moodle.example.test/mod/assign/view.php?id=200' in body


def test_manual_item_keeps_plain_reminder(tmp_path):
    core = hub(tmp_path)
    now = datetime.now(timezone.utc)
    core.create_item({'title': 'Read chapter', 'due_at': (now + timedelta(hours=5)).isoformat()})
    Notifications(core).generate(now)
    body = bodies(core)[0]
    assert '状态：pending' in body and '要求：' not in body and '链接：' not in body


def test_overdue_reminder_says_overdue(tmp_path):
    core = hub(tmp_path)
    now = datetime.now(timezone.utc)
    moodle_item(core, (now - timedelta(hours=3)).isoformat())
    Notifications(core).generate(now)
    assert '已逾期 3.0 小时' in bodies(core)[0]


def test_school_submission_closes_reminders(tmp_path):
    core = hub(tmp_path)
    now = datetime.now(timezone.utc)
    due = (now + timedelta(hours=20)).isoformat()
    moodle_item(core, due)
    notices = Notifications(core)
    notices.generate(now)
    assert any(n['state'] == 'delivered' for n in notices.list())
    before = len(notices.list())
    item = moodle_item(core, due, submission='submitted')
    assert item['status'] == 'submitted'
    # Later levels (3 h, due) no longer fire once the school records a submission.
    assert notices.generate(now + timedelta(hours=18))['considered'] == 0
    assert len(notices.list()) == before


def test_summary_is_plain_and_bounded():
    assert summary_text('<script>x</script><p>a&nbsp;&lt;b&gt;</p>') == 'x a <b>'
    assert len(summary_text('word ' * 100)) == 160 and summary_text('word ' * 100).endswith('…')
    assert summary_text(None) == ''


class Transport:
    def __init__(self):
        self.times = []

    def post_form(self, url, data, timeout_seconds):
        self.times.append(clock.now)
        return {}


class Clock:
    now = 100.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


clock = Clock()


def test_moodle_calls_are_spaced_out():
    transport = Transport()
    client = MoodleClient('https://moodle.example.test', 'token', transport=transport, min_interval_seconds=0.15, clock=clock, sleep=clock.sleep)
    for _ in range(3):
        client.call('core_webservice_get_site_info')
    gaps = [b - a for a, b in zip(transport.times, transport.times[1:])]
    assert all(abs(gap - 0.15) < 1e-9 for gap in gaps)


def test_no_wait_when_calls_are_already_slow():
    transport, waits = Transport(), []
    client = MoodleClient('https://moodle.example.test', 'token', transport=transport, clock=clock, sleep=waits.append)
    client.call('core_webservice_get_site_info')
    clock.now += 1.0
    client.call('core_webservice_get_site_info')
    assert waits == []
