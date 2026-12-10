"""Upgrade safety for the Feishu mirror.

In the 2026-12 doc-ablation, 2 of 9 fresh implementations of the restore fix re-used the original create key for
mappings that the pre-fix code had already marked deleted, so a restore could get the deleted event back.
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from academic_os.calendars import CalendarSync
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database, dumps
from academic_os.providers import ProviderError


class Feishu:
    def __init__(self):
        self.live, self.by_key, self.calls = set(), {}, []

    def mirror_event(self, calendar, body, event_id=None, unique_key=None):
        self.calls.append(("PATCH" if event_id else "POST", event_id or unique_key, body.get("summary")))
        if event_id:
            if event_id not in self.live:
                raise ProviderError(404, "not_found")
            return {"event_id": event_id}
        self.by_key.setdefault(unique_key, "evt-" + unique_key[:8])
        self.live.add(self.by_key[unique_key])
        return {"event_id": self.by_key[unique_key]}

    def delete_event(self, calendar, event_id):
        self.live.discard(event_id)


def build(tmp_path):
    settings = Settings(data_dir=tmp_path, mode="live", google_accounts=[{"id": "main", "secret_ref": "google-main", "calendars": [{"id": "primary", "write": True}]}])
    core = Core(Database(settings.database_path), settings)
    core.source_health("calendar:google:main:primary", True, detail={"test_fixture": "empty_calendar"})
    core.settings.feishu = {"calendar_id": "mirror"}
    now = datetime.now(timezone.utc).replace(hour=10, minute=0, second=0, microsecond=0)
    for sid, summary, hour in (("daily", "Seminar", 10), ("other", "Lab", 14)):
        start = now.replace(hour=hour)
        master = {"id": sid, "summary": summary, "start": {"dateTime": start.isoformat()}, "end": {"dateTime": (start + timedelta(hours=1)).isoformat()},
                  "recurrence": ["RRULE:FREQ=DAILY;COUNT=3"]}
        with core.db.transaction() as db:
            db.execute("INSERT INTO calendar_events VALUES(?,?,?,?)", ("google:main", "primary", sid, dumps(master)))
    cancelled = {"id": "exception", "recurringEventId": "daily", "originalStartTime": {"dateTime": (now + timedelta(days=1)).isoformat()}, "status": "cancelled"}
    return core, cancelled


def set_exception(core, document):
    with core.db.transaction() as db:
        if document is None:
            db.execute("DELETE FROM calendar_events WHERE event_id='exception'")
        else:
            db.execute("INSERT OR REPLACE INTO calendar_events VALUES(?,?,?,?)", ("google:main", "primary", "exception", dumps(document)))


def test_mapping_deleted_by_pre_fix_code_is_recreated_under_a_new_key(tmp_path):
    core, cancelled = build(tmp_path)
    feishu = Feishu()
    sync = CalendarSync(core, {}, feishu)
    sync.mirror()
    set_exception(core, cancelled)
    sync.mirror()
    identity = None
    with core.db.transaction() as db:
        for row in db.execute("SELECT * FROM calendar_mappings WHERE provider='feishu'").fetchall():
            if json.loads(row["document"]).get("deleted"):
                # Exactly what the pre-fix code stored: no generation, no pending marker.
                db.execute("UPDATE calendar_mappings SET document=? WHERE provider='feishu' AND event_id=?",
                           (dumps({"hash": "old", "deleted": True}), row["event_id"]))
                identity = row["item_id"]
    assert identity
    set_exception(core, None)
    feishu.calls.clear()
    sync.mirror()
    posts = [key for method, key, _ in feishu.calls if method == "POST"]
    assert posts and hashlib.sha256(identity.encode()).hexdigest() not in posts
    assert len(feishu.live) == 6
