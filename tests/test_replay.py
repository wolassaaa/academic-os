"""Semester replay: lead time, missed-deadline candidates, mail precision, planner replay, read-only, mail dry run.

All data is invented: a fictional course "Demo 101" and example.test mail.
"""
import asyncio
import csv
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from academic_os import cli
from academic_os.api import create_app
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database
from academic_os.notifications import Notifications
from academic_os.providers import ProviderError
from academic_os.replay import mail_dry_run, read_labels, render_markdown, replay_report, write_labels
from academic_os.security import Auth

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)
TABLES = ('items', 'source_records', 'jobs', 'notifications', 'audit', 'calendar_mappings', 'meta', 'mail', 'mail_feed',
          'mail_consumers', 'cursors', 'conflicts', 'drafts', 'operations', 'sources', 'source_runs')


def hub(tmp_path, **overrides):
    settings = Settings(data_dir=tmp_path, secure_cookies=False, **overrides)
    return Core(Database(settings.database_path), settings)


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def snapshot(core):
    with core.db.connect() as db:
        return {t: db.execute(f'SELECT COUNT(*), COALESCE(SUM(LENGTH(CAST(rowid AS TEXT))),0) FROM {t}').fetchone()[:] for t in TABLES}


def backdate(core, item_id, seen):
    """Pretend Academic OS first held the item at `seen` (ingest stamps the real clock)."""
    with core.db.transaction() as db:
        item = core._get(db, item_id)
        item['created_at'] = seen.isoformat()
        for evidence in item['evidence']:
            evidence['observed_at'] = seen.isoformat()
        core._put(db, item)


def moodle(core, cmid, title, due, seen, submission='submitted', kind='assignment', opened=None, estimate=None):
    activity = {'id': cmid, 'cmid': cmid, 'name': title}
    if opened:
        activity['allowsubmissionsfromdate'] = int(opened.timestamp())
    record = {'source_id': f'moodle:activity:assign:{cmid}', 'title': title, 'course': 'Demo 101', 'kind': kind,
              'due_at': due.isoformat(), 'submission_status': submission, 'evidence_text': json.dumps({'activity': activity})}
    if estimate:
        record['estimate_minutes'] = estimate
    item = core.ingest('moodle', [record])[0]
    backdate(core, item['id'], seen)
    return item['id']


def semester(core):
    ids = {
        'early': moodle(core, 1, 'Essay 1', at('2026-10-10T15:59:00'), at('2026-10-01T02:00:00')),
        'late_seen': moodle(core, 2, 'Lab 2', at('2026-10-20T15:59:00'), at('2026-10-19T15:59:00')),
        'unsubmitted': moodle(core, 3, 'Report 3', at('2026-11-05T15:59:00'), at('2026-10-01T02:00:00'), submission='not_started'),
        'opened': moodle(core, 4, 'Quiz 4', at('2026-11-20T15:59:00'), NOW, opened=at('2026-11-01T00:00:00')),
        'unknown': moodle(core, 5, 'Project 5', at('2026-11-25T15:59:00'), NOW),
        'outside': moodle(core, 6, 'Final', at('2026-12-20T15:59:00'), at('2026-10-01T02:00:00'), submission='not_started'),
    }
    return ids


