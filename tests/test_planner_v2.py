"""Planner v2 (#14): default estimates, study blocks, deadline buffer, daily cap, exam review, block advance."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from academic_os.config import Settings
from academic_os.core import Conflict, Core
from academic_os.db import Database
from academic_os.planner import generate_plan

HK = ZoneInfo("Asia/Hong_Kong")
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=HK)


def hub(tmp_path, **planner):
    settings = Settings(data_dir=tmp_path, planner=planner)
    return Core(Database(settings.database_path), settings)


def at(day, hour, minute=0):
    return datetime(2026, 12, 7 + day, hour, minute, tzinfo=HK)


def item(core, title, due, kind="assignment", minutes=None):
    data = {"title": title, "kind": kind, "due_at": due.isoformat()}
    if minutes:
        data["estimate_minutes"] = minutes
    return core.create_item(data)


def plan(core, busy=(), days=7):
    return generate_plan(core.list_items(), list(busy), core.settings, NOW, days)


def local_days(change):
    blocks = change.get("blocks") or [change]
    return [datetime.fromisoformat(b["start"]).astimezone(HK).date() for b in blocks]


def minutes(change):
    blocks = change.get("blocks") or [change]
    return sum((datetime.fromisoformat(b["end"]) - datetime.fromisoformat(b["start"])).total_seconds() / 60 for b in blocks)


def test_kind_default_estimate_is_split_into_blocks_on_different_days(tmp_path):
    core = hub(tmp_path)
    essay = item(core, "Essay", at(5, 23))
    result = plan(core)
    change = result["changes"][0]
    assert change["item_id"] == essay["id"] and minutes(change) == 180
    assert len(change["blocks"]) == 2 and len(set(local_days(change))) == 2
    assert (change["start"], change["end"]) == (change["blocks"][0]["start"], change["blocks"][0]["end"])
    assert result["notes"][0] == {"item_id": essay["id"], "minutes": 180, "estimate_source": "default", "blocks": 2, "tight": False}


def test_owner_estimate_is_kept_and_generic_task_still_needs_one(tmp_path):
    core = hub(tmp_path)
    item(core, "Short", at(5, 23), minutes=60)
    task = item(core, "Errand", at(5, 23), kind="task")
    result = plan(core)
    assert "blocks" not in result["changes"][0] and minutes(result["changes"][0]) == 60
    assert result["notes"][0]["estimate_source"] == "owner"
    assert result["unplaced"] == [{"item_id": task["id"], "reason": "missing_estimate"}]


def full_day(day):
    return {"start": at(day, 9).isoformat(), "end": at(day, 21).isoformat()}


def test_last_day_before_the_deadline_is_a_buffer(tmp_path):
    core = hub(tmp_path)
    item(core, "Lab", at(2, 10), minutes=60)
    change = plan(core, [full_day(0)])["changes"][0]
    assert datetime.fromisoformat(change["start"]) == at(1, 9)  # ends exactly 24 h before the deadline


def test_buffer_is_used_only_when_nothing_else_fits_and_is_flagged(tmp_path):
    core = hub(tmp_path)
    item(core, "Lab", at(2, 10), minutes=60)
    busy = [full_day(0), {"start": at(1, 9).isoformat(), "end": at(1, 12).isoformat()}]
    result = plan(core, busy)
    assert datetime.fromisoformat(result["changes"][0]["start"]) == at(1, 12)
    assert result["notes"][0]["tight"] is True


def test_daily_cap_spreads_work_across_days(tmp_path):
    core = hub(tmp_path, daily_cap_minutes=120)
    for name in "ABC":
        item(core, name, at(6, 20), minutes=90)
    days = [local_days(c)[0] for c in plan(core)["changes"]]
    assert len(set(days)) == 3


def test_lighter_days_are_preferred_over_a_crowded_today(tmp_path):
    core = hub(tmp_path, weights={"early": 0.0, "load": 1.0})
    item(core, "First", at(6, 20), minutes=60)
    item(core, "Second", at(6, 20), minutes=60)
    first, second = plan(core)["changes"]
    assert local_days(first) != local_days(second)


def test_exam_review_is_spread_one_block_a_day_before_the_exam(tmp_path):
    core = hub(tmp_path)
    exam = item(core, "Final", at(6, 9), kind="exam")
    change = next(c for c in plan(core)["changes"] if c["item_id"] == exam["id"])
    days = local_days(change)
    assert len(days) == 5 and len(set(days)) == 5 and minutes(change) == 360
    assert all(datetime.fromisoformat(b["end"]) <= at(5, 9) for b in change["blocks"])


def test_item_that_does_not_fully_fit_takes_no_time(tmp_path):
    core = hub(tmp_path)
    big = item(core, "Big", at(1, 12), minutes=270)  # three blocks, but only today and tomorrow morning
    small = item(core, "Small", at(6, 12), minutes=60)
    result = plan(core)
    assert [u["item_id"] for u in result["unplaced"]] == [big["id"]] and result["unplaced"][0]["reason"] == "insufficient_time"
    assert [c["item_id"] for c in result["changes"]] == [small["id"]]
    assert datetime.fromisoformat(result["changes"][0]["start"]) == at(0, 9)


def confirm(core, changes, key="k"):
    draft = core.create_draft(changes, key)
    return core.confirm_draft(draft["id"], key)


def test_confirmed_blocks_are_stored_and_other_items_plan_around_them(tmp_path):
    core = hub(tmp_path)
    essay = item(core, "Essay", at(5, 23))
    change = plan(core)["changes"][0]
    confirm(core, [change])
    stored = core.get_item(essay["id"])
    assert stored["study_blocks"] == change["blocks"] and stored["scheduled_start"] == change["start"]
    item(core, "Next", at(6, 23), minutes=90)
    later = plan(core)["changes"][0]
    taken = [(datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])) for b in change["blocks"]]
    a, b = datetime.fromisoformat(later["start"]), datetime.fromisoformat(later["end"])
    assert not any(a < end and b > start for start, end in taken)


def test_blocks_are_validated_on_draft_and_confirm(tmp_path):
    core = hub(tmp_path)
    essay = item(core, "Essay", at(2, 12))
    first = {"start": at(0, 9).isoformat(), "end": at(0, 10).isoformat()}
    base = {"item_id": essay["id"], "expected_version": essay["version"], "start": first["start"], "end": first["end"]}
    with pytest.raises(ValueError):
        core.create_draft([{**base, "blocks": [first, {"start": at(0, 9, 30).isoformat(), "end": at(0, 11).isoformat()}]}], "overlap")
    with pytest.raises(ValueError):
        core.create_draft([{**base, "blocks": [{"start": at(1, 9).isoformat(), "end": at(1, 10).isoformat()}, first]}], "first")
    with pytest.raises(Conflict):
        confirm(core, [{**base, "blocks": [first, {"start": at(3, 9).isoformat(), "end": at(3, 10).isoformat()}]}], "late")


def test_schedule_moves_to_the_next_block_after_the_current_one(tmp_path):
    core = hub(tmp_path)
    essay = item(core, "Essay", at(5, 23))
    change = plan(core)["changes"][0]
    confirm(core, [change])
    first_end = datetime.fromisoformat(change["blocks"][0]["end"])
    assert core.advance_study_blocks(first_end - timedelta(minutes=1)) == []
    assert core.advance_study_blocks(first_end + timedelta(minutes=1)) == [essay["id"]]
    moved = core.get_item(essay["id"])
    assert (moved["scheduled_start"], moved["scheduled_end"]) == (change["blocks"][1]["start"], change["blocks"][1]["end"])
    with core.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs WHERE kind='calendar_push' AND json_extract(payload,'$.item_id')=?", (essay["id"],)).fetchone()[0] == 2
    assert core.advance_study_blocks(first_end + timedelta(minutes=2)) == []  # stable


def test_finished_item_does_not_advance(tmp_path):
    core = hub(tmp_path)
    essay = item(core, "Essay", at(5, 23))
    change = plan(core)["changes"][0]
    confirm(core, [change])
    current = core.get_item(essay["id"])
    core.update_item(essay["id"], {"status": "completed"}, current["version"])
    assert core.advance_study_blocks(datetime.fromisoformat(change["blocks"][0]["end"]) + timedelta(minutes=1)) == []


def test_planner_options_are_validated(tmp_path):
    for bad in ({"block_min_minutes": 100, "block_max_minutes": 60}, {"buffer_hours": -1}, {"estimates": {"exam": 0}}):
        with pytest.raises(ValueError):
            Settings(data_dir=tmp_path, planner=bad)


def test_now_is_respected_in_utc(tmp_path):
    core = hub(tmp_path)
    item(core, "Quick", at(3, 12), minutes=30)
    change = plan(core)["changes"][0]
    assert datetime.fromisoformat(change["start"]).tzinfo == timezone.utc
