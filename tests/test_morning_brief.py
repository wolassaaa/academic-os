"""Week 3 (#15): morning brief and study-block check-ins (R7)."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from academic_os.api import create_app
from academic_os.brief import block_completion, checkin, morning_brief
from academic_os.config import Settings
from academic_os.core import Conflict, Core
from academic_os.db import Database
from academic_os.kpi import weekly_report
from academic_os.security import Auth

HK = ZoneInfo("Asia/Hong_Kong")


def hub(tmp_path):
    settings = Settings(data_dir=tmp_path, secure_cookies=False)
    return Core(Database(settings.database_path), settings)


def scheduled(core, title, blocks, due):
    item = core.create_item({"title": title, "course": "Writing", "kind": "assignment", "due_at": due.isoformat()})
    change = {"item_id": item["id"], "expected_version": item["version"], "start": blocks[0][0].isoformat(), "end": blocks[0][1].isoformat()}
    if len(blocks) > 1:
        change["blocks"] = [{"start": a.isoformat(), "end": b.isoformat()} for a, b in blocks]
    key = "k-" + title
    core.confirm_draft(core.create_draft([change], key)["id"], key)
    return core.get_item(item["id"])


def test_brief_lists_today_blocks_deadlines_mail_and_missed_checkins(tmp_path):
    core = hub(tmp_path)
    now = datetime(2026, 12, 14, 8, 30, tzinfo=HK)
    essay = scheduled(core, "Essay", [(now - timedelta(days=1, hours=-1), now - timedelta(days=1, hours=-2)),
                                      (now + timedelta(hours=2), now + timedelta(hours=3))], now + timedelta(hours=40))
    core.ingest("gmail:main", [{"source_id": "m1", "title": "Seminar sign-up", "kind": "task", "review_state": "needs_date"}])
    brief = morning_brief(core, now.astimezone(timezone.utc))
    assert [b["item_id"] for b in brief["today_blocks"]] == [essay["id"]]
    assert brief["due_72h"][0]["hours_remaining"] == 40.0 and brief["due_72h"][0]["scheduled"]
    assert [b["item_id"] for b in brief["missed_checkins"]] == [essay["id"]]
    assert brief["mail_pending"] == 1
    text = brief["text"]
    assert "10:30–11:30 Essay" in text and "剩 40.0 小时" in text and "昨天有 1 个学习块还没打卡" in text and "待核对邮件 1 封" in text


def test_quiet_day_is_short(tmp_path):
    core = hub(tmp_path)
    core.ingest("moodle", [])  # one successful read: without it the brief cannot call the day quiet
    brief = morning_brief(core)
    lines = brief["text"].splitlines()
    assert lines[-1] == "今天没有学习块，72 小时内没有截止。" and len(lines) <= 3  # date, maybe a health line, the quiet line


def test_health_problems_lead_the_brief(tmp_path, monkeypatch):
    core = hub(tmp_path)
    core.ingest("moodle", [])
    health = core.health()
    health.update(worker_online=False, authorizations=[{"account_id": "main", "state": "reauthorization_required"}])
    monkeypatch.setattr(core, "health", lambda: health)
    brief = morning_brief(core)
    assert brief["health"] == "后台未运行；main 授权失效"
    assert brief["text"].splitlines()[1] == "⚠ 后台未运行；main 授权失效"


def test_checkin_records_done_without_touching_the_schedule(tmp_path):
    core = hub(tmp_path)
    now = datetime.now(timezone.utc)
    first = (now - timedelta(hours=3), now - timedelta(hours=2))
    later = (now + timedelta(days=1), now + timedelta(days=1, hours=1))
    item = scheduled(core, "Essay", [first, later], now + timedelta(days=3))
    result = checkin(core, item["id"], first[0].isoformat(), True)
    assert result["done"] is True
    stored = core.get_item(item["id"])
    assert stored["version"] == item["version"] and stored["block_checkins"][first[0].astimezone(timezone.utc).isoformat()]["done"] is True
    with pytest.raises(Conflict):
        checkin(core, item["id"], later[0].isoformat(), True)  # not started yet
    with pytest.raises(Conflict):
        checkin(core, item["id"], (now - timedelta(hours=5)).isoformat(), True)  # no such block
    with pytest.raises(KeyError):
        checkin(core, "missing", first[0].isoformat(), True)


def test_block_completion_counts_answers_and_finished_items(tmp_path):
    core = hub(tmp_path)
    now = datetime.now(timezone.utc)
    a = scheduled(core, "A", [(now - timedelta(hours=6), now - timedelta(hours=5)), (now - timedelta(hours=4), now - timedelta(hours=3))], now + timedelta(days=2))
    b = scheduled(core, "B", [(now - timedelta(hours=2), now - timedelta(hours=1))], now + timedelta(days=2))
    checkin(core, a["id"], (now - timedelta(hours=6)).isoformat(), True)
    checkin(core, a["id"], (now - timedelta(hours=4)).isoformat(), False)
    result = block_completion(core.list_items(), now - timedelta(days=7), now)
    assert (result["done"], result["blocks"], len(result["unanswered"])) == (1, 3, 1)
    current = core.get_item(b["id"])
    core.update_item(b["id"], {"status": "completed"}, current["version"])
    r7 = weekly_report(core)["kpis"]["R7_study_block_completion"]
    assert (r7["done"], r7["blocks"], r7["value"], r7["verdict"]) == (2, 3, 0.667, "pass")


def test_api_brief_and_checkin_scopes(tmp_path):
    core = hub(tmp_path)
    now = datetime.now(timezone.utc)
    block = (now - timedelta(hours=2), now - timedelta(hours=1))
    item = scheduled(core, "Essay", [block], now + timedelta(days=2))
    auth = Auth(core.db, core.settings)
    reader, writer = auth.issue_token("reader", ["read"]), auth.issue_token("writer", ["read", "draft"])
    client = TestClient(create_app(core))
    assert client.get("/api/v1/brief/morning", headers={"Authorization": "Bearer " + reader}).json()["date"]
    url = f"/api/v1/items/{item['id']}/blocks/checkin"
    body = {"start": block[0].isoformat(), "done": True}
    assert client.post(url, json=body, headers={"Authorization": "Bearer " + reader}).status_code == 403
    assert client.post(url, json={**body, "extra": 1}, headers={"Authorization": "Bearer " + writer}).status_code == 422
    assert client.post(url, json=body, headers={"Authorization": "Bearer " + writer}).json()["done"] is True
