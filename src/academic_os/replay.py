"""Semester replay (v1.0 圣诞版, R1/R2/R4/R5 retrospective).

Answers "had Academic OS been running all semester, would it have missed a deadline, and were its mail candidates
right?" from what the database already holds. Read-only: it never writes items, jobs, notifications, meta or the
mail feed. The optional Gmail dry run (``mail_dry_run``) reads historical mail with the read-only scope and keeps the
result in memory and in a local CSV export; nothing enters the live pipeline, so it cannot push, notify or remind.

A part the stored data cannot answer is ``not_measured`` with the reason, never zero and never a pass.
"""
from __future__ import annotations

import copy
import csv
import json
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parseaddr
from pathlib import Path
from zoneinfo import ZoneInfo

from .core import moment
from .kpi import TARGETS, not_measured, verdict
from .mail_triage import formal, mail_evidence, pure_mail, review_state

LATE_HOURS = 72
CLOSED = {'completed', 'submitted', 'cancelled'}
MAX_DAYS = 366
SOURCE_ORDER = ('moodle', 'assessment_baseline', 'gmail', 'manual')
DEFAULT_SCHOOL_DOMAINS = ('hkbu.edu.hk', 'life.hkbu.edu.hk')


def window(core, start, end):
    """[start 00:00, end+1 00:00) in the configured timezone, as aware UTC datetimes."""
    start, end = (value if isinstance(value, date) else date.fromisoformat(str(value)) for value in (start, end))
    if end < start:
        raise ValueError('replay: --to must not be before --from')
    if (end - start).days + 1 > MAX_DAYS:
        raise ValueError(f'replay window must be at most {MAX_DAYS} days')
    tz = ZoneInfo(core.settings.timezone)
    begin = datetime.combine(start, datetime.min.time(), tz).astimezone(timezone.utc)
    close = datetime.combine(end + timedelta(days=1), datetime.min.time(), tz).astimezone(timezone.utc)
    return start, end, begin, close


def primary_source(item):
    sources = {e.get('source', '').split(':', 1)[0] for e in item.get('evidence', [])}
    return next((name for name in SOURCE_ORDER if name in sources), 'manual')


def first_seen(item):
    """When Academic OS first held the item: its creation time (an evidence observed_at is refreshed whenever the
    source record changes, so the earliest of all of them is the first sighting)."""
    times = [moment(item.get('created_at'))] + [moment(e.get('observed_at')) for e in item.get('evidence', [])]
    times = [t for t in times if t]
    return min(times) if times else None


def _moodle_rows(db):
    out = {}
    for item_id, document in db.execute("SELECT item_id,document FROM source_records WHERE source='moodle' ORDER BY source_id"):
        out.setdefault(item_id, json.loads(document))
    return out


def open_date(record):
    """Moodle's own 'open' time for an activity (assignment allowsubmissionsfromdate, quiz timeopen), if any.
    It estimates when an always-on Academic OS would first have seen an activity collected after the fact."""
    if not record:
        return None
    try:
        evidence = json.loads(record.get('evidence_text') or '{}')
    except (TypeError, ValueError):
        return None
    activity = evidence.get('activity') if isinstance(evidence.get('activity'), dict) else {}
    for field in ('allowsubmissionsfromdate', 'timeopen'):
        value = activity.get(field)
        if type(value) is int and value > 0:
            return datetime.fromtimestamp(value, timezone.utc)
    return None


def _schedule_marks(db):
    mapped = {row[0] for row in db.execute('SELECT DISTINCT item_id FROM calendar_mappings')}
    pushed = {row[0] for row in db.execute("SELECT DISTINCT json_extract(payload,'$.item_id') FROM jobs WHERE kind='calendar_push'")}
    return mapped, pushed