def test_deadline_list_lead_time_and_missed_candidates(tmp_path):
    core = hub(tmp_path)
    ids = semester(core)
    with core.db.transaction() as db:  # a study block and a reminder for the first essay
        item = core._get(db, ids['early'])
        item.update(scheduled_start='2026-10-05T02:00:00+00:00', scheduled_end='2026-10-05T03:30:00+00:00')
        core._put(db, item)
    Notifications(core).queue('workbench', {'title': 'r', 'level': '3d'}, 'workbench:demo-3d', ids['early'])
    report = replay_report(core, '2026-09-01', '2026-12-04', now=NOW)
    rows = {r['id']: r for r in report['deadlines']}
    assert ids['outside'] not in rows and len(rows) == 5
    assert rows[ids['early']]['lead_basis'] == 'observed' and rows[ids['early']]['lead_hours'] == 230.0
    assert rows[ids['early']]['scheduled'] and rows[ids['early']]['reminders']['count'] == 1 and rows[ids['early']]['reminders']['levels'] == ['3d']
    assert rows[ids['late_seen']]['lead_hours'] == 24.0 and rows[ids['late_seen']]['flags'] == ['seen_late']
    assert rows[ids['unsubmitted']]['flags'] == ['not_submitted'] and rows[ids['unsubmitted']]['submission'] == 'not_started'
    # Collected after the deadline: Moodle's open date stands in for the first sighting, or nothing does.
    assert rows[ids['opened']]['lead_basis'] == 'moodle_open_date' and rows[ids['opened']]['lead_hours'] == 472.0
    assert rows[ids['unknown']]['lead_basis'] == 'not_measured' and rows[ids['unknown']]['lead_hours'] is None
    assert rows[ids['unknown']]['flags'] == []  # unknown lead time is not a late sighting
    r1 = report['R1_missed_deadlines']
    assert (r1['value'], r1['not_submitted'], r1['seen_late'], r1['lead_not_measured']) == (2, 1, 1, 1)
    assert {c['id'] for c in r1['candidates']} == {ids['late_seen'], ids['unsubmitted']} and r1['verdict'] == 'fail'
    assert [r['due_at'] for r in report['deadlines']] == sorted(r['due_at'] for r in report['deadlines'])
    assert report['lead_time']['by_basis'] == {'observed': 3, 'moodle_open_date': 1, 'not_measured': 1}


def test_unknown_lead_time_is_not_a_pass(tmp_path):
    core = hub(tmp_path)
    moodle(core, 5, 'Project 5', at('2026-11-25T15:59:00'), NOW)
    r1 = replay_report(core, '2026-11-01', '2026-11-30', now=NOW)['R1_missed_deadlines']
    assert r1['value'] == 0 and r1['verdict'] == 'incomplete'


def test_a_deadline_still_ahead_is_not_unsubmitted(tmp_path):
    core = hub(tmp_path)
    moodle(core, 7, 'Due tomorrow', NOW + timedelta(days=1), NOW - timedelta(days=10), submission='not_started')
    r1 = replay_report(core, '2026-12-01', '2026-12-31', now=NOW)['R1_missed_deadlines']
    assert r1['value'] == 0 and r1['verdict'] == 'pass'


def test_empty_database_is_not_measured_everywhere(tmp_path):
    report = replay_report(hub(tmp_path), '2026-09-01', '2026-12-04', now=NOW)
    for entry in (report['R1_missed_deadlines'], report['R2_moodle_coverage'], report['R5_plan_coverage'],
                  report['mail']['R4_mail_candidate_precision'], report['mail']['R4_dry_run_labels']):
        assert entry['status'] == 'not_measured' and entry['reason']
    assert report['mail']['mail_coverage'] == 'none'
    assert '未测量' in render_markdown(report)


def test_window_is_validated(tmp_path):
    core = hub(tmp_path)
    with pytest.raises(ValueError):
        replay_report(core, '2026-12-04', '2026-09-01')
    with pytest.raises(ValueError):
        replay_report(core, '2025-01-01', '2026-12-04')


def school_mail(core, message_id, received, subject, body):
    document = {'id': message_id, 'key': 'school:' + message_id, 'account': 'school', 'subject': subject, 'from': 'office@example.test',
                'body': body, 'received_at': received.isoformat(), 'date_nodes': []}
    with core.db.transaction() as db:
        db.execute('INSERT INTO mail VALUES(?,?,?,?)', ('school:' + message_id, 'school', json.dumps(document), received.isoformat()))
    record = {'source_id': f'{message_id}:deadline:2026-10-30:date', 'title': subject + ' · deadline', 'course': '', 'kind': 'task',
              'due_at': None, 'review_state': 'needs_analysis', 'evidence_text': body}
    return core.ingest('gmail:school', [record])[0]


