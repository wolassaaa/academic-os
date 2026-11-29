"""#1: a recurring instance cancelled and then restored gets a new, usable Feishu mirror."""
from datetime import datetime, timedelta, timezone

import pytest

from academic_os.calendars import CalendarSync
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database, dumps
from academic_os.providers import ProviderError


def build(tmp_path):
    settings = Settings(data_dir=tmp_path, mode="live", google_accounts=[{"id": "main", "secret_ref": "google-main", "calendars": [{"id": "primary", "write": True}]}])
    core = Core(Database(settings.database_path), settings)
    core.source_health("calendar:google:main:primary", True, detail={"test_fixture": "empty_calendar"})
    core.settings.feishu = {"calendar_id": "mirror"}
    return core


class Feishu:
    """Behaves like the provider: PATCH on a deleted event is a 404; POST is idempotent per key."""
    def __init__(self):
        self.live, self.by_key, self.calls, self.fail_next_post = set(), {}, [], False

    def mirror_event(self, calendar, body, event_id=None, unique_key=None):
        self.calls.append(("PATCH" if event_id else "POST", event_id or unique_key))
        if event_id:
            if event_id not in self.live:
                raise ProviderError(404, "not_found")
            return {"event_id": event_id}
        if unique_key not in self.by_key:
            self.by_key[unique_key] = "evt-" + unique_key[:8]
            self.live.add(self.by_key[unique_key])
        if self.fail_next_post:
            self.fail_next_post = False
            raise ProviderError(504, "gateway_timeout")
        return {"event_id": self.by_key[unique_key]}

    def delete_event(self, calendar, event_id):
        self.live.discard(event_id)


def setup(core):
    now = datetime.now(timezone.utc).replace(hour=10, minute=0, second=0, microsecond=0)
    master = {"id": "daily", "summary": "Seminar", "start": {"dateTime": now.isoformat()}, "end": {"dateTime": (now + timedelta(hours=1)).isoformat()},
              "recurrence": ["RRULE:FREQ=DAILY;COUNT=3"]}
    cancelled = {"id": "exception", "recurringEventId": "daily", "originalStartTime": {"dateTime": (now + timedelta(days=1)).isoformat()}, "status": "cancelled"}
    with core.db.transaction() as db:
        db.execute("INSERT INTO calendar_events VALUES(?,?,?,?)", ("google:main", "primary", "daily", dumps(master)))
    return cancelled


def set_exception(core, document):
    with core.db.transaction() as db:
        if document is None:
            db.execute("DELETE FROM calendar_events WHERE event_id='exception'")
        else:
            db.execute("INSERT OR REPLACE INTO calendar_events VALUES(?,?,?,?)", ("google:main", "primary", "exception", dumps(document)))


def mappings(core):
    with core.db.connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM calendar_mappings WHERE provider='feishu'")]


def test_cancel_then_restore_recreates_instead_of_patching_deleted_event(tmp_path):
    core, feishu = build(tmp_path), Feishu()
    cancelled = setup(core)
    sync = CalendarSync(core, {}, feishu)
    sync.mirror()
    assert len(feishu.live) == 3
    set_exception(core, cancelled)
    sync.mirror()
    assert len(feishu.live) == 2
    set_exception(core, None)  # the occurrence is restored in Google
    feishu.calls.clear()
    sync.mirror()
    assert [method for method, _ in feishu.calls] == ["POST"]
    assert len(feishu.live) == 3
    rows = mappings(core)
    assert len(rows) == 3 and all('"deleted"' not in r["document"] for r in rows)
    assert {r["event_id"] for r in rows} == feishu.live
    feishu.calls.clear()
    sync.mirror()
    assert feishu.calls == []  # stable afterwards


def test_retry_of_recreation_reuses_its_key_and_creates_once(tmp_path):
    core, feishu = build(tmp_path), Feishu()
    cancelled = setup(core)
    sync = CalendarSync(core, {}, feishu)
    sync.mirror()
    original_keys = set(feishu.by_key)
    set_exception(core, cancelled)
    sync.mirror()
    set_exception(core, None)
    feishu.fail_next_post = True
    with pytest.raises(ProviderError):
        sync.mirror()
    sync.mirror()
    new_keys = set(feishu.by_key) - original_keys
    assert len(new_keys) == 1  # the retry reused the re-creation key, the provider created one event
    assert len(feishu.live) == 3 and len(mappings(core)) == 3


def test_second_cancel_and_restore_uses_a_fresh_generation(tmp_path):
    core, feishu = build(tmp_path), Feishu()
    cancelled = setup(core)
    sync = CalendarSync(core, {}, feishu)
    sync.mirror()
    for _ in range(2):
        set_exception(core, cancelled)
        sync.mirror()
        set_exception(core, None)
        sync.mirror()
    assert len(feishu.by_key) == 5 and len(feishu.live) == 3


def test_occurrence_still_cancelled_in_google_is_not_recreated(tmp_path):
    core, feishu = build(tmp_path), Feishu()
    cancelled = setup(core)
    sync = CalendarSync(core, {}, feishu)
    sync.mirror()
    set_exception(core, cancelled)
    sync.mirror()
    feishu.calls.clear()
    sync.mirror()
    assert feishu.calls == [] and len(feishu.live) == 2
