"""Study planner v2 (week 2, #14).

Deterministic and read-only: it proposes changes, a draft confirmation applies them.

- Default estimates by kind (assignment / quiz / exam / reading …); an estimate the owner set is kept.
- Long work is split into 25–90 minute blocks, at most one block of an item per day, spread before the due date.
- The last 24 hours before a deadline are a buffer: used only when nothing else fits, and then flagged ``tight``.
- Each block goes to the cheapest day: earlier days and lighter days cost less (weights configurable), a daily
  focus cap is respected.
- Exams get a review run: their time is spread as one block a day over the days before the exam.
- Items that already have a schedule are never moved; only unscheduled items are placed.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .mail_triage import formal

DEFAULTS = {
    "buffer_hours": 24,
    "block_min_minutes": 25,
    "block_max_minutes": 90,
    "daily_cap_minutes": 240,
    "exam_review_days": 5,
    "weights": {"early": 1.0, "load": 0.5},
    # Minutes. Only these kinds get a default; a generic task without an estimate stays unplaced.
    "estimates": {"assignment": 180, "quiz": 60, "exam": 360, "reading": 60, "lesson": 45, "forum": 30, "workshop": 90},
}
ACTIVE = {"pending", "in_progress", "unknown"}


def options(settings):
    custom = getattr(settings, "planner", None) or {}
    merged = {**DEFAULTS, **{k: v for k, v in custom.items() if k not in {"weights", "estimates"}}}
    merged["weights"] = {**DEFAULTS["weights"], **custom.get("weights", {})}
    merged["estimates"] = {**DEFAULTS["estimates"], **custom.get("estimates", {})}
    return merged


def validate(planner):
    merged = {**DEFAULTS, **planner}
    if not 5 <= merged["block_min_minutes"] <= merged["block_max_minutes"] <= 480:
        raise ValueError("planner blocks must satisfy 5 ≤ min ≤ max ≤ 480 minutes")
    if not 0 <= merged["buffer_hours"] <= 168:
        raise ValueError("planner buffer must be 0–168 hours")
    if not 30 <= merged["daily_cap_minutes"] <= 1440:
        raise ValueError("planner daily cap must be 30–1440 minutes")
    if not 1 <= merged["exam_review_days"] <= 30:
        raise ValueError("exam review must span 1–30 days")
    for value in {**DEFAULTS["estimates"], **planner.get("estimates", {})}.values():
        if not (isinstance(value, int) and 5 <= value <= 6000):
            raise ValueError("default estimates must be 5–6000 minutes")


def parsed(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Busy intervals must have timezone offsets")
    return dt.astimezone(timezone.utc)


def item_blocks(item):
    """Every interval an item holds: its current schedule (which the owner may have moved in the calendar) plus
    the stored study blocks after it. Nothing when it has no schedule (e.g. the event was deleted)."""
    if not item.get("scheduled_start") or not item.get("scheduled_end"):
        return []
    current = (parsed(item["scheduled_start"]), parsed(item["scheduled_end"]))
    later = [(parsed(b["start"]), parsed(b["end"])) for b in item.get("study_blocks") or []]
    return [current] + [b for b in later if b[0] >= current[1]]


def estimate(item, opts):
    if item.get("estimate_minutes"):
        return item["estimate_minutes"], "owner"
    default = opts["estimates"].get(item.get("kind"))
    return (default, "default") if default else (None, None)


def split(minutes, kind, opts):
    """Block lengths (minutes, multiples of 5) for an item."""
    low, high = opts["block_min_minutes"], opts["block_max_minutes"]
    count = math.ceil(minutes / high)
    if kind == "exam":
        count = max(count, min(opts["exam_review_days"], minutes // low))
    size = max(low, math.ceil(minutes / count / 5) * 5)
    sizes = [size] * count
    # Trim the last block so the total matches the estimate (never below the minimum block).
    overshoot = sum(sizes) - minutes
    if overshoot > 0:
        sizes[-1] = max(low, sizes[-1] - overshoot)
    return sizes


def day_window(day, settings, tz, now):
    start = datetime.fromisoformat(f"{day}T{settings.availability['start']}").replace(tzinfo=tz).astimezone(timezone.utc)
    close = datetime.fromisoformat(f"{day}T{settings.availability['end']}").replace(tzinfo=tz).astimezone(timezone.utc)
    start = max(start, now)
    delta = (-int(start.timestamp())) % 900  # round forward to a 15-minute boundary
    if start.microsecond:
        delta = delta or 900
    return (start + timedelta(seconds=delta)).replace(microsecond=0), close


def first_fit(start, limit, duration, occupied):
    while start + duration <= limit:
        end = start + duration
        overlap = next(((a, b) for a, b in occupied if start < b and end > a), None)
        if not overlap:
            return start, end
        start = overlap[1]
    return None


def generate_plan(items, busy, settings, now=None, days=7):
    if not 1 <= days <= 30:
        raise ValueError("Plan horizon must be 1–30 days")
    opts = options(settings)
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    tz = ZoneInfo(settings.timezone)
    local_today = now.astimezone(tz).date()
    occupied = [(parsed(b["start"]), parsed(b["end"])) for b in busy]
    load = {}  # local date -> planned minutes

    def add(interval):
        occupied.append(interval)
        occupied.sort()
        day = interval[0].astimezone(tz).date()
        load[day] = load.get(day, 0) + (interval[1] - interval[0]).total_seconds() / 60

    for item in items:
        if item["status"] == "cancelled":
            continue
        if item["status"] in ACTIVE:
            intervals = item_blocks(item)  # every future block of open work is taken
        elif item.get("scheduled_start") and item.get("scheduled_end"):
            intervals = [(parsed(item["scheduled_start"]), parsed(item["scheduled_end"]))]
        else:
            intervals = []
        for interval in intervals:
            add(interval)
    candidates = [i for i in items if formal(i) and i["status"] in ACTIVE and not i.get("scheduled_start") and not i.get("calendar_deleted")]
    candidates.sort(key=lambda i: (-i["priority"], i.get("source_due_at") or "9999", -(i.get("weight_pct") or 0), i["id"]))
    days_list = [local_today + timedelta(days=o) for o in range(days) if (local_today + timedelta(days=o)).weekday() in settings.availability["weekdays"]]
    buffer = timedelta(hours=opts["buffer_hours"])
    changes, unplaced, notes = [], [], []
    for item in candidates:
        if item["review_state"] in {"needs_analysis", "conflict"}:
            unplaced.append({"item_id": item["id"], "reason": "needs_review"})
            continue
        minutes, source = estimate(item, opts)
        if not minutes:
            unplaced.append({"item_id": item["id"], "reason": "missing_estimate"})
            continue
        due = parsed(item["source_due_at"]) if item.get("source_due_at") else None
        usable = [d for d in days_list if not due or datetime.combine(d, datetime.min.time(), tz) < due]
        sizes = split(minutes, item.get("kind"), opts)
        placed, used_days, tight = [], set(), False
        for size in sorted(sizes, reverse=True):
            duration = timedelta(minutes=size)
            best = None
            for offset, day in enumerate(usable):
                if day in used_days or load.get(day, 0) + size > opts["daily_cap_minutes"]:
                    continue
                start, close = day_window(day, settings, tz, now)
                relaxed = min(close, due) if due else close
                strict = min(close, due - buffer) if due else close
                slot = first_fit(start, strict, duration, occupied)
                in_buffer = False
                if not slot:
                    slot = first_fit(start, relaxed, duration, occupied)
                    in_buffer = bool(slot)
                if not slot:
                    continue
                cost = (10_000 if in_buffer else 0) + opts["weights"]["early"] * offset * 60 + opts["weights"]["load"] * load.get(day, 0)
                if best is None or cost < best[0]:
                    best = (cost, day, slot, in_buffer)
            if best is None:
                break
            _, day, slot, in_buffer = best
            used_days.add(day)
            tight = tight or in_buffer
            placed.append(slot)
            add(slot)
        if len(placed) < len(sizes):
            # All or nothing: release what this item took, so a half plan never looks like a full one.
            for slot in placed:
                occupied.remove(slot)
                day = slot[0].astimezone(tz).date()
                load[day] -= (slot[1] - slot[0]).total_seconds() / 60
            unplaced.append({"item_id": item["id"], "reason": "insufficient_time", "minutes": minutes, "blocks": len(sizes)})
            continue
        placed.sort()
        change = {"item_id": item["id"], "expected_version": item["version"], "start": placed[0][0].isoformat(), "end": placed[0][1].isoformat()}
        if len(placed) > 1:
            change["blocks"] = [{"start": a.isoformat(), "end": b.isoformat()} for a, b in placed]
        changes.append(change)
        notes.append({"item_id": item["id"], "minutes": minutes, "estimate_source": source, "blocks": len(placed), "tight": tight})
    return {"changes": changes, "unplaced": unplaced, "notes": notes, "generated_at": now.isoformat(), "model_enabled": False}