def _reminders(db):
    out = {}
    rows = db.execute("SELECT item_id,channel,json_extract(document,'$.level'),created_at FROM notifications "
                      "WHERE item_id IS NOT NULL AND json_extract(document,'$.level') IS NOT NULL ORDER BY created_at")
    for item_id, channel, level, created_at in rows:
        entry = out.setdefault(item_id, {'count': 0, 'first_at': created_at, 'levels': [], 'channels': []})
        entry['count'] += 1
        if level not in entry['levels']:
            entry['levels'].append(level)
        if channel not in entry['channels']:
            entry['channels'].append(channel)
    return out


def deadline_rows(core, begin, close, now):
    """Every formal deadline inside the window, Moodle first, with first sighting, lead time and follow-up."""
    with core.db.connect() as db:
        moodle = _moodle_rows(db)
        mapped, pushed = _schedule_marks(db)
        reminders = _reminders(db)
    cutoff = min(close, now)
    rows = []
    for item in core.list_items():
        due = moment(item.get('source_due_at'))
        if not formal(item) or item['status'] == 'cancelled' or item.get('calendar_deleted') or not due or not begin <= due < close:
            continue
        seen = first_seen(item)
        record = moodle.get(item['id'])
        if seen and seen < due:
            basis, visible, lead = 'observed', seen, (due - seen).total_seconds() / 3600
        elif (opened := open_date(record)) and opened < due:
            basis, visible, lead = 'moodle_open_date', opened, (due - opened).total_seconds() / 3600
        else:
            basis, visible, lead = 'not_measured', None, None
        submission = (record or {}).get('submission_status') or 'unknown'
        how = [name for name, hit in (('schedule', bool(item.get('scheduled_start'))), ('study_blocks', bool(item.get('study_blocks'))),
                                      ('calendar_event', item['id'] in mapped), ('calendar_push', item['id'] in pushed)) if hit]
        flags = []
        if due < cutoff and submission != 'submitted' and item['status'] not in {'submitted', 'completed'}:
            flags.append('not_submitted')
        if lead is not None and lead < LATE_HOURS:
            flags.append('seen_late')
        rows.append({'id': item['id'], 'title': item.get('title'), 'course': item.get('course', ''), 'kind': item.get('kind'),
                     'source': primary_source(item), 'due_at': item['source_due_at'],
                     'first_seen_at': seen.isoformat() if seen else None, 'lead_basis': basis,
                     'visible_from': visible.isoformat() if visible else None, 'lead_hours': None if lead is None else round(lead, 1),
                     'submission': submission, 'status': item['status'], 'scheduled': bool(how), 'scheduled_by': how,
                     'reminders': reminders.get(item['id'], {'count': 0, 'first_at': None, 'levels': [], 'channels': []}),
                     'flags': flags})
    rows.sort(key=lambda r: (r['due_at'], SOURCE_ORDER.index(r['source']), r['id']))
    return rows


def missed(rows):
    """R1 replay: deadline passed without a submission, or first seen less than 72 h before it."""
    if not rows:
        return not_measured('no formal deadline in the window (run a full Moodle sync first)')
    candidates = [{'id': r['id'], 'title': r['title'], 'course': r['course'], 'due_at': r['due_at'], 'reasons': r['flags'],
                   'lead_hours': r['lead_hours'], 'submission': r['submission']} for r in rows if r['flags']]
    unknown = sum(r['lead_basis'] == 'not_measured' for r in rows)
    result = {'value': len(candidates), 'deadlines': len(rows), 'candidates': candidates,
              'not_submitted': sum('not_submitted' in r['flags'] for r in rows),
              'seen_late': sum('seen_late' in r['flags'] for r in rows), 'lead_not_measured': unknown,
              'target': TARGETS['R1_missed_deadlines'], 'verdict': verdict(len(candidates), TARGETS['R1_missed_deadlines'], False),
              'note': 'candidates: confirm each; a deadline done offline or with an unknown school status shows up here too'}
    if candidates == [] and unknown:
        # Zero candidates while some lead times are unknown is not a clean pass.
        result.update(verdict='incomplete', note=f'{unknown} deadline(s) were first collected after they passed and Moodle '
                                                 'gives no open date; whether they would have been seen 72 h ahead is unknown')
    return result


