from __future__ import annotations

import hashlib
import html
import json
import re
import time
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from .core import Conflict, identifier, utcnow
from .db import dumps
from . import personal_status
from .mail_triage import formal, mail_evidence, review_revision


SUBMISSION_LABELS = {'submitted': '已提交', 'in_progress': '进行中', 'not_started': '未提交'}
KIND_LABELS = {'assignment': '作业', 'quiz': '测验', 'exam': '考试', 'task': '任务', 'event': '活动'}
CLOSED = {"completed", "submitted", "cancelled"}
LEVELS = [(168, "7d"), (120, "5d"), (72, "3d"), (24, "1d"), (3, "3h"), (0, "due")]
OVERDUE_DAYS = (0, 1, 3)  # local calendar days after the due date; later (and a first sync of old work) stays quiet
DATE_ONLY = re.compile(r':(\d{4}-\d{2}-\d{2}):date$')  # extraction.email_records source_id of a date without a time
MOODLE_ALERT_AFTER_SECONDS = 2 * 3600  # a school maintenance window or a flaky hour stays quiet; a revoked token does not
MOODLE_REASONS = {'moodle_unreadable': '令牌失效或学校站点读不到', 'moodle_incomplete_snapshot': '只读到了一部分课程',
                  'RuntimeError': '采集进程失败（授权或网络）'}


def stopped(item):
    """No reminder once the item is closed, or once the school has observed a submission: a personal status the
    owner saved (the edit form always sends one) keeps showing, but it cannot keep reminders going."""
    return item["status"] in CLOSED or personal_status.school_submitted(item)


def level_for(due, now, tz):
    """The tier for this moment, or None. Before the deadline: the smallest threshold already crossed (missed tiers
    are not replayed). After it: one reminder on local calendar days 0, 1 and 3 after the due date, then none."""
    hours = (due - now).total_seconds() / 3600
    if hours > LEVELS[0][0]:
        return None
    if hours >= 0:
        return [level for threshold, level in LEVELS if hours <= threshold][-1]
    today = now.astimezone(tz).date()
    return "overdue:" + today.isoformat() if (today - due.astimezone(tz).date()).days in OVERDUE_DAYS else None


def date_only_due(item, tz):
    """A confirmed mail deadline that had a date but no time (review_state needs_date): 23:59 local on that date,
    the earliest one if the mail evidence names several. None when there is no such date."""
    if item.get("source_due_at") or item.get("review_state") != "needs_date":
        return None
    days = []
    for entry in mail_evidence(item):
        found = None if entry.get("due_at") else DATE_ONLY.search(str(entry.get("source_id", "")))
        if found:
            try:
                days.append(date.fromisoformat(found[1]))
            except ValueError:
                continue
    if not days:
        return None
    day = min(days)
    return datetime(day.year, day.month, day.day, 23, 59, tzinfo=tz)


def summary_text(value, limit=160):
    """Plain-text requirement summary from Moodle HTML: tags dropped, entities decoded, whitespace folded."""
    if not isinstance(value, str):
        return ''
    text = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', value))).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def moodle_context(core, item_id):
    """Course-side facts for a reminder: school submission state, requirement summary and link (Moodle only)."""
    with core.db.connect() as db:
        row = db.execute("SELECT document FROM source_records WHERE source='moodle' AND item_id=? ORDER BY source_id LIMIT 1", (item_id,)).fetchone()
    if not row:
        return {}
    document = json.loads(row[0])
    try:
        evidence = json.loads(document.get('evidence_text') or '{}')
    except (TypeError, ValueError):
        evidence = {}
    activity = evidence.get('activity') if isinstance(evidence.get('activity'), dict) else {}
    module = evidence.get('module') if isinstance(evidence.get('module'), dict) else {}
    return {'submission': document.get('submission_status'), 'url': document.get('url') or module.get('url'),
            'summary': summary_text(activity.get('intro') or module.get('description'))}


