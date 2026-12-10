"""Small per-run history the weekly KPI report reads (H2 availability, H3 sync success, R6 daily use).

Each writer is one cheap INSERT. The usage writer never raises into a request; the sync and heartbeat writers
share the transaction of the state they log. Rows older than ``KEEP_DAYS`` are pruned so the tables stay bounded.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

KEEP_DAYS = 40
log = logging.getLogger(__name__)
_seen_usage = set()


def _now(now=None):
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def record_source_run(db, source, ok, now=None):
    """Called inside source_health's transaction: one row per sync attempt."""
    at = _now(now)
    db.execute("INSERT INTO source_runs(source,ok,at) VALUES(?,?,?)", (source, 1 if ok else 0, at.isoformat()))
    db.execute("DELETE FROM source_runs WHERE at<?", ((at - timedelta(days=KEEP_DAYS)).isoformat(),))


def record_uptime(db, now=None):
    """Called inside the worker heartbeat transaction (every ~10 s): marks the current UTC minute as up."""
    at = _now(now)
    db.execute("INSERT OR IGNORE INTO uptime_minutes(minute) VALUES(?)", (at.strftime('%Y-%m-%dT%H:%M'),))
    db.execute("DELETE FROM uptime_minutes WHERE minute<?", ((at - timedelta(days=KEEP_DAYS)).strftime('%Y-%m-%dT%H:%M'),))


def local_day(core, now=None):
    return _now(now).astimezone(ZoneInfo(core.settings.timezone)).date().isoformat()


def record_usage(core, channel, now=None):
    """Marks today (in the configured timezone) as a day the owner used ``channel``. At most one write per
    process per day and channel."""
    day = local_day(core, now)
    key = (str(core.db.path), day, channel)
    if key in _seen_usage:
        return
    try:
        with core.db.transaction() as db:
            db.execute("INSERT OR IGNORE INTO usage_days(day,channel) VALUES(?,?)", (day, channel))
            db.execute("DELETE FROM usage_days WHERE day<?", (local_day(core, _now(now) - timedelta(days=KEEP_DAYS)),))
        _seen_usage.add(key)
    except Exception:  # noqa: BLE001 - history must never fail a request
        log.warning('usage history write failed', exc_info=True)


def source_success(db, since):
    rows = db.execute("SELECT source,SUM(ok),COUNT(*) FROM source_runs WHERE at>=? GROUP BY source ORDER BY source", (since.isoformat(),)).fetchall()
    return {source: {'ok': ok, 'runs': runs} for source, ok, runs in rows}


def availability(db, start, now):
    """Minutes with a heartbeat ÷ minutes in the window, counted from the first recorded minute so a fresh
    install is not penalised for the time before it existed."""
    first = db.execute("SELECT MIN(minute) FROM uptime_minutes WHERE minute>=?", (start.strftime('%Y-%m-%dT%H:%M'),)).fetchone()[0]
    if not first:
        return None
    begin = max(start, datetime.fromisoformat(first).replace(tzinfo=timezone.utc))
    up = db.execute("SELECT COUNT(*) FROM uptime_minutes WHERE minute>=? AND minute<=?",
                    (begin.strftime('%Y-%m-%dT%H:%M'), now.strftime('%Y-%m-%dT%H:%M'))).fetchone()[0]
    total = int((now - begin).total_seconds() // 60) + 1
    return {'up_minutes': up, 'window_minutes': total, 'since': begin.isoformat()}


def usage_days(db, first_day, last_day):
    rows = db.execute("SELECT day,channel FROM usage_days WHERE day>=? AND day<=? ORDER BY day", (first_day, last_day)).fetchall()
    days = {}
    for day, channel in rows:
        days.setdefault(day, []).append(channel)
    return days