def coverage(core, rows):
    from . import reconcile
    report = reconcile.latest(core)
    if not report or report.get('coverage') is None:
        return not_measured('no Moodle reconciliation recorded yet (needs a full Moodle sync)')
    return {'value': report['coverage'], 'listed': report['listed'], 'in_academic_os': report['in_academic_os'],
            'missing': len(report.get('missing', [])), 'snapshot_complete': report.get('complete'), 'as_of': report.get('generated_at'),
            'moodle_deadlines_in_window': sum(r['source'] == 'moodle' for r in rows),
            'target': TARGETS['R2_moodle_coverage'], 'verdict': verdict(report['coverage'], TARGETS['R2_moodle_coverage']),
            'note': 'latest snapshot, not per window; spot-check a few courses on the Moodle site'}


def _mail_times(db):
    return {row[0]: row[1] for row in db.execute('SELECT id,received_at FROM mail')}


def mail_section(core, begin, close):
    """Mail candidates anchored on the mail's arrival time (falls back to the first sighting)."""
    with core.db.connect() as db:
        received = _mail_times(db)
        span = db.execute('SELECT MIN(received_at),MAX(received_at),COUNT(*) FROM mail WHERE received_at>=? AND received_at<?',
                          (begin.isoformat(), close.isoformat())).fetchone()
        earliest = db.execute('SELECT MIN(received_at) FROM mail').fetchone()[0]
    counts = {'pending': 0, 'confirmed': 0, 'ignored': 0}
    corroborated = 0
    for item in core.list_items():
        state = review_state(item)
        if state is None:
            continue
        times = [moment(received[key]) for key in item.get('mail_keys', []) if key in received]
        times = [t for t in times if t] or [t for t in (moment(e.get('observed_at')) for e in mail_evidence(item)) if t] or [first_seen(item)]
        anchor = min(t for t in times if t) if any(times) else None
        if not anchor or not begin <= anchor < close:
            continue
        counts[state] += 1
        corroborated += not pure_mail(item)
    stored = {'messages_in_window': span[2], 'first_received_at': span[0], 'last_received_at': span[1]}
    first = moment(earliest)
    partial = first is None or first > begin
    out = {'candidates': sum(counts.values()), **counts, 'corroborated_by_other_source': corroborated, 'stored_mail': stored,
           'mail_coverage': 'none' if first is None else 'partial' if partial else 'full',
           'note': None if not partial else ('no mail stored' if first is None else f'stored mail starts {earliest}; earlier weeks are not covered')}
    reviewed = counts['confirmed'] + counts['ignored']
    if not reviewed:
        reason = ('no mail stored for the window: collect_gmail keeps a rolling window; see docs/REPLAY.md (mail dry run)'
                  if not span[2] else 'no candidate in the window was confirmed or ignored yet')
        out['R4_mail_candidate_precision'] = not_measured(reason)
    else:
        precision = round(counts['confirmed'] / reviewed, 3)
        out['R4_mail_candidate_precision'] = {'value': precision, 'confirmed': counts['confirmed'], 'ignored': counts['ignored'],
                                              'pending': counts['pending'], 'partial': partial,
                                              'target': TARGETS['R4_mail_candidate_precision'],
                                              'verdict': verdict(precision, TARGETS['R4_mail_candidate_precision'])}
    return out


def _known_at(row, at):
    return row['lead_basis'] == 'not_measured' or moment(row['visible_from']) <= at