def test_mail_precision_counts_candidates_by_arrival_time(tmp_path):
    core = hub(tmp_path)
    confirm = school_mail(core, 'm1', at('2026-09-10T01:00:00'), 'Form due', 'Submit by 2026-10-30')
    ignore = school_mail(core, 'm2', at('2026-09-12T01:00:00'), 'Newsletter', 'Event 2026-10-30')
    school_mail(core, 'm3', at('2026-09-20T01:00:00'), 'Survey', 'Closes 2026-10-30')
    school_mail(core, 'm4', at('2026-08-01T01:00:00'), 'Old', 'Before the window 2026-10-30')
    core.review_mail_item(confirm['id'], 'confirm', confirm['version'], 'k1')
    core.review_mail_item(ignore['id'], 'ignore', ignore['version'], 'k2')
    mail = replay_report(core, '2026-09-01', '2026-09-30', now=NOW)['mail']
    assert (mail['candidates'], mail['confirmed'], mail['ignored'], mail['pending']) == (3, 1, 1, 1)
    r4 = mail['R4_mail_candidate_precision']
    assert r4['value'] == 0.5 and r4['verdict'] == 'fail' and r4['partial'] is False
    assert mail['mail_coverage'] == 'full' and mail['stored_mail']['messages_in_window'] == 3


def test_mail_coverage_is_partial_when_stored_mail_starts_late(tmp_path):
    core = hub(tmp_path)
    school_mail(core, 'm1', at('2026-11-10T01:00:00'), 'Form due', 'Submit by 2026-10-30')
    mail = replay_report(core, '2026-09-01', '2026-11-30', now=NOW)['mail']
    assert mail['mail_coverage'] == 'partial' and '2026-11-10' in mail['note']
    assert mail['R4_mail_candidate_precision']['status'] == 'not_measured'


def test_planner_replay_runs_once_a_week_on_what_was_known(tmp_path):
    core = hub(tmp_path)
    # Week of 2 Nov (a Monday): one assignment that fits, one task without an estimate.
    placed = moodle(core, 11, 'Essay', at('2026-11-06T15:59:00'), at('2026-10-20T00:00:00'))
    moodle(core, 12, 'Reflection', at('2026-11-05T15:59:00'), at('2026-10-20T00:00:00'), kind='task')
    # Week of 9 Nov: first seen two days before its deadline, after the week's plan ran.
    moodle(core, 13, 'Lab', at('2026-11-13T15:59:00'), at('2026-11-11T15:59:00'))
    with core.db.transaction() as db:  # what happened later must not leak into the replay
        item = core._get(db, placed)
        item.update(status='completed', scheduled_start='2026-11-03T02:00:00+00:00', scheduled_end='2026-11-03T03:00:00+00:00')
        core._put(db, item)
    r5 = replay_report(core, '2026-11-02', '2026-11-15', now=NOW)['R5_plan_coverage']
    assert (r5['due'], r5['placed']) == (3, 1) and r5['value'] == 0.333 and r5['verdict'] == 'fail'
    assert r5['unplaced_reasons'] == {'missing_estimate': 1, 'not_seen_yet': 1}
    assert [w['due'] for w in r5['weeks']] == [2, 1]
    assert r5['weeks'][0]['week_of'].startswith('2026-11-01T16:00')  # local midnight, Asia/Hong_Kong


def test_report_api_and_cli_are_read_only(tmp_path, capsys):
    config = tmp_path / 'config.json'
    settings = Settings(data_dir=tmp_path / 'data', secure_cookies=False)
    settings.save(config)
    core = Core(Database(settings.database_path), settings)
    semester(core)
    school_mail(core, 'm1', at('2026-09-10T01:00:00'), 'Form due', 'Submit by 2026-10-30')
    before = snapshot(core)
    replay_report(core, '2026-09-01', '2026-12-04', now=NOW)
    assert snapshot(core) == before
    assert cli.main(['--config', str(config), 'replay', '--from', '2026-09-01', '--to', '2026-12-04', '--markdown', '--save']) == 0
    out = capsys.readouterr().out
    assert '学期回放' in out and 'R1 漏截止候选' in out
    assert (settings.data_dir / 'exports' / 'replay-2026-09-01-2026-12-04.md').is_file()
    assert snapshot(core) == before


