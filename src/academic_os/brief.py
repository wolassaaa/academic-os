"""Morning brief and study-block check-ins (week 3, #15).

The brief is one read for an agent's 08:30 job: today's study blocks, deadlines in the next 72 hours, work past due
and not submitted (up to local day 3), mail waiting for review, yesterday's blocks still without a check-in, and one
line of system health. A quiet day gives a short text, but only when every deadline source (Moodle or mail) has
been read successfully and its latest read worked and is current: never read, or failing now, is not "no homework".
Check-ins record whether a study block was done; they feed R7 (study-block completion).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .core import Conflict, moment, utcnow
from .mail_triage import formal, review_state
from .notifications import OVERDUE_DAYS, date_only_due, stopped

OPEN = {"pending", "in_progress", "unknown"}
CLOSED = {"completed", "submitted", "cancelled"}
# Health rows that are not deadline sources: worker jobs, delivery channels, calendars, connection tests, local files.
INTERNAL_SOURCES = ("job:", "notify:", "calendar:", "google:", "local:")
LATE_DAYS = max(OVERDUE_DAYS)  # past-due work is listed up to the last local day the reminder ladder reminds about it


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


def configured_sources(settings):
    """Deadline sources the settings ask the worker to read: Moodle and each mail account."""
    if settings is None:
        return []
    mail = [a["id"] for a in settings.google_accounts if a.get("gmail", True)] + [a["id"] for a in settings.imap_accounts]
    return (["moodle"] if settings.moodle.get("enabled") else []) + ["gmail:" + account for account in mail]


def retired(source_id, settings):
    """A Moodle or mail source the settings no longer read. Health rows are never pruned, so its old row stays; it
    neither blocks a quiet day nor shows as failing or stale."""
    return settings is not None and (source_id == "moodle" or source_id.startswith("gmail:")) \
        and source_id not in configured_sources(settings)


def label(source_id):
    return "Moodle" if source_id == "moodle" else source_id


def source_gap(health, settings=None):
    """(blocking, never): blocking is a problem text when no deadline source has ever been read successfully, so
    the brief cannot vouch for "no deadlines" ("never read" is not "no homework"); never lists configured sources
    without a successful run while another source works."""
    rows = {s["id"]: s for s in health["sources"] if not s["id"].startswith(INTERNAL_SOURCES)}
    configured = configured_sources(settings)
    never = [s for s in configured if not (rows.get(s) or {}).get("last_success")]
    if any(s.get("last_success") for s in rows.values()):
        return None, never
    if not configured and not rows:
        return "未连接任何来源（Moodle 或邮箱），无法判断有没有截止", []
    names = [label(s) for s in dict.fromkeys(configured + sorted(rows))]
    return "来源从未同步成功（" + "、".join(names[:3]) + ("等" if len(names) > 3 else "") + "），无法判断有没有截止", []


def outdated(health, settings=None):
    """Deadline sources that worked before but whose latest read failed or is out of date: a quiet day cannot be
    vouched for from them ("read failure is not no homework")."""
    return [s["id"] for s in health["sources"] if not s["id"].startswith(INTERNAL_SOURCES) and s.get("last_success")
            and (s["status"] != "ok" or s["stale"]) and not retired(s["id"], settings)]


def listed(sources):
    return "、".join(label(s) for s in sources[:3]) + ("等" if len(sources) > 3 else "")


def health_line(health, settings=None):
    problems = []
    if not health["worker_online"]:
        problems.append("后台未运行")
    for state in health["authorizations"]:
        if state["state"] in {"reauthorization_required", "expiring"}:
            problems.append(f"{state['account_id']} 授权{'失效' if state['state'] == 'reauthorization_required' else '即将过期'}")
    blocking, never = source_gap(health, settings)
    failing = [] if blocking else [s["id"] for s in health["sources"] if not s["id"].startswith(INTERNAL_SOURCES)
                                   and s.get("last_success") and s["status"] != "ok" and not retired(s["id"], settings)]
    if blocking:
        problems.append(blocking)
    elif never:
        problems.append("从未同步成功：" + listed(never))
    if failing:
        problems.append("读取失败：" + listed(failing))
    # Do not name the same source twice: one already reported above is left out of the stale list.
    told = {s["id"] for s in health["sources"] if not s["id"].startswith(INTERNAL_SOURCES)} if blocking else set(never) | set(failing)
    stale = [s["id"] for s in health["sources"] if s["stale"] and s["id"] not in told and not retired(s["id"], settings)]
    if stale:
        problems.append("采集过期：" + "、".join(stale[:3]) + ("等" if len(stale) > 3 else ""))
    return "；".join(problems) if problems else "正常"


def morning_brief(core, now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    tz = ZoneInfo(core.settings.timezone)
    today = now.astimezone(tz).date()
    yesterday = today - timedelta(days=1)
    items = core.list_items()
    today_blocks, missed_checkins, due_soon, overdue, mail_pending = [], [], [], [], 0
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
        # A confirmed mail deadline with a date but no time counts as 23:59 local that day, like its reminders.
        assumed = date_only_due(item, tz)
        due = moment(item.get("source_due_at")) or assumed
        # Work the school already recorded as submitted is not listed, whatever personal status the owner saved.
        if item["status"] not in OPEN or not due or stopped(item):
            continue
        entry = {"item_id": item["id"], "title": item["title"], "course": item.get("course", ""), "due_at": item["source_due_at"]}
        if assumed:
            entry.update(time_unknown=True, assumed_due_at=assumed.isoformat())
        if now <= due <= now + timedelta(hours=72):
            due_soon.append({**entry, "hours_remaining": round((due - now).total_seconds() / 3600, 1), "scheduled": bool(item.get("scheduled_start"))})
        elif due < now and (today - due.astimezone(tz).date()).days <= LATE_DAYS:
            overdue.append({**entry, "hours_overdue": round((now - due).total_seconds() / 3600, 1)})
    today_blocks.sort(key=lambda b: b["start"])
    due_soon.sort(key=lambda d: moment(d["due_at"] or d["assumed_due_at"]))
    overdue.sort(key=lambda d: moment(d["due_at"] or d["assumed_due_at"]))
    state = core.health()
    health = health_line(state, core.settings)
    blocking, never = source_gap(state, core.settings)
    unsure = never + outdated(state, core.settings)

    def clock(value):
        return moment(value).astimezone(tz).strftime("%H:%M")

    lines = [f"{today.isoformat()} 学业早报"]
    if health != "正常":
        lines.append("⚠ " + health)
    if today_blocks:
        lines.append("今天的学习块：")
        lines += [f"- {clock(b['start'])}–{clock(b['end'])} {b['title']}" for b in today_blocks[:8]]
    def unknown(entry):
        return "（时间未知，按当天 23:59 计）" if entry.get("time_unknown") else ""

    if overdue:
        lines.append("已逾期未提交：")
        lines += [f"- {d['title']}（{d['course'] or '无课程'}）已逾期 {d['hours_overdue']} 小时{unknown(d)}" for d in overdue[:6]]
    if due_soon:
        lines.append("72 小时内截止：")
        lines += [f"- {d['title']}（{d['course'] or '无课程'}）剩 {d['hours_remaining']} 小时{'' if d['scheduled'] else '，未安排'}{unknown(d)}" for d in due_soon[:6]]
    if missed_checkins:
        lines.append(f"昨天有 {len(missed_checkins)} 个学习块还没打卡：" + "、".join(b["title"] for b in missed_checkins[:4]))
    if mail_pending:
        lines.append(f"待核对邮件 {mail_pending} 封")
    if not (today_blocks or due_soon or overdue or missed_checkins or mail_pending):
        # Never read or failing now is not "no homework": a quiet day needs every deadline source read and current.
        if blocking:
            lines.append("今天没有学习块；还没有任何来源同步成功，无法判断 72 小时内有没有截止。")
        elif unsure:
            lines.append(f"今天没有学习块；{listed(unsure)} 没有读到最新数据，无法确认 72 小时内有没有截止。")
        else:
            lines.append("今天没有学习块，72 小时内没有截止。")
    return {"date": today.isoformat(), "generated_at": now.isoformat(), "health": health, "today_blocks": today_blocks,
            "due_72h": due_soon, "overdue": overdue, "missed_checkins": missed_checkins, "mail_pending": mail_pending,
            "text": "\n".join(lines)}
