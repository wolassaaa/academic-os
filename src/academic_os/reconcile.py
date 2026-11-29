"""Moodle reconciliation (#3, week 1 #13) and the urgency digest Hermes reads (weekly_digest).

Reconciliation compares what one Moodle snapshot listed with what Academic OS holds, per course, and keeps the
result in meta ``moodle-reconciliation`` for the board, the agent and KPI R2. It is a self-consistency check of the
collector: an activity Moodle never returns to this token cannot appear here, so a manual spot check of a few
courses against the Moodle site is still part of R2.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from .core import moment, utcnow
from .mail_triage import formal

META_KEY = 'moodle-reconciliation'
CLOSED = {'completed', 'submitted', 'cancelled'}


def build(core, payload):
    snapshot = {str(r['source_id']): r for r in payload.get('records', [])}
    extra = payload.get('reconcile') or {}
    unresolved = list(extra.get('unresolved', []))
    with core.db.connect() as db:
        held = {row[0]: row[1] for row in db.execute("SELECT source_id,item_id FROM source_records WHERE source='moodle'")}
    present = [sid for sid in snapshot if sid in held]
    not_ingested = sorted(sid for sid in snapshot if sid not in held)
    # Only a complete snapshot may say something disappeared; a partial read proves nothing about absence.
    not_in_snapshot = sorted(sid for sid in held if sid not in snapshot) if payload.get('complete') else []
    listed = len(snapshot) + len(unresolved)
    courses = {}
    for row in extra.get('courses', []):
        courses[row['course_id']] = {**row, 'activities': 0, 'in_academic_os': 0, 'without_due': 0, 'unresolved': 0, 'submission': {}}
    by_name = {row['name']: cid for cid, row in courses.items()}

    def bucket(record):
        cid = record.get('course_id') if record.get('course_id') in courses else by_name.get(record.get('course'))
        if cid is None:
            cid = 'unknown:' + str(record.get('course') or '')
            courses.setdefault(cid, {'course_id': None, 'name': record.get('course') or '', 'contents_ok': None,
                                     'activities': 0, 'in_academic_os': 0, 'without_due': 0, 'unresolved': 0, 'submission': {}})
        return courses[cid]

    for sid, record in snapshot.items():
        row = bucket(record)
        row['activities'] += 1
        row['in_academic_os'] += sid in held
        row['without_due'] += not record.get('due_at')
        status = record.get('submission_status', 'unknown')
        row['submission'][status] = row['submission'].get(status, 0) + 1
    for entry in unresolved:
        row = bucket(entry)
        row['activities'] += 1
        row['unresolved'] += 1
    missing = [{'source_id': sid, 'title': snapshot[sid].get('title'), 'course': snapshot[sid].get('course'), 'reason': 'not_ingested'} for sid in not_ingested]
    missing += [{'source_id': None, 'title': u.get('title'), 'course': u.get('course'), 'due_at': u.get('due_at'), 'reason': u.get('reason')} for u in unresolved]
    return {'generated_at': utcnow(), 'complete': bool(payload.get('complete')), 'errors': payload.get('errors', []),
            'steps': extra.get('steps', {}), 'listed': listed, 'in_academic_os': len(present),
            'coverage': round(len(present) / listed, 4) if listed else None,
            'missing': missing, 'not_in_snapshot': not_in_snapshot,
            'courses': sorted(courses.values(), key=lambda r: (r['name'] or '').casefold())}


def record(core, payload):
    report = build(core, payload)
    core.db.set_meta(META_KEY, report)
    return report


def latest(core):
    return core.db.get_meta(META_KEY)


def _submissions(core):
    with core.db.connect() as db:
        rows = db.execute("SELECT item_id,document FROM source_records WHERE source='moodle'").fetchall()
    out = {}
    for item_id, document in rows:
        status = json.loads(document).get('submission_status')
        if status and status != 'unknown':
            out[item_id] = status
    return out


def weekly_digest(core, now=None):
    """Urgency buckets for open formal items: overdue / due within 72 h / within 7 days / later / no date."""
    now = now or datetime.now(timezone.utc)
    submissions = _submissions(core)
    buckets = {'overdue': [], 'due_72h': [], 'due_7d': []}
    later = no_date = 0
    for item in core.list_items():
        if not formal(item) or item['status'] in CLOSED or item.get('calendar_deleted'):
            continue
        due = moment(item.get('source_due_at'))
        if not due:
            no_date += 1
            continue
        hours = (due - now).total_seconds() / 3600
        name = 'overdue' if hours < 0 else 'due_72h' if hours <= 72 else 'due_7d' if hours <= 168 else None
        if name is None:
            later += 1
            continue
        submission = submissions.get(item['id'])
        buckets[name].append({'id': item['id'], 'title': item['title'], 'course': item.get('course', ''), 'kind': item.get('kind'),
                              'due_at': item['source_due_at'], 'hours_remaining': round(hours, 1), 'days_remaining': round(hours / 24, 1),
                              'status': item['status'], 'submission': submission or 'unknown',
                              'scheduled_start': item.get('scheduled_start')})
    for entries in buckets.values():
        entries.sort(key=lambda e: e['due_at'])
    missing = [e for e in buckets['overdue'] if e['submission'] != 'submitted']
    reconciliation = latest(core)
    return {'generated_at': now.isoformat(), 'counts': {**{k: len(v) for k, v in buckets.items()}, 'later': later, 'no_date': no_date,
                                                        'missing': len(missing)},
            **buckets, 'missing': missing,
            'moodle': None if not reconciliation else {k: reconciliation.get(k) for k in ('generated_at', 'complete', 'coverage', 'listed', 'in_academic_os')}
            | {'missing': len(reconciliation.get('missing', []))},
            'window_end': (now + timedelta(days=7)).isoformat()}