def reminder_body(item, hours, context, assumed_due=None):
    lines = []
    if item.get('course'):
        lines.append(f"课程：{item['course']} · {KIND_LABELS.get(item.get('kind'), '事项')}")
    due = assumed_due.strftime('%Y-%m-%d %H:%M') if assumed_due else item['source_due_at']
    if hours >= 0:
        lines.append(f"截止：{due}（剩余 {hours:.1f} 小时）")
    else:
        lines.append(f"截止：{due}（已逾期 {-hours:.1f} 小时）")
    if assumed_due:
        lines.append('时间未知：邮件只写了日期，按当天 23:59 提醒；知道具体时间后请在工作台补上。')
    if context.get('submission'):
        lines.append('学校提交状态：' + SUBMISSION_LABELS.get(context['submission'], '未能确认'))
    else:
        lines.append(f"状态：{item['status']}")
    if context.get('summary'):
        lines.append('要求：' + context['summary'])
    if context.get('url'):
        lines.append('链接：' + context['url'])
    lines.append('请在工作台确认收到、稍后提醒或完成。')
    return '\n'.join(lines)


class Notifications:
    def __init__(self, core, senders=None):
        self.core, self.senders = core, senders or {}
        self.started = datetime.now(timezone.utc)  # moodle_alert counts only reads attempted since then

    def queue(self, channel, document, key, item_id=None):
        if channel not in {"workbench", "feishu", "email"}:
            raise ValueError("Invalid notification channel")
        with self.core.db.transaction() as db:
            if item_id and "source_due_at" in document:
                current = self.core._get(db, item_id)
                if not formal(current) or review_revision(current) != document.get('mail_review_revision', 0) or current["source_due_at"] != document["source_due_at"] or current.get("deadline_revision", 1) != document.get("deadline_revision", 1) or stopped(current):
                    return None
            previous = db.execute("SELECT id FROM notifications WHERE unique_key=?", (key,)).fetchone()
            if previous:
                return previous[0]
            nid = identifier("notice")
            db.execute("INSERT INTO notifications(id,item_id,channel,state,document,due_at,unique_key,created_at) VALUES(?,?,?,?,?,?,?,?)", (nid, item_id, channel, "delivered" if channel == "workbench" else "queued", dumps(document), time.time(), key, utcnow()))
            return nid

    def list(self):
        with self.core.db.connect() as db:
            return [{**dict(r), "document": json.loads(r["document"])} for r in db.execute("SELECT * FROM notifications ORDER BY created_at DESC LIMIT 300")]

    def dispatch_one(self, now=None):
        now = time.time() if now is None else now
        lease = identifier("lease")
        with self.core.db.transaction() as db:
            db.execute("UPDATE notifications SET state='failed',lease_token=NULL,lease_until=NULL WHERE state='sending' AND lease_until<?", (now,))
            row = db.execute("SELECT * FROM notifications WHERE state IN ('queued','failed','snoozed') AND due_at<=? ORDER BY due_at LIMIT 1", (now,)).fetchone()
            if not row:
                return None
            if row["item_id"]:
                item = self.core._get(db, row["item_id"])
                document = json.loads(row["document"])
                if "source_due_at" in document and (not formal(item) or review_revision(item) != document.get('mail_review_revision', 0) or item["source_due_at"] != document["source_due_at"] or item.get("deadline_revision", 1) != document.get("deadline_revision", 1)):
                    db.execute("UPDATE notifications SET state='superseded' WHERE id=?", (row["id"],))
                    return row["id"]
                if stopped(item):
                    db.execute("UPDATE notifications SET state='completed' WHERE id=?", (row["id"],))
                    return row["id"]
            if row["channel"] == "workbench":
                db.execute("UPDATE notifications SET state='delivered',last_error=NULL WHERE id=?", (row["id"],))
                return row["id"]
            if self.core.settings.mode == "shadow":
                db.execute("UPDATE notifications SET state='preview' WHERE id=?", (row["id"],))
                return row["id"]
            db.execute("UPDATE notifications SET state='sending',attempts=attempts+1,lease_until=?,lease_token=? WHERE id=?", (now + 90, lease, row["id"]))
        document = json.loads(row["document"])
        try:
            sender = self.senders.get(row["channel"])
            if not sender:
                raise RuntimeError("channel_not_configured")
            receipt = sender(document, row["id"])
            if not receipt:
                raise RuntimeError("missing_channel_receipt")
            with self.core.db.transaction() as db:
                db.execute("UPDATE notifications SET state='delivered',receipt=?,lease_token=NULL,lease_until=NULL,last_error=NULL WHERE id=? AND lease_token=? AND state='sending'", (str(receipt), row["id"], lease))
            self.core.source_health("notify:" + row["channel"], True)
        except Exception as exc:
            # Never log provider exception bodies; they can contain tokens or private mail.
            error = type(exc).__name__
            delay = min(3600, 30 * 2 ** min(row["attempts"], 7))
            with self.core.db.transaction() as db:
                db.execute("UPDATE notifications SET state='failed',last_error=?,due_at=?,lease_token=NULL,lease_until=NULL WHERE id=? AND lease_token=? AND state='sending'", (error, now + delay, row["id"], lease))
            self.core.source_health("notify:" + row["channel"], False, error)
            if row["channel"] == "feishu" and row["attempts"] >= 2 and self.core.settings.notifications.get("email_on_failure", True) and self.core.settings.notifications.get("email_recipients"):
                self.queue("email", {**document, "title": "飞书投递失败 · " + document["title"]}, "fallback:" + row["unique_key"], row["item_id"])
        return row["id"]

    def action(self, notification_id, action, minutes=60, actor="user"):
        states = {"acknowledge": "acknowledged", "complete": "completed", "snooze": "snoozed"}
        if action not in states or not 1 <= minutes <= 10080:
            raise ValueError("Invalid notification action or snooze duration")
        with self.core.db.transaction() as db:
            row = db.execute("SELECT * FROM notifications WHERE id=?", (notification_id,)).fetchone()
            if not row:
                raise KeyError(notification_id)
            if row['item_id'] and action in {'snooze', 'complete'} and not formal(self.core._get(db, row['item_id'])):
                raise Conflict('mail_candidate_requires_review')
            # A user action wins over an in-flight network delivery update.
            db.execute("UPDATE notifications SET state=?,due_at=?,lease_token=NULL,lease_until=NULL WHERE id=?", (states[action], time.time() + minutes * 60, notification_id))
            group = json.loads(row["document"]).get("group_key")
            if group and action in {"acknowledge", "snooze"}:
                db.execute("UPDATE notifications SET state=?,due_at=?,lease_token=NULL,lease_until=NULL WHERE json_extract(document,'$.group_key')=? AND state NOT IN ('completed','superseded')", (states[action], time.time() + minutes * 60, group))
            if row["item_id"] and action == "complete":
                item = self.core._get(db, row["item_id"])
                item.update(status="completed", version=item["version"] + 1, updated_at=utcnow())
                personal_status.record(item, "completed", actor, item["updated_at"])
                self.core._put(db, item)
                db.execute("UPDATE notifications SET state='completed' WHERE item_id=?", (row["item_id"],))
                self.core._enqueue(db, "calendar_push", {"item_id": item["id"], "version": item["version"]}, f"calendar:{item['id']}:{item['version']}")
            self.core.audit(db, actor, "notification." + action, notification_id, {})
        return {"id": notification_id, "state": states[action]}

    def health_alerts(self):
        """Push token trouble once per incident (and once on recovery) instead of leaving it inside health()."""
        settings = self.core.settings
        health = self.core.health()
        channels = ['workbench'] + (['feishu'] if settings.feishu.get('chat_id') else []) + (['email'] if settings.notifications.get('email_recipients') else [])
        for agent in health['consumers']:
            name, open_incident = agent['name'], self.core.db.get_meta('agent-incident:' + agent['name'])
            if agent['state'] in {'stale', 'stuck'}:
                kind = 'agent-' + agent['state']
                incident = f"{kind}:{agent['last_polled_at'] if agent['state'] == 'stale' else agent['cursor']}"
                if agent['state'] == 'stale':
                    document = {'title': f'{name.capitalize()} 已停止读取新邮件', 'body': f"最近一次读取：{agent['last_polled_at']}（超过 {agent['stale_after_minutes']} 分钟）。未读积压 {agent['backlog']} 封。\n请检查 Hermes 是否运行、MCP 网关/Tailscale 是否连通、令牌是否被撤销。", 'kind': 'agent'}
                else:
                    document = {'title': f'{name.capitalize()} 读取了邮件但一直没有确认', 'body': f"积压 {agent['backlog']} 封，最早一封采集于 {agent['oldest_unacked_collected_at']}。\nHermes 可能在反馈给你之前失败了；它会重复读取同一页，直到成功确认。", 'kind': 'agent'}
                for channel in channels:
                    self.queue(channel, document, f'{kind}:{channel}:{name}:{incident}')
                self.core.db.set_meta('agent-incident:' + name, incident)
            elif open_incident and agent['state'] == 'ok':
                for channel in channels:
                    self.queue(channel, {'title': f'{name.capitalize()} 已恢复读取', 'body': f"积压 {agent['backlog']} 封。", 'kind': 'agent'}, f'agent-recovered:{channel}:{name}:{open_incident}')
                self.core.db.set_meta('agent-incident:' + name, None)
        for state in health['authorizations']:
            aid, label = state['account_id'], state.get('email') or state['account_id']
            # Never route a token alert through the very mail account that just lost authorization.
            channels = ['workbench'] + (['feishu'] if settings.feishu.get('chat_id') else [])
            if settings.notifications.get('email_recipients') and settings.notifications.get('google_account') not in {None, aid}:
                channels.append('email')
            open_incident = self.core.db.get_meta('auth-incident:' + aid)
            # Alert on transitions only: core keeps an opened incident in reauthorization_required until a real success.
            if state['state'] == 'reauthorization_required' and not open_incident and state.get('kind') == 'imap':
                document = {'title': f'需要重新设置应用专用密码 · {label}', 'body': f"IMAP 登录失败（{', '.join(state['failing_sources'])}），邮件已停止更新。\n应用专用密码可能已被撤销、Google 账号密码已修改，或尚未设置。\n请在 Google 账号里生成新的应用专用密码，然后在本机运行 imap-password {aid}，再用 imap-test {aid} 检查。", 'kind': 'auth'}
                for channel in channels:
                    self.queue(channel, document, f"auth-required:{channel}:{aid}:{state['incident']}")
                self.core.db.set_meta('auth-incident:' + aid, {'incident': state['incident'], 'opened_at': utcnow(), 'sources': state['failing_sources']})
            elif state['state'] == 'reauthorization_required' and not open_incident:
                document = {'title': f'需要重新授权 · {label}', 'body': f"Google 授权已失效（{', '.join(state['failing_sources'])}），邮件/日历已停止更新。\n请在 Academic OS 设置 → 账号连接中点击“修复授权”。" + ('\n当前 OAuth 应用仍为 Testing 状态，授权约 7 天失效；发布到 In production 后才能长期有效。' if state['publishing'] == 'testing' else ''), 'kind': 'auth'}
                for channel in channels:
                    self.queue(channel, document, f"auth-required:{channel}:{aid}:{state['incident']}")
                self.core.db.set_meta('auth-incident:' + aid, {'incident': state['incident'], 'opened_at': utcnow(), 'sources': state['failing_sources']})
            elif state['state'] != 'reauthorization_required' and open_incident:
                document = {'title': f'授权已恢复 · {label}', 'body': '邮件采集已恢复。' if state.get('kind') == 'imap' else '邮件/日历采集已恢复。', 'kind': 'auth'}
                incident = open_incident.get('incident') if isinstance(open_incident, dict) else open_incident
                for channel in channels:
                    self.queue(channel, document, f'auth-recovered:{channel}:{aid}:{incident}')
                self.core.db.set_meta('auth-incident:' + aid, None)
            if state['state'] == 'expiring':
                document = {'title': f'Google 授权即将到期 · {label}', 'body': f"OAuth 应用为 Testing 状态，授权约 7 天失效，预计 {state['expires_estimate']} 到期。\n请提前在设置中“修复授权”，或将应用发布到 In production。", 'kind': 'auth'}
                for channel in channels:
                    self.queue(channel, document, f"auth-expiring:{channel}:{aid}:{state['authorized_at']}")
        self.moodle_alert(health['sources'])

    def moodle_alert(self, sources):
        """Push a Moodle that has not been read for a while: once per outage, once on recovery.

        A Moodle that cannot be read must never look like a week with no homework.
        """
        settings = self.core.settings
        row = next((s for s in sources if s['id'] == 'moodle'), None)
        open_incident = self.core.db.get_meta('source-incident:moodle')
        channels = ['workbench'] + (['feishu'] if settings.feishu.get('chat_id') else []) + (['email'] if settings.notifications.get('email_recipients') else [])
        if not settings.moodle.get('enabled') or not row:
            if open_incident:
                self.core.db.set_meta('source-incident:moodle', None)
            return
        last = row.get('last_success')
        # Time switched off is not an outage: a failed read from before this start (the PC off overnight) waits for a
        # read of this run, so a first read that works is not pushed as "failing" and then "recovered".
        seen = datetime.fromisoformat(row['last_attempt']) >= self.started
        failing = seen and row['status'] == 'error' and (not last or (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() >= MOODLE_ALERT_AFTER_SECONDS)
        if failing and not open_incident:
            incident = last or 'never'
            reason = MOODLE_REASONS.get(row.get('error') or '', row.get('error') or '未知')
            if last:
                when = datetime.fromisoformat(last).astimezone(ZoneInfo(settings.timezone)).strftime('%m-%d %H:%M')
                body = f"最近一次读到 Moodle 是 {when}（原因：{reason}）。这之后的新作业和改期都看不到，提醒只能按旧数据发，列表空着不代表没有作业。"
            else:
                body = f"Moodle 从未读取成功（原因：{reason}）。在它读通之前，列表空着不代表没有作业。"
            document = {'title': '读不到学校 Moodle', 'body': body + '\n请到工作台“账号与同步”看出错原因；令牌失效就重新连接 Moodle。', 'kind': 'source'}
            for channel in channels:
                self.queue(channel, document, f'source-failing:{channel}:moodle:{incident}')
            self.core.db.set_meta('source-incident:moodle', incident)
        elif open_incident and last and (open_incident == 'never' or datetime.fromisoformat(last) > datetime.fromisoformat(open_incident)):
            # Read again since the outage began, also when the read is partial (status stays 'error' then).
            for channel in channels:
                self.queue(channel, {'title': 'Moodle 已恢复读取', 'body': '学校作业和截止已重新同步。', 'kind': 'source'}, f'source-recovered:{channel}:moodle:{open_incident}')
            self.core.db.set_meta('source-incident:moodle', None)

    def generate(self, now=None):
        now = now or datetime.now(timezone.utc)
        tz = ZoneInfo(self.core.settings.timezone)
        count = 0
        for item in self.core.list_items():
            if not formal(item) or stopped(item):
                continue
            assumed = None if item["source_due_at"] else date_only_due(item, tz)
            if not item["source_due_at"] and not assumed:
                continue
            due = assumed or datetime.fromisoformat(item["source_due_at"])
            level = level_for(due, now, tz)
            if not level:
                continue
            hours = (due - now).total_seconds() / 3600
            revision = item.get("deadline_revision", 1)
            mail_revision = review_revision(item)
            suffix = f':mail:{mail_revision}' if mail_revision else ''
            basis = item["source_due_at"] or "date-only:" + assumed.isoformat()
            key = hashlib.sha256(f"{item['id']}:{basis}:{revision}:{level}{suffix}".encode()).hexdigest()
            count += 1
            channels = ["workbench"] + (["feishu"] if self.core.settings.feishu.get("chat_id") else []) \
                + (["email"] if hours <= 24 and self.core.settings.notifications.get("email_recipients") else [])
            with self.core.db.connect() as db:
                known = {r[0] for r in db.execute("SELECT unique_key FROM notifications WHERE unique_key IN (%s)" % ",".join("?" * len(channels)),
                                                  [c + ":" + key for c in channels])}
            channels = [c for c in channels if c + ":" + key not in known]
            if not channels:
                continue  # this tier is already queued on every channel; queue() would return the existing ids
            # source_due_at stays the item's own value (None for a date-only mail), so queue and dispatch still
            # supersede this reminder once the owner adds a time.
            document = {"title": "学业提醒 · " + item["title"], "body": reminder_body(item, hours, moodle_context(self.core, item["id"]), assumed), "level": level, "group_key": key, "source_due_at": item["source_due_at"], "deadline_revision": revision}
            document['mail_review_revision'] = mail_revision
            for channel in channels:
                self.queue(channel, document, channel + ":" + key, item["id"])
        return {"considered": count}
