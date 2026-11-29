"""Week 1 (#13): Moodle reconciliation, R2 coverage, and the urgency digest Hermes reads."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from academic_os import reconcile
from academic_os.api import create_app
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database
from academic_os.kpi import weekly_report
from academic_os.moodle_process import collect_snapshot
from academic_os.security import Auth


def hub(tmp_path):
    settings = Settings(data_dir=tmp_path, secure_cookies=False)
    return Core(Database(settings.database_path), settings)


def iso(value):
    return value.isoformat().replace('+00:00', 'Z')


class Client:
    """Two courses; one calendar event (instance 99) that no dedicated list or course content explains."""
    def __init__(self, fail=None, events=None):
        self.fail = fail
        self.events = events if events is not None else [
            {"id": 1, "name": "Orphan quiz closes", "modulename": "quiz", "instance": 99, "timesort": 1800000000,
             "course": {"id": 11, "fullname": "Maths"}, "url": "https://moodle.example.test/mod/quiz/view.php?id=999"}]

    def call(self, name, params=None):
        if name == self.fail:
            raise RuntimeError('boom')
        if name == 'core_course_get_contents':
            return {10: [{"modules": [{"id": 200, "instance": 20, "modname": "assign", "name": "Essay"},
                                      {"id": 300, "modname": "lesson", "name": "Reading"}]}],
                    11: [{"modules": []}]}[params["courseid"]]
        return {
            "core_webservice_get_site_info": {"userid": 1},
            "core_enrol_get_users_courses": [{"id": 10, "fullname": "Writing"}, {"id": 11, "fullname": "Maths"}],
            "core_calendar_get_action_events_by_timesort": {"events": self.events},
            "mod_assign_get_assignments": {"courses": [{"id": 10, "assignments": [{"id": 20, "cmid": 200, "name": "Essay", "duedate": 1800000000}]}]},
            "mod_quiz_get_quizzes_by_courses": {"quizzes": []},
            "mod_assign_get_submission_status": {"lastattempt": {"submission": {"status": "submitted"}}},
        }[name]


def test_snapshot_reports_steps_courses_and_unresolved_events():
    result = collect_snapshot({}, client=Client())
    extra = result['reconcile']
    assert extra['steps']['courses'] == {'ok': True, 'count': 2}
    assert extra['steps']['assignments']['count'] == 1 and extra['steps']['action_events']['count'] == 1
    assert extra['steps']['submission']['counts'] == {'submitted': 1, 'unknown': 1}
    assert [u['title'] for u in extra['unresolved']] == ['Orphan quiz closes']
    assert {c['name'] for c in extra['courses']} == {'Writing', 'Maths'}
    # The orphan event is still not invented as a record.
    assert sorted(r['title'] for r in result['records']) == ['Essay', 'Reading']


def test_failed_course_contents_are_named_per_course():
    extra = collect_snapshot({}, client=Client(fail='core_course_get_contents'))['reconcile']
    assert extra['steps']['contents'] == {'ok': False, 'count': 0, 'failed_course_ids': [10, 11]}
    assert not any(c['contents_ok'] for c in extra['courses'])


def test_reconciliation_coverage_counts_unresolved_as_missing(tmp_path):
    core = hub(tmp_path)
    payload = collect_snapshot({}, client=Client())
    core.ingest('moodle', payload['records'])
    report = reconcile.record(core, payload)
    assert (report['listed'], report['in_academic_os']) == (3, 2)
    assert report['coverage'] == 0.6667
    assert [m['reason'] for m in report['missing']] == ['action_event_without_module_identity']
    maths = next(c for c in report['courses'] if c['name'] == 'Maths')
    assert (maths['activities'], maths['in_academic_os'], maths['unresolved']) == (1, 0, 1)
    writing = next(c for c in report['courses'] if c['name'] == 'Writing')
    assert (writing['activities'], writing['in_academic_os'], writing['without_due']) == (2, 2, 1)
    kpi = weekly_report(core)['kpis']['R2_moodle_coverage']
    assert kpi['value'] == 0.6667 and kpi['verdict'] == 'fail' and kpi['missing'] == 1


def test_full_coverage_and_disappeared_activities_only_on_complete_snapshots(tmp_path):
    core = hub(tmp_path)
    first = collect_snapshot({}, client=Client(events=[]))
    core.ingest('moodle', first['records'])
    assert reconcile.record(core, first)['coverage'] == 1.0
    partial = {'complete': False, 'records': [r for r in first['records'] if r['title'] == 'Essay'], 'errors': ['x'], 'reconcile': first['reconcile']}
    assert reconcile.record(core, partial)['not_in_snapshot'] == []
    complete = {**partial, 'complete': True, 'errors': []}
    assert reconcile.record(core, complete)['not_in_snapshot'] == ['moodle:activity:lesson:300']


def test_collect_moodle_records_reconciliation(tmp_path, monkeypatch):
    import json
    from academic_os import sources
    core = hub(tmp_path)
    payload = collect_snapshot({}, client=Client())

    class Done:
        returncode = 0
        def communicate(self, input=None, timeout=None):
            return json.dumps(payload), ''
    monkeypatch.setattr(sources.subprocess, 'Popen', lambda *a, **k: Done())
    monkeypatch.setattr('academic_os.security.SecretStore.get', lambda self, ref: '{"site_url": "https://moodle.example.test", "token": "t"}')
    sources.collect_moodle(core)
    assert reconcile.latest(core)['listed'] == 3


def test_weekly_digest_buckets_and_missing(tmp_path):
    core = hub(tmp_path)
    now = datetime.now(timezone.utc)
    for title, delta in (('Overdue', -1), ('Soon', 2), ('Week', 5), ('Later', 20)):
        core.create_item({'title': title, 'due_at': iso(now + timedelta(days=delta))})
    core.create_item({'title': 'Undated'})
    core.create_item({'title': 'Done', 'status': 'completed', 'due_at': iso(now + timedelta(days=1))})
    digest = reconcile.weekly_digest(core, now=now)
    assert digest['counts'] == {'overdue': 1, 'due_72h': 1, 'due_7d': 1, 'later': 1, 'no_date': 1, 'missing': 1}
    assert digest['due_72h'][0]['title'] == 'Soon' and 1.9 < digest['due_72h'][0]['days_remaining'] <= 2
    assert digest['missing'][0]['title'] == 'Overdue' and digest['missing'][0]['submission'] == 'unknown'
    assert digest['moodle'] is None


def test_digest_uses_moodle_submission_state(tmp_path):
    core = hub(tmp_path)
    due = iso(datetime.now(timezone.utc) - timedelta(hours=2))
    core.ingest('moodle', [{'source_id': 'moodle:activity:quiz:5', 'title': 'Quiz', 'course': 'C', 'kind': 'quiz', 'due_at': due, 'submission_status': 'in_progress'}])
    digest = reconcile.weekly_digest(core)
    assert digest['overdue'][0]['submission'] == 'in_progress'
    assert digest['counts']['missing'] == 1


def test_api_endpoints_require_auth(tmp_path):
    core = hub(tmp_path)
    token = Auth(core.db, core.settings).issue_token('agent', ['read'])
    client, agent = TestClient(create_app(core)), {'Authorization': 'Bearer ' + token}
    for path in ('/api/v1/digest/weekly', '/api/v1/moodle/reconciliation'):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=agent).status_code == 200
    assert client.get('/api/v1/moodle/reconciliation', headers=agent).json()['status'] == 'not_available'