def plan_replay(core, rows, begin, close, now):
    """R5 replay: run the planner once a week as of that week's start, on the items it would have known then."""
    from .calendars import calendar_busy
    from .planner import generate_plan
    from .sources import local_busy
    by_id = {r['id']: r for r in rows}
    items = {i['id']: i for i in core.list_items()}
    every = {i['id'] for i in items.values()}
    weeks, total_due, total_placed, reasons = [], 0, 0, {}
    at = begin
    while at < close and at < now:
        horizon = at + timedelta(days=7)
        pool, assumed, unseen = [], 0, []
        for item_id, row in by_id.items():
            due = moment(row['due_at'])
            if due < at:
                continue
            if not _known_at(row, at):
                if due < horizon:
                    unseen.append(item_id)
                continue
            assumed += row['lead_basis'] == 'not_measured' and due < horizon
            simulated = copy.deepcopy(items[item_id])
            simulated.update(status='pending', scheduled_start=None, scheduled_end=None)
            simulated.pop('study_blocks', None)
            pool.append(simulated)
        due_week = [i['id'] for i in pool if moment(i['source_due_at']) < horizon]
        entry = {'week_of': at.isoformat(), 'due': len(due_week) + len(unseen), 'placed': 0, 'unplaced_reasons': {},
                 'assumed_known': assumed}
        if unseen:
            entry['unplaced_reasons']['not_seen_yet'] = len(unseen)
        if due_week:
            try:
                busy = calendar_busy(core, now=at, days=7, exclude_items=every) + local_busy(core, now=at, days=7)
                plan = generate_plan(pool, busy, core.settings, now=at, days=7)
            except (ValueError, KeyError) as exc:
                entry['planner_error'] = str(exc)
                plan = {'changes': [], 'unplaced': [{'item_id': i, 'reason': 'planner_error'} for i in due_week]}
            wanted = set(due_week)
            entry['placed'] = sum(c['item_id'] in wanted for c in plan['changes'])
            for miss in plan['unplaced']:
                if miss['item_id'] in wanted:
                    entry['unplaced_reasons'][miss['reason']] = entry['unplaced_reasons'].get(miss['reason'], 0) + 1
            entry['busy_intervals'] = len(busy) if 'planner_error' not in entry else None
        if entry['due']:
            entry['coverage'] = round(entry['placed'] / entry['due'], 3)
            weeks.append(entry)
            total_due += entry['due']
            total_placed += entry['placed']
            for reason, count in entry['unplaced_reasons'].items():
                reasons[reason] = reasons.get(reason, 0) + count
        at = horizon
    if not total_due:
        return not_measured('no formal deadline in the window to plan for')
    value = round(total_placed / total_due, 3)
    return {'value': value, 'placed': total_placed, 'due': total_due, 'unplaced_reasons': reasons, 'weeks': weeks,
            'target': TARGETS['R5_plan_coverage'], 'verdict': verdict(value, TARGETS['R5_plan_coverage']),
            'note': 'planner dry run as of each week start, schedules stripped; calendar busy time only where it was synced'}


def labels_path(core, start, end):
    return core.settings.data_dir / 'exports' / f'replay-mail-{start}-{end}.csv'


YES, NO = {'y', 'yes', '1', 'true', '是', '对'}, {'n', 'no', '0', 'false', '否', '不是'}


def read_labels(path):
    """Owner labels on a dry-run CSV: label y = a real deadline/to-do, n = not. Blank = not yet labelled."""
    path = Path(path)
    if not path.is_file():
        return None
    yes = no = blank = 0
    with path.open(encoding='utf-8-sig', newline='') as handle:
        for row in csv.DictReader(handle):
            label = (row.get('label') or '').strip().casefold()
            yes += label in YES
            no += label in NO
            blank += label not in YES | NO
    if not yes + no:
        return not_measured(f'{blank} dry-run candidate(s), none labelled yet (fill the label column with y / n)')
    precision = round(yes / (yes + no), 3)
    return {'value': precision, 'confirmed': yes, 'ignored': no, 'unlabelled': blank, 'source': path.name,
            'target': TARGETS['R4_mail_candidate_precision'], 'verdict': verdict(precision, TARGETS['R4_mail_candidate_precision'])}


