"""Week 3 (#15): every mail candidate says why it is here and what to do; corrections feed R4.

Fictional mail only: example.test / example.edu addresses, invented course codes.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from academic_os.db import dumps
from academic_os.kpi import weekly_report
from academic_os.mail_reason import explain
from test_board_mail_review import logged
from test_mail_triage import candidate, hub, mail


def item(source_id='m1:deadline:2026-12-20:date', due=None, title='Notice · deadline', **extra):
    return {'id': 'i1', 'title': title, 'source_due_at': due, 'review_state': 'needs_analysis',
            'evidence': [{'source': 'gmail:school', 'source_id': source_id}], **extra}


def message(subject, sender='Course Office <office@cs.example.edu>'):
    return {'subject': subject, 'from': sender}


# --- reason and suggestion rules -------------------------------------------------------------------------

def test_explicit_deadline_from_school_suggests_a_todo_with_the_local_time():
    reason = explain(item(due='2026-12-20T10:00:00+00:00', classification={'course': 'ABCD1234', 'course_status': 'explicit_code', 'category': 'assignment'}),
                     message('ABCD1234 Assignment 2 deadline'), 'Asia/Hong_Kong')
    codes = [s['code'] for s in reason['signals']]
    assert codes == ['school_sender', 'task_keyword', 'date_node', 'course']
    assert reason['suggestion'] == {'code': 'confirm', 'action': 'confirm', 'text': '建成待办，截止 12月20日 18:00'}
    assert '发件人是学校地址' in reason['summary'] and '12月20日 18:00' in reason['summary']
    assert '标题里有课程代码 ABCD1234' in reason['summary']


def test_date_without_time_asks_for_the_time_on_confirm():
    reason = explain(item(), message('Homework 3 due'), 'UTC')
    assert reason['suggestion']['code'] == 'confirm_add_time'
    assert '12月20日' in reason['suggestion']['text'] and '补上' in reason['suggestion']['text']
    assert any('没写具体时间' in s['text'] for s in reason['signals'])


def test_event_notice_without_task_words_suggests_ignoring():
    reason = explain(item('m2:event:2026-12-20:date', title='Guest seminar · event'), message('Guest seminar this Friday'), 'UTC')
    assert reason['suggestion']['action'] == 'ignore' and reason['suggestion']['code'] == 'ignore_event'
    assert any(s['code'] == 'notice_keyword' for s in reason['signals'])


def test_event_date_inside_an_assignment_mail_still_suggests_ignoring():
    reason = explain(item('m2:event:2026-12-20:date', title='Guest seminar · event'), message('ABCD1234 Assignment 2 deadline'), 'UTC')
    assert reason['suggestion']['code'] == 'ignore_event'


def test_unknown_date_next_to_an_explicit_deadline_is_side_information():
    side = item('m1:unknown:2026-12-22:date')
    assert explain(side, message('Assignment 2 deadline'), 'UTC', ['deadline'])['suggestion']['code'] == 'ignore_secondary'
    assert explain(side, message('Assignment 2 deadline'), 'UTC', ['unknown'])['suggestion']['code'] == 'confirm_add_time'


def test_detail_view_passes_sibling_roles(tmp_path):
    core = hub(tmp_path)
    mail(core)
    candidate(core, role='deadline')
    side, _ = candidate(core, role='unknown')
    reasons = {i['id']: i['mail_reason'] for i in core.get_mail('school:m1')['linked_items']}
    assert reasons[side['id']]['suggestion']['code'] == 'ignore_secondary'


def test_plain_notice_with_unknown_role_suggests_ignoring():
    reason = explain(item('m3:unknown:2026-12-20:date'), message('Library opening hours'), 'UTC')
    assert reason['suggestion']['code'] == 'ignore_notice'
    assert '没看到作业或截止字样' in reason['suggestion']['text']


def test_task_without_any_date_asks_for_a_date():
    reason = explain(item('legacy-id'), message('Project submission'), 'UTC')
    assert reason['suggestion'] == {'code': 'confirm_add_date', 'action': 'confirm', 'text': '日期不明确，确认时请补日期'}


def test_conflict_comes_first_and_body_role_counts_as_task_signal():
    assert explain(item(review_state='conflict'), message('Assignment'), 'UTC')['suggestion']['code'] == 'resolve_conflict'
    # The subject says nothing, but the date sat right after "截止" in the body (role deadline).
    assert explain(item(), message('Week 12 update'), 'UTC')['suggestion']['code'] == 'confirm_add_time'


def test_keywords_are_whole_words_and_moodle_is_named():
    assert explain(item('m4:unknown:2026-12-20:date'), message('Duet concert tickets', 'a@example.test'), 'UTC')['suggestion']['action'] == 'ignore'
    reason = explain(item(), message('Quiz 1', 'Moodle <noreply@moodle.example.test>'), 'UTC')
    assert reason['signals'][0]['code'] == 'course_platform'


def test_non_school_sender_is_not_claimed_as_school():
    reason = explain(item(), message('Quiz 1', 'someone@example.test'), 'UTC')
    assert all(s['code'] not in {'school_sender', 'course_platform'} for s in reason['signals'])


def test_mail_detail_and_pending_view_carry_the_reason_but_formal_view_does_not(tmp_path):
    core = hub(tmp_path)
    mail(core)
    one, _ = candidate(core)
    detail = core.get_mail('school:m1')
    assert detail['linked_items'][0]['mail_reason']['suggestion']['action'] in {'confirm', 'ignore', 'review'}
    pending = core.list_items(view='mail_pending')
    assert pending[0]['id'] == one['id'] and pending[0]['mail_reason']['summary']
    core.review_mail_item(one['id'], 'confirm', one['version'], 'k1')
    assert 'mail_reason' not in core.list_items(view='formal')[0]
    assert 'mail_reason' not in core.get_item(one['id'])  # computed on read, never stored


# --- corrections -----------------------------------------------------------------------------------------

def audits(core, action):
    with core.db.connect() as db:
        return [json.loads(row[0]) for row in db.execute('SELECT document FROM audit WHERE action=?', (action,))]


def test_edited_confirm_records_field_names_only(tmp_path):
    core = hub(tmp_path)
    mail(core)
    one, _ = candidate(core)
    secret_title, secret_course = 'Private rewrite of the title', 'ZZZZ9999 private course'
    new_due = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0).isoformat()
    result = core.review_mail_item(one['id'], 'confirm', one['version'], 'edit-1',
                                   {'title': secret_title, 'course': secret_course, 'source_due_at': new_due})
    assert result['mail_review']['state'] == 'confirmed'
    assert result['mail_review']['edited_fields'] == ['course', 'source_due_at', 'title']
    assert result['course'] == secret_course
    [detail] = audits(core, 'mail.confirm_edited')
    assert detail['fields'] == ['course', 'source_due_at', 'title']
    assert audits(core, 'mail.confirm') == []
    with core.db.connect() as db:
        audit_text = ' '.join(row[0] for row in db.execute("SELECT document FROM audit WHERE action LIKE 'mail.%'"))
    assert secret_title not in audit_text and 'private course' not in audit_text and new_due not in audit_text


def test_sending_back_unchanged_values_is_a_plain_confirm(tmp_path):
    core = hub(tmp_path)
    mail(core)
    one, _ = candidate(core)
    result = core.review_mail_item(one['id'], 'confirm', one['version'], 'same-1',
                                   {'title': one['title'] + '  ', 'source_due_at': one['source_due_at'], 'course': ''})
    assert 'edited_fields' not in result['mail_review']
    assert len(audits(core, 'mail.confirm')) == 1 and audits(core, 'mail.confirm_edited') == []


def test_edited_course_survives_a_later_sync_of_the_same_mail(tmp_path):
    core = hub(tmp_path)
    mail(core)
    one, record = candidate(core)
    core.review_mail_item(one['id'], 'confirm', one['version'], 'course-1', {'course': 'ABCD1234'})
    core.ingest('gmail:school', [{**record, 'course': '', 'evidence_text': 'changed body'}])
    assert core.get_item(one['id'])['course'] == 'ABCD1234'


def test_ignore_reason_is_recorded_and_validated(tmp_path):
    core = hub(tmp_path)
    mail(core)
    one, _ = candidate(core)
    with pytest.raises(ValueError):
        core.review_mail_item(one['id'], 'ignore', one['version'], 'bad', reason='spam')
    with pytest.raises(ValueError):
        core.review_mail_item(one['id'], 'confirm', one['version'], 'bad2', reason='duplicate')
    with pytest.raises(ValueError):
        core.review_mail_item(one['id'], 'confirm', one['version'], 'bad3', {'course': 'x' * 201})
    result = core.review_mail_item(one['id'], 'ignore', one['version'], 'ign-1', reason='duplicate')
    assert result['mail_review']['ignore_reason'] == 'duplicate'
    assert audits(core, 'mail.ignore') == [{'version': result['version'], 'reason': 'duplicate'}]


def test_api_validates_reason_and_changes(tmp_path):
    core = hub(tmp_path)
    mail(core)
    one, _ = candidate(core)
    client, csrf, _ = logged(core)
    path = '/api/v1/items/' + one['id'] + '/mail-review'

    def post(body, key):
        return client.post(path, json={'expected_version': one['version'], **body}, headers={**csrf, 'Idempotency-Key': key})
    assert post({'action': 'ignore', 'reason': 'spam'}, 'a1').status_code == 422
    assert post({'action': 'confirm', 'reason': 'other'}, 'a2').status_code == 422
    assert post({'action': 'confirm', 'changes': {'course': 12}}, 'a3').status_code == 422
    assert post({'action': 'confirm', 'changes': {'kind': 'exam'}}, 'a4').status_code == 422
    assert core.get_item(one['id'])['mail_review']['state'] == 'pending'
    ok = post({'action': 'ignore', 'reason': 'handled'}, 'a5')
    assert ok.status_code == 200 and ok.json()['mail_review']['ignore_reason'] == 'handled'
    assert client.get('/api/v1/items?view=mail_ignored').json()[0]['mail_reason']['summary']


# --- R4 --------------------------------------------------------------------------------------------------

def test_r4_counts_edited_confirms_and_reports_edit_rate_and_ignore_reasons(tmp_path):
    core = hub(tmp_path)
    now = datetime.now(timezone.utc)
    rows = [('mail.confirm', {}), ('mail.confirm_edited', {'fields': ['source_due_at', 'title']}),
            ('mail.confirm_edited', {'fields': ['title']}), ('mail.ignore', {'reason': 'not_task'}),
            ('mail.ignore', {}), ('mail.restore', {})]
    with core.db.transaction() as db:
        for index, (action, detail) in enumerate(rows):
            db.execute('INSERT INTO audit(actor,action,entity_id,document,created_at) VALUES(?,?,?,?,?)',
                       ('owner', action, 'i%d' % index, dumps({'version': 2, **detail}), (now - timedelta(hours=index + 1)).isoformat()))
        db.execute('INSERT INTO audit(actor,action,entity_id,document,created_at) VALUES(?,?,?,?,?)',
                   ('owner', 'mail.confirm_edited', 'old', dumps({'fields': ['course']}), (now - timedelta(days=30)).isoformat()))
    entry = weekly_report(core, now=now)['kpis']['R4_mail_candidate_precision']
    assert (entry['confirmed'], entry['confirmed_edited'], entry['ignored'], entry['reviewed']) == (1, 2, 2, 5)
    assert entry['value'] == 0.6 and entry['verdict'] == 'pass'
    assert entry['edit_rate'] == 0.667
    assert entry['edited_fields'] == {'source_due_at': 1, 'title': 2}
    assert entry['ignore_reasons'] == {'not_task': 1, 'unspecified': 1}


def test_r4_end_to_end_from_reviews(tmp_path):
    core = hub(tmp_path)
    for mid in ('m1', 'm2', 'm3'):
        mail(core, mid)
    a, _ = candidate(core, 'm1')
    b, _ = candidate(core, 'm2')
    c, _ = candidate(core, 'm3')
    core.review_mail_item(a['id'], 'confirm', a['version'], 'e1', {'title': 'Fixed title'})
    core.review_mail_item(b['id'], 'confirm', b['version'], 'e2', {'title': b['title']})
    core.review_mail_item(c['id'], 'ignore', c['version'], 'e3', reason='not_task')
    entry = weekly_report(core)['kpis']['R4_mail_candidate_precision']
    assert (entry['confirmed'], entry['confirmed_edited'], entry['ignored']) == (1, 1, 1)
    assert entry['value'] == 0.667 and entry['edit_rate'] == 0.5
    assert entry['ignore_reasons'] == {'not_task': 1}