def test_cli_survives_a_gbk_console(tmp_path, monkeypatch):
    import io
    import sys
    config = tmp_path / 'config.json'
    Settings(data_dir=tmp_path / 'data', secure_cookies=False).save(config)
    buffer = io.BytesIO()
    monkeypatch.setattr(sys, 'stdout', io.TextIOWrapper(buffer, encoding='gbk', errors='strict'))
    assert cli.main(['--config', str(config), 'replay', '--from', '2026-09-01', '--to', '2026-12-04', '--markdown']) == 0
    sys.stdout.flush()
    assert '学期回放'.encode('gbk') in buffer.getvalue()


def test_api_requires_read_scope_and_valid_dates(tmp_path):
    core = hub(tmp_path)
    reader = Auth(core.db, core.settings).issue_token('agent', ['read'])
    client = TestClient(create_app(core))
    assert client.get('/api/v1/replay', params={'from': '2026-09-01', 'to': '2026-12-04'}).status_code == 401
    agent = {'Authorization': 'Bearer ' + reader}
    response = client.get('/api/v1/replay', params={'from': '2026-09-01', 'to': '2026-12-04'}, headers=agent)
    assert response.status_code == 200 and response.json()['read_only'] is True
    assert client.get('/api/v1/replay', params={'from': '2026-9-1', 'to': '2026-12-04'}, headers=agent).status_code == 422
    assert client.get('/api/v1/replay', params={'from': '2026-12-04', 'to': '2026-09-01'}, headers=agent).status_code in {400, 422}


def test_mcp_tool_forwards_the_window():
    from academic_os import mcp
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={'ok': True})
    server = mcp.build_server(mcp.APIProxy('http://127.0.0.1:8765', 'test-token', transport=httpx.MockTransport(handle)))
    assert 'replay_report' in {tool.name for tool in asyncio.run(server.list_tools())}
    asyncio.run(server.call_tool('replay_report', {'from_date': '2026-09-01', 'to_date': '2026-12-04'}))
    assert calls[0].url.path == '/api/v1/replay' and calls[0].url.params['from'] == '2026-09-01' and calls[0].url.params['to'] == '2026-12-04'


# ---------------------------------------------------------------- mail dry run

def gmail_message(message_id, sender, subject, body, received):
    import base64
    data = base64.urlsafe_b64encode(body.encode()).decode().rstrip('=')
    return {'id': message_id, 'internalDate': str(int(received.timestamp() * 1000)), 'labelIds': ['INBOX'],
            'payload': {'mimeType': 'text/plain', 'headers': [{'name': 'From', 'value': sender}, {'name': 'Subject', 'value': subject}],
                        'body': {'data': data}}}


class FakeGmail:
    """Two pages (the second repeats an ID), one rate-limit answer, one non-school sender."""

    def __init__(self, clock):
        self.clock, self.calls, self.limited = clock, [], False
        self.messages = {
            'a': gmail_message('a', 'Office <office@example.test>', 'Form', 'Submit by 2026-10-30 23:59', at('2026-09-10T01:00:00')),
            'b': gmail_message('b', 'Club <club@other.test>', 'Party', 'Event 2026-10-01', at('2026-09-11T01:00:00')),
            'c': gmail_message('c', 'Dept <dept@mail.example.test>', 'Quiz', 'Quiz deadline 2026-11-20', at('2026-09-12T01:00:00')),
        }

    def request(self, method, path, params=None, body=None, headers=None):
        assert method == 'GET'  # read-only scope: never modify, send or label
        self.calls.append((self.clock.now, path, dict(params or {})))
        if path.endswith('/messages'):
            if not params.get('pageToken'):
                return {'messages': [{'id': 'a'}, {'id': 'b'}], 'nextPageToken': 'p2'}
            return {'messages': [{'id': 'b'}, {'id': 'c'}]}
        message_id = path.rsplit('/', 1)[1]
        if message_id == 'c' and not self.limited:
            self.limited = True
            raise ProviderError(429, 'google_request_failed')
        return self.messages[message_id]


