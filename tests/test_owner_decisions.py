"""Owner decisions win over sync, and a Moodle account that cannot be read is never reported healthy."""
import json

import pytest

from academic_os import sources
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database


@pytest.fixture
def core(tmp_path):
    settings = Settings(data_dir=tmp_path)
    return Core(Database(settings.database_path), settings)


def moodle(core, due=None, evidence='v1', title='Lab report'):
    record = {'source_id': 'moodle:assign:7', 'course': 'DEMO1001', 'title': title, 'evidence_text': evidence,
              'due_at': due}  # Moodle sends due_at: null for an activity without a date
    return core.ingest('moodle', [record])[0]


def test_a_due_date_the_owner_set_survives_a_sync_without_one(core):
    item = moodle(core)
    assert item['review_state'] == 'needs_date'
    item = core.update_item(item['id'], {'source_due_at': '2026-12-20T15:59:00Z'}, item['version'])
    synced = moodle(core, evidence='teacher edited the description')
    assert synced['source_due_at'] == '2026-12-20T15:59:00+00:00'
    assert synced['review_state'] == 'ready' and core.list_conflicts() == []


def test_an_earlier_owner_date_is_kept_while_the_school_date_is_unchanged(core):
    item = moodle(core, due='2026-12-22T15:59:00Z')
    item = core.update_item(item['id'], {'source_due_at': '2026-12-18T15:59:00Z'}, item['version'])
    synced = moodle(core, due='2026-12-22T15:59:00Z', evidence='v2')
    assert synced['source_due_at'] == '2026-12-18T15:59:00+00:00' and core.list_conflicts() == []


def test_a_school_change_after_an_owner_date_asks_instead_of_overwriting(core):
    item = moodle(core, due='2026-12-22T15:59:00Z')
    item = core.update_item(item['id'], {'source_due_at': '2026-12-18T15:59:00Z'}, item['version'])
    synced = moodle(core, due='2026-12-29T15:59:00Z', evidence='v2')
    assert synced['source_due_at'] == '2026-12-18T15:59:00+00:00' and synced['review_state'] == 'conflict'
    [conflict] = core.list_conflicts()
    chosen = core.resolve_conflict(conflict['id'], 'remote', synced['version'])
    assert chosen['source_due_at'] == '2026-12-29T15:59:00+00:00'
    # Taking the school's date hands the field back to the school.
    later = moodle(core, due='2027-01-05T15:59:00Z', evidence='v3')
    assert later['source_due_at'] == '2027-01-05T15:59:00+00:00' and later['review_state'] == 'ready'


def test_an_owner_title_is_not_renamed_by_sync(core):
    item = moodle(core, due='2026-12-22T15:59:00Z')
    core.update_item(item['id'], {'title': 'Lab 3 (group B)'}, item['version'])
    assert moodle(core, due='2026-12-22T15:59:00Z', evidence='v2', title='Lab report 3')['title'] == 'Lab 3 (group B)'


def form_save(core, item, **changed):
    """The workbench edit dialog (web/app.js editItem) sends every field on each save, changed or not."""
    changes = {'title': item['title'], 'estimate_minutes': item.get('estimate_minutes'), 'priority': item['priority'],
               'source_due_at': item['source_due_at'], 'status': item['status'], 'review_state': item['review_state'],
               **changed}
    return core.update_item(item['id'], changes, item['version'])


def test_saving_the_edit_form_without_touching_title_or_date_leaves_them_to_the_school(core):
    item = form_save(core, moodle(core, due='2026-12-22T15:59:00Z'), priority=4)
    assert not item.get('owner_set')
    synced = moodle(core, due='2026-12-19T15:59:00Z', evidence='v2', title='Lab report (revised)')
    assert synced['title'] == 'Lab report (revised)' and synced['source_due_at'] == '2026-12-19T15:59:00+00:00'
    assert synced['review_state'] == 'ready' and core.list_conflicts() == []


def test_an_undated_item_saved_from_the_form_still_takes_the_schools_first_date(core):
    form_save(core, moodle(core), estimate_minutes=90)
    synced = moodle(core, due='2026-12-22T15:59:00Z', evidence='v2')
    assert synced['source_due_at'] == '2026-12-22T15:59:00+00:00' and synced['review_state'] == 'ready'
    assert core.list_conflicts() == []


def test_a_title_or_date_changed_in_the_form_is_the_owners(core):
    item = moodle(core, due='2026-12-22T15:59:00Z')
    item = form_save(core, item, title='Lab 3 (group B)', source_due_at='2026-12-18T15:59:00Z')
    assert item['owner_set'] == {'title': 'Lab 3 (group B)', 'source_due_at': '2026-12-18T15:59:00+00:00'}


def test_an_open_date_conflict_is_not_settled_by_the_next_sync(core):
    manual = core.create_item({'title': 'Essay', 'course': 'DEMO1001', 'due_at': '2026-12-20T15:59:00Z'})
    first = core.ingest('moodle', [{'source_id': 'moodle:assign:9', 'course': 'DEMO1001', 'title': 'Essay',
                                    'due_at': '2026-12-22T15:59:00Z', 'evidence_text': 'v1'}])[0]
    assert first['id'] == manual['id'] and first['review_state'] == 'conflict'
    second = core.ingest('moodle', [{'source_id': 'moodle:assign:9', 'course': 'DEMO1001', 'title': 'Essay',
                                     'due_at': '2026-12-22T15:59:00Z', 'evidence_text': 'v2'}])[0]
    assert second['source_due_at'] == '2026-12-20T15:59:00+00:00'
    conflict = core.list_conflicts()[0]
    kept = core.resolve_conflict(conflict['id'], 'local', second['version'])
    assert kept['source_due_at'] == '2026-12-20T15:59:00+00:00'


def snapshot(monkeypatch, payload):
    class Done:
        returncode = 0

        def communicate(self, input=None, timeout=None):
            return json.dumps(payload), ''

    monkeypatch.setattr(sources.subprocess, 'Popen', lambda *a, **k: Done())
    monkeypatch.setattr('academic_os.security.SecretStore.get',
                        lambda self, ref: '{"site_url": "https://moodle.example.test", "token": "t"}')


def test_a_moodle_account_that_cannot_be_read_is_not_marked_healthy(core, monkeypatch):
    snapshot(monkeypatch, {'complete': True, 'records': [], 'errors': []})
    sources.collect_moodle(core)
    [row] = [s for s in core.health()['sources'] if s['id'] == 'moodle']
    first_success = row['last_success']
    assert row['status'] == 'ok' and first_success
    snapshot(monkeypatch, {'complete': False, 'records': [],
                           'errors': ['core_webservice_get_site_info:read_failed', 'missing_userid']})
    sources.collect_moodle(core)
    [row] = [s for s in core.health()['sources'] if s['id'] == 'moodle']
    assert row['status'] == 'error' and row['error'] == 'moodle_unreadable'
    assert row['last_success'] == first_success  # never refreshed by a run that read nothing
