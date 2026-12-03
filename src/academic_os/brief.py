"""Morning brief and study-block check-ins (week 3, #15).

The brief is one read for an agent's 08:30 job: today's study blocks, deadlines in the next 72 hours, mail waiting
for review, yesterday's blocks still without a check-in, and one line of system health. A quiet day gives a short
text. Check-ins record whether a study block was done; they feed R7 (study-block completion).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .core import Conflict, moment, utcnow
from .mail_triage import formal, review_state

OPEN = {"pending", "in_progress", "unknown"}
CLOSED = {"completed", "submitted", "cancelled"}


def blocks(item):
    """All study blocks an item has had or will have, by start time: the stored blocks plus the live schedule
    (which the owner may have moved in the calendar)."""
    found = {b["start"]: b["end"] for b in item.get("study_blocks") or []}
    if item.get("scheduled_start") and item.get("scheduled_end"):
        found.setdefault(item["scheduled_start"], item["scheduled_end"])
    return [{"start": s, "end": e} for s, e in sorted(found.items())]


def checkin(core, item_id, start, done, actor="user"):
    """Record whether the study block starting at ``start`` was done. Only a block that exists and has begun."""
    start_at = moment(start)
    if not start_at:
        raise ValueError("start must be a timezone-aware time")
    with core.db.transaction() as db:
        item = core._get(db, item_id)
        if not item:
            raise KeyError(item_id)
        match = next((b for b in blocks(item) if moment(b["start"]) == start_at), None)
        if not match:
            raise Conflict("study_block_not_found")
        if start_at > datetime.now(timezone.utc):
            raise Conflict("study_block_not_started")
        checkins = item.setdefault("block_checkins", {})
        checkins[match["start"]] = {"done": bool(done), "at": utcnow()}
        # No version bump: a check-in changes no schedule, and a bump would make a queued calendar push skip as stale.
        core._put(db, item)
        core.audit(db, actor, "item.block_checkin", item_id, {"start": match["start"], "done": bool(done)})
        return {"item_id": item_id, "start": match["start"], "done": bool(done)}


def block_completion(items, start, now):
    """R7 over blocks that ended inside [start, now). A block counts as done when it was checked in as done, or
    when its item was completed or submitted; an unanswered block counts as not done and is listed."""
    done = total = 0
    unanswered = []
    for item in items:
        if item["status"] == "cancelled":
            continue
        answers = item.get("block_checkins") or {}
        for block in blocks(item):
            end = moment(block["end"])
            if not end or not start <= end < now:
                continue
            total += 1
            answer = answers.get(block["start"])
            if (answer and answer["done"]) or item["status"] in {"completed", "submitted"}:
                done += 1
            elif not answer:
                unanswered.append({"item_id": item["id"], "start": block["start"]})
    return {"done": done, "blocks": total, "unanswered": unanswered}


def health_line(health):
    problems = []
    if not health["worker_online"]:
        problems.append("后台未运行")
    for state in health["authorizations"]:
        if state["state"] in {"reauthorization_required", "expiring"}:
            problems.append(f"{state['account_id']} 授权{'失效' if state['state'] == 'reauthorization_required' else '即将过期'}")
    stale = [s["id"] for s in health["sources"] if s["stale"]]
    if stale:
        problems.append("采集过期：" + "、".join(stale[:3]) + ("等" if len(stale) > 3 else ""))
    return "；".join(problems) if problems else "正常"


def morning_brief(core, now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    tz = ZoneInfo(core.settings.timezone)
    today = now.astimezone(tz).date()
    yesterday = today - timedelta(days=1)
    items = core.list_items()
    today_blocks, missed_checkins, due_soon, mail_pending = [], [], [], 0
    for item in items:
        if review_state(item) == "pending" and item["status"] not in CLOSED:
            mail_pending += 1
        if not formal(item) or item["status"] == "cancelled":
            continue
        answers = item.get("block_checkins") or {}
        for block in blocks(item):
            day = moment(block["start"]).astimezone(tz).date()
            entry = {"item_id": item["id"], "title": item["title"], "course": item.get("course", ""), **block}
            if day == today and item["status"] in OPEN:
                today_blocks.append(entry)
            elif day == yesterday and block["start"] not in answers and item["status"] in OPEN:
                missed_checkins.append(entry)
        due = moment(item.get("source_due_at"))
        if item["status"] in OPEN and due and now <= due <= now + timedelta(hours=72):
            due_soon.append({"item_id": item["id"], "title": item["title"], "course": item.get("course", ""), "due_at": item["source_due_at"],
                             "hours_remaining": round((due - now).total_seconds() / 3600, 1), "scheduled": bool(item.get("scheduled_start"))})
    today_blocks.sort(key=lambda b: b["start"])
    due_soon.sort(key=lambda d: d["due_at"])
    health = health_line(core.health())

    def clock(value):
        return moment(value).astimezone(tz).strftime("%H:%M")

    lines = [f"{today.isoformat()} 学业早报"]
    if health != "正常":
        lines.append("⚠ " + health)
    if today_blocks:
        lines.append("今天的学习块：")
        lines += [f"- {clock(b['start'])}–{clock(b['end'])} {b['title']}" for b in today_blocks[:8]]
    if due_soon:
        lines.append("72 小时内截止：")
        lines += [f"- {d['title']}（{d['course'] or '无课程'}）剩 {d['hours_remaining']} 小时{'' if d['scheduled'] else '，未安排'}" for d in due_soon[:6]]
    if missed_checkins:
        lines.append(f"昨天有 {len(missed_checkins)} 个学习块还没打卡：" + "、".join(b["title"] for b in missed_checkins[:4]))
    if mail_pending:
        lines.append(f"待核对邮件 {mail_pending} 封")
    if not (today_blocks or due_soon or missed_checkins or mail_pending):
        lines.append("今天没有学习块，72 小时内没有截止。")
    return {"date": today.isoformat(), "generated_at": now.isoformat(), "health": health, "today_blocks": today_blocks,
            "due_72h": due_soon, "missed_checkins": missed_checkins, "mail_pending": mail_pending, "text": "\n".join(lines)}