class Clock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_mail_dry_run_stores_nothing_dedups_and_respects_rate_limits(tmp_path):
    core = hub(tmp_path)
    moodle(core, 21, 'Quiz 4', at('2026-11-20T08:00:00'), at('2026-10-01T00:00:00'))
    before = snapshot(core)
    clock = Clock()
    client = FakeGmail(clock)
    account = {'id': 'school', 'school_domains': ['example.test']}
    result = mail_dry_run(core, account, client, '2026-09-01', '2026-09-30', min_interval=0.5, sleep=clock.sleep, clock=clock)
    assert snapshot(core) == before and result['stored_anything'] is False
    fetched = [path.rsplit('/', 1)[1] for _, path, _ in client.calls if not path.endswith('/messages')]
    assert sorted(set(fetched)) == ['a', 'b', 'c'] and fetched.count('b') == 1  # the repeated ID is fetched once
    assert 'from:(example.test)' in client.calls[0][2]['q'] and 'after:' in client.calls[0][2]['q']
    gaps = [b[0] - a[0] for a, b in zip(client.calls, client.calls[1:])]
    assert min(gaps) >= 0.5  # at most two requests a second here
    assert result['rate_limit_retries'] == 1 and 1 in clock.sleeps
    assert (result['messages_listed'], result['school_messages'], result['candidates']) == (3, 2, 2)
    assert result['moodle_same_day'] == 1 and result['by_role'] == {'submission': 1, 'deadline': 1}
    with open(result['labels_file'], encoding='utf-8-sig', newline='') as handle:
        rows = list(csv.DictReader(handle))
    assert {r['subject'] for r in rows} == {'Form', 'Quiz'} and all(r['label'] == '' for r in rows)
    assert 'office@' not in open(result['labels_file'], encoding='utf-8-sig').read()  # domain only, no address


def test_mail_dry_run_never_queues_notifications_or_feed(tmp_path):
    core = hub(tmp_path, notifications={'mail_alerts': True})
    clock = Clock()
    mail_dry_run(core, {'id': 'school', 'school_domains': ['example.test']}, FakeGmail(clock), '2026-09-01', '2026-09-30',
                 sleep=clock.sleep, clock=clock)
    with core.db.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM notifications').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM mail_feed').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM items').fetchone()[0] == 0


def test_mail_dry_run_stops_at_max_messages(tmp_path):
    core = hub(tmp_path)
    clock = Clock()
    result = mail_dry_run(core, {'id': 'school', 'school_domains': ['example.test']}, FakeGmail(clock), '2026-09-01', '2026-09-30',
                          max_messages=1, sleep=clock.sleep, clock=clock)
    assert result['truncated'] is True and result['messages_listed'] == 1


def test_labels_give_r4_and_survive_a_rerun(tmp_path):
    core = hub(tmp_path)
    target = tmp_path / 'exports' / 'replay-mail-2026-09-01-2026-09-30.csv'
    rows = [{'key': k, 'subject': k, 'label': ''} for k in ('k1', 'k2', 'k3', 'k4')]
    write_labels(target, rows)
    assert read_labels(target)['status'] == 'not_measured'
    with target.open(encoding='utf-8-sig', newline='') as handle:
        data = list(csv.DictReader(handle))
    for row, label in zip(data, ('y', '是', 'n', '')):
        row['label'] = label
    with target.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(data[0]))
        writer.writeheader()
        writer.writerows(data)
    write_labels(target, rows)  # a second dry run keeps what the owner labelled
    entry = read_labels(target)
    assert (entry['confirmed'], entry['ignored'], entry['unlabelled']) == (2, 1, 1) and entry['value'] == 0.667
    report = replay_report(core, '2026-09-01', '2026-09-30', now=NOW)
    assert report['mail']['R4_dry_run_labels']['value'] == 0.667  # picked up from the default export path
