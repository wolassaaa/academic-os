"""#2: action events name non-assign/quiz activities by instance ID, course contents by module (cmid) ID."""
import json

from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database
from academic_os.moodle_process import collect_snapshot

DUE = 1800000000


def event(instance, name, modulename='lesson', event_id=None):
    return {"id": event_id or instance + 5000, "name": name, "modulename": modulename, "instance": instance, "isactionevent": True,
            "timesort": DUE, "courseid": 10, "url": f"https://moodle.example.test/mod/{modulename}/view.php?id=1"}


class Client:
    def __init__(self, events, modules, fail=None):
        self.events, self.modules, self.fail = events, modules, fail

    def call(self, name, params=None):
        if name == self.fail:
            raise RuntimeError('down')
        return {
            "core_webservice_get_site_info": {"userid": 1},
            "core_enrol_get_users_courses": [{"id": 10, "fullname": "Course"}],
            "core_calendar_get_action_events_by_timesort": {"events": self.events},
            "mod_assign_get_assignments": {"courses": []},
            "mod_quiz_get_quizzes_by_courses": {"quizzes": []},
            "core_course_get_contents": [{"modules": self.modules}],
        }[name]


def by_id(result):
    return {r["source_id"]: r for r in result["records"]}


def test_event_and_contents_entry_of_one_lesson_become_one_record():
    records = by_id(collect_snapshot({}, client=Client([event(7, "Reading closes")], [{"id": 301, "instance": 7, "modname": "lesson", "name": "Reading"}])))
    assert list(records) == ["moodle:activity:lesson:301"]
    lesson = records["moodle:activity:lesson:301"]
    assert lesson["title"] == "Reading" and lesson["due_at"] and lesson["review_state"] == "ready"
    assert lesson["legacy_source_ids"] == ["moodle:activity:lesson:7"]
    assert json.loads(lesson["evidence_text"])["action_event"]["instance"] == 7


def test_instance_number_equal_to_another_modules_id_is_not_merged():
    # Lesson A: cmid 301 / instance 9. Lesson B: cmid 400 / instance 301. B's event says instance 301.
    modules = [{"id": 301, "instance": 9, "modname": "lesson", "name": "A"}, {"id": 400, "instance": 301, "modname": "lesson", "name": "B"}]
    records = by_id(collect_snapshot({}, client=Client([event(301, "B closes")], modules)))
    assert records["moodle:activity:lesson:301"]["title"] == "A" and not records["moodle:activity:lesson:301"]["due_at"]
    assert records["moodle:activity:lesson:400"]["title"] == "B" and records["moodle:activity:lesson:400"]["due_at"]


def test_unmapped_colliding_event_stays_separate():
    modules = [{"id": 301, "instance": 9, "modname": "lesson", "name": "A"}]
    records = by_id(collect_snapshot({}, client=Client([event(301, "Unknown closes")], modules)))
    assert records["moodle:activity:lesson:301"]["title"] == "A"
    assert records["moodle:instance:lesson:301"]["title"] == "Unknown closes"


def test_unmapped_event_without_collision_keeps_previous_identity():
    records = by_id(collect_snapshot({}, client=Client([event(7, "Reading closes")], [], fail="core_course_get_contents")))
    assert "moodle:activity:lesson:7" in records and "legacy_source_ids" not in records["moodle:activity:lesson:7"]


def test_same_name_different_ids_stay_independent():
    modules = [{"id": 301, "instance": 7, "modname": "lesson", "name": "Reading"}, {"id": 302, "instance": 8, "modname": "lesson", "name": "Reading"}]
    records = by_id(collect_snapshot({}, client=Client([event(7, "Reading"), event(8, "Reading")], modules)))
    assert sorted(records) == ["moodle:activity:lesson:301", "moodle:activity:lesson:302"]


def hub(tmp_path):
    settings = Settings(data_dir=tmp_path, secure_cookies=False)
    return Core(Database(settings.database_path), settings)


OLD = {"source_id": "moodle:activity:lesson:7", "title": "Reading closes", "course": "Course", "kind": "task", "due_at": "2027-01-15T08:00:00+00:00"}
DUPLICATE = {"source_id": "moodle:activity:lesson:301", "title": "Reading", "course": "Course", "kind": "task", "due_at": None, "review_state": "needs_date"}
MERGED = {"source_id": "moodle:activity:lesson:301", "title": "Reading", "course": "Course", "kind": "task", "due_at": "2027-01-15T08:00:00+00:00",
          "review_state": "ready", "legacy_source_ids": ["moodle:activity:lesson:7"]}


def items(core):
    return {i["id"]: i for i in core.list_items()}


def test_existing_duplicate_is_folded_into_the_dated_item(tmp_path):
    core = hub(tmp_path)
    old = core.ingest("moodle", [OLD])[0]
    duplicate = core.ingest("moodle", [DUPLICATE])[0]
    core.ingest("moodle", [MERGED])
    with core.db.connect() as db:
        rows = dict(db.execute("SELECT source_id,item_id FROM source_records WHERE source='moodle'").fetchall())
    assert rows == {"moodle:activity:lesson:301": old["id"]}
    current = items(core)
    assert current[old["id"]]["status"] == "pending" and current[old["id"]]["source_due_at"]
    assert current[duplicate["id"]]["status"] == "cancelled" and current[duplicate["id"]]["superseded_by"] == old["id"]
    # A second sync with the same snapshot changes nothing further.
    core.ingest("moodle", [MERGED])
    assert items(core)[duplicate["id"]]["version"] == current[duplicate["id"]]["version"]


def test_touched_duplicate_is_kept_and_audited(tmp_path):
    core = hub(tmp_path)
    old = core.ingest("moodle", [OLD])[0]
    duplicate = core.ingest("moodle", [DUPLICATE])[0]
    core.update_item(duplicate["id"], {"status": "in_progress"}, duplicate["version"])
    core.ingest("moodle", [MERGED])
    current = items(core)
    assert current[duplicate["id"]]["status"] == "in_progress" and old["id"] in current
    with core.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM audit WHERE action='item.identity_conflict'").fetchone()[0] == 1


def test_legacy_only_is_rekeyed_without_a_new_item(tmp_path):
    core = hub(tmp_path)
    old = core.ingest("moodle", [OLD])[0]
    merged = core.ingest("moodle", [MERGED])[0]
    assert merged["id"] == old["id"] and len(core.list_items()) == 1