def replay_report(core, start, end, now=None, labels=None, dry_run=None):
    now = now or datetime.now(timezone.utc)
    start, end, begin, close = window(core, start, end)
    rows = deadline_rows(core, begin, close, now)
    mail = mail_section(core, begin, close)
    if dry_run is not None:
        mail['dry_run'] = dry_run
    label_file = Path(labels) if labels else labels_path(core, start, end)
    mail['R4_dry_run_labels'] = read_labels(label_file) or not_measured('no labelled mail dry-run file (see docs/REPLAY.md)')
    lead = [r['lead_hours'] for r in rows if r['lead_hours'] is not None]
    lead.sort()
    return {'from': start.isoformat(), 'to': end.isoformat(), 'window_utc': [begin.isoformat(), close.isoformat()],
            'generated_at': now.isoformat(), 'read_only': True,
            'deadlines': rows,
            'lead_time': {'median_hours': lead[len(lead) // 2] if lead else None, 'measured': len(lead),
                          'by_basis': {b: sum(r['lead_basis'] == b for r in rows) for b in ('observed', 'moodle_open_date', 'not_measured')}},
            'R1_missed_deadlines': missed(rows), 'R2_moodle_coverage': coverage(core, rows), 'mail': mail,
            'R5_plan_coverage': plan_replay(core, rows, begin, close, now)}


# ---------------------------------------------------------------- Gmail dry run (read-only, nothing stored)

def mail_dry_run(core, account, client, start, end, *, max_messages=3000, min_interval=0.1, retries=5,
                 sleep=time.sleep, clock=time.monotonic, export=True):
    """Fetch the window's school mail with the read-only Gmail scope and run the live extraction on it in memory.
    Nothing is written to the database: no mail rows, no feed entries, no candidates, no notifications. The
    candidates go to a local CSV the owner can label (y / n) to measure R4 for the past semester."""
    from .extraction import email_records, extract_date_nodes
    from .sources import message_text
    start, end, begin, close = window(core, start, end)
    domains = [d.casefold() for d in account.get('school_domains', DEFAULT_SCHOOL_DOMAINS)]
    last = [None]
    stats = {'requests': 0, 'retries': 0}

    def call(path, params):
        for attempt in range(retries + 1):
            if last[0] is not None and (wait := min_interval - (clock() - last[0])) > 0:
                sleep(wait)
            last[0] = clock()
            stats['requests'] += 1
            try:
                return client.request('GET', path, params=params)
            except Exception as exc:  # noqa: BLE001 - only rate limits are retried; the rest stop the dry run
                if getattr(exc, 'status', None) not in {429, 403} or attempt == retries:
                    raise
                stats['retries'] += 1
                sleep(min(60, 2 ** attempt))

    query = f"after:{int(begin.timestamp())} before:{int(close.timestamp())} from:({' OR '.join(domains)})"
    ids, token, truncated, seen_tokens = {}, None, False, set()
    while True:
        params = {'q': query, 'maxResults': 100}
        if token:
            params['pageToken'] = token
        page = call('/gmail/v1/users/me/messages', params)
        for entry in page.get('messages', []):
            ids.setdefault(entry['id'], None)
        token = page.get('nextPageToken')
        if len(ids) >= max_messages:
            truncated = bool(token) or len(ids) > max_messages
            break
        if not token or token in seen_tokens:
            break
        seen_tokens.add(token)
    with core.db.connect() as db:
        stored = {row[0] for row in db.execute("SELECT json_extract(document,'$.id') FROM mail WHERE account=?", (account['id'],))}
    moodle_days = {}
    tz = ZoneInfo(core.settings.timezone)
    for item in core.list_items():
        due = moment(item.get('source_due_at'))
        if due and formal(item) and primary_source(item) == 'moodle':
            moodle_days.setdefault(due.astimezone(tz).date().isoformat(), []).append(item.get('title'))
    candidates, school, already = [], 0, 0
    for message_id in list(ids)[:max_messages]:
        raw = call('/gmail/v1/users/me/messages/' + message_id, {'format': 'full'})
        headers = {h['name'].casefold(): h['value'] for h in raw.get('payload', {}).get('headers', [])}
        sender = parseaddr(headers.get('from', ''))[1].casefold().rpartition('@')[2]
        if not any(sender == d or sender.endswith('.' + d) for d in domains):
            continue
        school += 1
        already += message_id in stored
        received = datetime.fromtimestamp(int(raw.get('internalDate', 0)) / 1000, timezone.utc).isoformat()
        mail = {'id': message_id, 'subject': headers.get('subject', '(无主题)'), 'body': message_text(raw.get('payload', {}))}
        nodes = extract_date_nodes(mail['subject'] + '\n' + mail['body'], core.settings.timezone)
        for record, node in zip(email_records(mail, nodes), nodes):
            match = moodle_days.get(node['date'], [])
            candidates.append({'key': record['source_id'], 'received_at': received, 'subject': mail['subject'], 'sender_domain': sender,
                               'role': node['role'], 'date': node['date'], 'due_at': node['due_at'] or '',
                               'moodle_same_day': '; '.join(match[:3]), 'label': ''})
    result = {'account': account['id'], 'from': start.isoformat(), 'to': end.isoformat(), 'messages_listed': min(len(ids), max_messages),
              'school_messages': school, 'already_stored': already, 'candidates': len(candidates),
              'by_role': {}, 'moodle_same_day': sum(bool(c['moodle_same_day']) for c in candidates),
              'truncated': truncated, 'requests': stats['requests'], 'rate_limit_retries': stats['retries'], 'stored_anything': False,
              'note': 'dry run: nothing entered the database; moodle_same_day is a hint, not R4 (label the CSV for R4)'}
    for c in candidates:
        result['by_role'][c['role']] = result['by_role'].get(c['role'], 0) + 1
    if export:
        target = labels_path(core, start, end)
        result['labels_file'] = str(write_labels(target, candidates))
    return result


FIELDS = ['key', 'received_at', 'subject', 'sender_domain', 'role', 'date', 'due_at', 'moodle_same_day', 'label']


def write_labels(target, candidates):
    """Write the candidate list; labels already entered for the same key survive a rerun."""
    target = Path(target)
    kept = {}
    if target.is_file():
        with target.open(encoding='utf-8-sig', newline='') as handle:
            kept = {row['key']: row.get('label', '') for row in csv.DictReader(handle) if row.get('label')}
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        for c in candidates:
            writer.writerow({**{k: c.get(k, '') for k in FIELDS}, 'label': kept.get(c['key'], c.get('label', ''))})
    return target


# ---------------------------------------------------------------- Markdown

VERDICTS = {'pass': '达标', 'fail': '未达标', 'no_data': '无数据', 'incomplete': '不完整'}
BASIS = {'observed': '实际看到', 'moodle_open_date': 'Moodle 开放时间（估算）', 'not_measured': '未测量'}
FLAGS = {'not_submitted': '已过截止未提交', 'seen_late': '看到时不足 72 小时'}
SUBMISSION = {'submitted': '已提交', 'in_progress': '进行中', 'not_started': '未提交', 'unknown': '未知'}


def _kpi_line(label, entry, percent=False):
    if entry.get('status') == 'not_measured':
        return f"- **{label}**：未测量（{entry['reason']}）"
    value = f"{entry['value']:.0%}" if percent else entry['value']
    return f"- **{label}**：{value}（{VERDICTS.get(entry.get('verdict'), '—')}）"


def render_markdown(report):
    lines = [f"# Academic OS 学期回放 · {report['from']} → {report['to']}", '',
             f"生成于 {report['generated_at']}。只读：没有修改任何数据。未测量的项目不算 0，也不算达标。", '', '## 结论', '',
             _kpi_line('R1 漏截止候选', report['R1_missed_deadlines']),
             _kpi_line('R2 Moodle 覆盖率', report['R2_moodle_coverage'], True),
             _kpi_line('R4 邮件候选精确率（库内审核）', report['mail']['R4_mail_candidate_precision'], True),
             _kpi_line('R4 邮件候选精确率（试算回填标注）', report['mail']['R4_dry_run_labels'], True),
             _kpi_line('R5 排程覆盖率（回放）', report['R5_plan_coverage'], True), '']
    r1 = report['R1_missed_deadlines']
    if r1.get('status') != 'not_measured':
        lines += [f"截止 {r1['deadlines']} 个；已过截止未提交 {r1['not_submitted']}；看到时不足 72 小时 {r1['seen_late']}；"
                  f"提前量未测量 {r1['lead_not_measured']}。", '']
    lead = report['lead_time']
    lines += ['## 截止清单', '', f"提前量中位数：{lead['median_hours'] if lead['median_hours'] is not None else '未测量'} 小时（{lead['measured']} 个可测）。", '',
              '| 截止 | 课程 | 事项 | 来源 | 第一次看到 | 依据 | 提前量（小时） | 学校状态 | 学习块 | 提醒 | 问题 |',
              '|---|---|---|---|---|---|---|---|---|---|---|']
    for r in report['deadlines']:
        cells = [r['due_at'][:16], r['course'], r['title'], r['source'], (r['visible_from'] or r['first_seen_at'] or '')[:16],
                 BASIS[r['lead_basis']], '' if r['lead_hours'] is None else r['lead_hours'], SUBMISSION.get(r['submission'], r['submission']),
                 '有' if r['scheduled'] else '无', r['reminders']['count'], '、'.join(FLAGS[f] for f in r['flags'])]
        lines.append('| ' + ' | '.join(str(c).replace('|', '/') for c in cells) + ' |')
    mail = report['mail']
    lines += ['', '## 邮件', '',
              f"窗口内候选 {mail['candidates']}：确认 {mail['confirmed']}、驳回 {mail['ignored']}、待定 {mail['pending']}；"
              f"库里窗口内邮件 {mail['stored_mail']['messages_in_window']} 封，覆盖：{mail['mail_coverage']}。"]
    if mail.get('note'):
        lines.append(f"说明：{mail['note']}")
    if mail.get('dry_run'):
        d = mail['dry_run']
        lines += ['', f"试算回填（{d['account']}）：学校邮件 {d['school_messages']} 封，其中当时已在库 {d['already_stored']}；"
                      f"会生成候选 {d['candidates']} 个，与 Moodle 截止同日 {d['moodle_same_day']} 个（参考，不是 R4）；"
                      f"请求 {d['requests']} 次，限流重试 {d['rate_limit_retries']} 次{'，结果被截断' if d['truncated'] else ''}。"]
    r5 = report['R5_plan_coverage']
    lines += ['', '## 排程（R5 回放）', '']
    if r5.get('status') == 'not_measured':
        lines.append(f"未测量：{r5['reason']}")
    else:
        lines += ['| 周 | 截止数 | 排上 | 覆盖率 | 排不下的原因 |', '|---|---|---|---|---|']
        for w in r5['weeks']:
            reasons = '、'.join(f'{k}×{v}' for k, v in w['unplaced_reasons'].items())
            lines.append(f"| {w['week_of'][:10]} | {w['due']} | {w['placed']} | {w['coverage']:.0%} | {reasons} |")
        lines += ['', '原因合计：' + ('、'.join(f'{k}×{v}' for k, v in r5['unplaced_reasons'].items()) or '无')]
    lines += ['', '读法见 docs/REPLAY.md。', '']
    return '\n'.join(lines)


def save_markdown(core, report):
    target = core.settings.data_dir / 'exports' / f"replay-{report['from']}-{report['to']}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_markdown(report), encoding='utf-8')
    return target
