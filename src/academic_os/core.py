from __future__ import annotations

import hashlib
import json
import re
import time
import threading
import uuid
from datetime import datetime, timedelta, timezone

from .db import dumps
from . import history, personal_status
from .mail_triage import IGNORE_REASONS, annotate, edited_fields, formal, invalidate_pending_due, linked_items, migrate, pure_mail, review_state


class Conflict(ValueError):
    pass


# Source error codes that mean the owner must act (re-run OAuth, or set a new IMAP app password).
REAUTHORIZATION_CODES = {'google_reauthorization_required', 'imap_reauthorization_required'}


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def moment(value):
    """Tolerant ISO parse for health/alert paths: naive means UTC, anything unparsable is None (never raises)."""
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def clean_blocks(blocks):
    """Study blocks of one item: 2–20 positive, ordered, non-overlapping intervals."""
    if not isinstance(blocks, list) or not 2 <= len(blocks) <= 20:
        raise ValueError("blocks must list 2–20 study blocks")
    clean = []
    for block in blocks:
        if not isinstance(block, dict) or set(block) != {"start", "end"}:
            raise ValueError("Each study block requires start and end")
        start, end = iso(block["start"]), iso(block["end"])
        if not start or not end or end <= start:
            raise ValueError("A positive, timezone-aware study block is required")
        if clean and start < clean[-1]["end"]:
            raise ValueError("Study blocks must be ordered and must not overlap")
        clean.append({"start": start, "end": end})
    return clean


def iso(value):
    if not value:
        return None
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Datetime must include a timezone")
    return dt.astimezone(timezone.utc).isoformat() if dt.year < 2090 else None


def identifier(prefix):
    return prefix + "_" + uuid.uuid4().hex


def canonical(text):
    return re.sub(r"\W+", "", text.casefold())


class Core:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings
        self.plan_lock = threading.Lock()
        self.configuration_lock = threading.RLock()
        from .classification import migrate as migrate_classification
        migrate_classification(self)
        with self.db.transaction() as connection:
            for row in connection.execute("SELECT document FROM items WHERE json_extract(document,'$.dedup_key') IS NULL AND json_extract(document,'$.course') != ''").fetchall():
                self._put(connection, json.loads(row[0]))
        migrate(self)
        personal_status.migrate(self)

    @staticmethod
    def audit(db, actor, action, entity_id, detail):
        db.execute("INSERT INTO audit(actor,action,entity_id,document,created_at) VALUES(?,?,?,?,?)", (actor, action, entity_id, dumps(detail), utcnow()))

    @staticmethod
    def _get(db, item_id):
        row = db.execute("SELECT document FROM items WHERE id=?", (item_id,)).fetchone()
        if not row:
            raise KeyError(item_id)
        item = json.loads(row[0])
        from .tags import item_tags
        item['tags'] = item_tags(db, item_id)
        return item

    @staticmethod
    def _put(db, item):
        from .classification import apply
        apply(item, db)
        item["dedup_key"] = canonical(item["course"]) + ":" + canonical(item["title"]) if item.get("course") else None
        document = {k: v for k, v in item.items() if k != 'tags'}
        db.execute("INSERT INTO items VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET document=excluded.document,version=excluded.version,updated_at=excluded.updated_at", (item["id"], dumps(document), item["version"], item["updated_at"]))
        from .tags import item_tags
        item['tags'] = item_tags(db, item['id'])

    def _new_item(self, data):
        title = str(data.get("title", "")).strip()
        if not title or len(title) > 500:
            raise ValueError("Title must contain 1–500 characters")
        estimate = data.get("estimate_minutes")
        if estimate is not None and (not isinstance(estimate, int) or not 1 <= estimate <= 10080):
            raise ValueError("Estimate must be 1–10080 minutes")
        priority = data.get("priority", 2)
        if not isinstance(priority, int) or not 0 <= priority <= 5:
            raise ValueError("Priority must be 0–5")
        due = iso(data.get("source_due_at") or data.get("due_at"))
        if data.get("review_state", "ready") not in {"ready", "needs_date", "needs_analysis", "conflict"}:
            raise ValueError("Invalid review_state")
        return {"id": identifier("item"), "title": title, "course": str(data.get("course", "")),
                "kind": data.get("kind", "task"), "status": data.get("status", "pending"), "personal_status": None,
                "source_due_at": due, "deadline_revision": 1, "scheduled_start": None, "scheduled_end": None,
                "estimate_minutes": estimate, "priority": priority, "weight_pct": data.get("weight_pct"),
                "review_state": data.get("review_state", "ready" if due else "needs_date"),
                "evidence": [], "calendar_deleted": False, "version": 1, "created_at": utcnow(), "updated_at": utcnow()}

    def create_item(self, data, actor="user", key=None):
        item = self._new_item(data)
        item['manual_origin'] = True
        if 'status' in data:
            personal_status.record(item, item['status'], actor, utcnow())
        with self.db.transaction() as db:
            if key:
                fp, replay = self._operation(db, "create:" + key, data)
                if replay:
                    return replay
            self._put(db, item)
            self.audit(db, actor, "item.create", item["id"], {"version": 1})
            if key:
                db.execute("INSERT INTO operations VALUES(?,?,?)", ("create:" + key, fp, dumps(item)))
        return item

    def get_item(self, item_id):
        with self.db.connect() as db:
            return self._get(db, item_id)

    def list_items(self, view='all'):
        if view not in {'all', 'formal', 'mail_pending', 'mail_ignored'}:
            raise ValueError('Unknown item view')
        with self.db.connect() as db:
            items = [json.loads(r[0]) for r in db.execute("SELECT document FROM items ORDER BY updated_at DESC")]
            from .tags import attach_tags
            attach_tags(db, items)
            items = [item for item in items if view == 'all' or view == 'formal' and formal(item)
                     or view == 'mail_pending' and review_state(item) == 'pending'
                     or view == 'mail_ignored' and review_state(item) == 'ignored']
            if view in {'mail_pending', 'mail_ignored'}:
                from .mail_reason import attach
                attach(db, items, self.settings.timezone)
        return items

    def review_mail_item(self, item_id, action, expected_version, key, changes=None, actor='user', reason=None):
        changes = changes or {}
        if action not in {'confirm', 'ignore', 'restore'} or not key or len(key) > 200:
            raise ValueError('Invalid mail review action or idempotency key')
        if set(changes) - {'title', 'course', 'source_due_at', 'estimate_minutes', 'priority'} or action != 'confirm' and changes:
            raise ValueError('Invalid mail review changes')
        if 'course' in changes and (not isinstance(changes['course'], str) or len(changes['course'].strip()) > 200):
            raise ValueError('Course must be text of at most 200 characters')
        if reason is not None and (action != 'ignore' or reason not in IGNORE_REASONS):
            raise ValueError('An ignore reason is one of: ' + ', '.join(sorted(IGNORE_REASONS)))
        with self.db.transaction() as db:
            payload = {'item_id': item_id, 'action': action, 'expected_version': expected_version, 'changes': changes}
            if reason is not None:
                payload['reason'] = reason
            fp, replay = self._operation(db, 'mail-review:' + key, payload)
            if replay is not None:
                return replay
            item = self._get(db, item_id)
            if item['version'] != expected_version:
                raise Conflict('item_version_changed')
            state = review_state(item)
            if not pure_mail(item) or state != ('ignored' if action == 'restore' else 'pending'):
                raise Conflict('mail_review_state_changed')
            edited = []
            if action == 'confirm':
                if db.execute("SELECT 1 FROM conflicts WHERE item_id=? AND state='open'", (item_id,)).fetchone():
                    raise Conflict('resolve_conflict_first')
                old_due = item['source_due_at']
                before = {field: item.get(field) for field in changes}
                if 'course' in changes:
                    changes = {**changes, 'course': changes['course'].strip()}
                item.update(changes)
                self._new_item(item)
                item['source_due_at'] = iso(item['source_due_at'])
                if item['source_due_at'] != old_due:
                    item['deadline_revision'] = item.get('deadline_revision', 1) + 1
                item['review_state'] = 'ready' if item['source_due_at'] else 'needs_date'
                edited = edited_fields(before, item)
            outcome = {'state': {'confirm': 'confirmed', 'ignore': 'ignored', 'restore': 'pending'}[action],
                       'revision': item.get('mail_review', {}).get('revision', 0) + 1,
                       'reviewed_by': actor, 'reviewed_at': utcnow()}
            # Corrections are recorded by field name only: the edited text stays on the item, not in the audit.
            detail = {}
            if action == 'confirm' and edited:
                detail['fields'] = outcome['edited_fields'] = edited
            if reason is not None:
                detail['reason'] = outcome['ignore_reason'] = reason
            item['mail_review'] = outcome
            item.update(version=item['version'] + 1, updated_at=utcnow())
            self._put(db, item)
            invalidate_pending_due(db, item_id)
            self.audit(db, actor, 'mail.confirm_edited' if detail.get('fields') else 'mail.' + action, item_id,
                       {'version': item['version'], **detail})
            db.execute('INSERT INTO operations VALUES(?,?,?)', ('mail-review:' + key, fp, dumps(item)))
            return item

    def update_item(self, item_id, changes, expected_version, actor="user", request_key=None,
                    authorize_reopen=None):
        allowed = {"title", "estimate_minutes", "priority", "status", "review_state", "source_due_at"}
        if set(changes) - allowed:
            raise ValueError("Unsupported item fields; use a plan draft to change schedule")
        if request_key is not None and (not isinstance(request_key, str) or not 1 <= len(request_key) <= 200):
            raise ValueError("Invalid idempotency key")
        with self.db.transaction() as db:
            if request_key is not None:
                operation = 'item-update:' + request_key
                fp, replay = self._operation(db, operation, {'item_id': item_id, 'changes': changes,
                                                            'expected_version': expected_version})
                if replay is not None:
                    return replay
            item = self._get(db, item_id)
            if item["version"] != expected_version:
                raise Conflict("item_version_changed")
            # The permission decision must use the same locked state as the write.
            if authorize_reopen is not None and "status" in changes and item["status"] in {"completed", "submitted", "cancelled"}:
                authorize_reopen()
            old_due, old_title = item["source_due_at"], item["title"]
            if "review_state" in changes and changes["review_state"] != "conflict" and db.execute("SELECT 1 FROM conflicts WHERE item_id=? AND state='open'", (item_id,)).fetchone():
                raise Conflict("resolve_conflict_first")
            item.update(changes)
            self._new_item(item)  # Validate editable fields.
            if "source_due_at" in changes:
                item["source_due_at"] = iso(changes["source_due_at"])
            # The edit form sends every field on each save: only a value the owner actually changed is the owner's.
            changed = {"title": "title" in changes and str(item["title"]).strip() != str(old_title).strip(),
                       "source_due_at": "source_due_at" in changes and item["source_due_at"] != old_due}
            owned = {field: item[field] for field, differs in changed.items() if differs}
            if owned:  # sync never overwrites these again; a later school change opens a conflict instead
                item["owner_set"] = {**(item.get("owner_set") or {}), **owned}
            if item["status"] not in {"pending", "in_progress", "submitted", "completed", "cancelled", "unknown"}:
                raise ValueError("Invalid status")
            if "status" in changes:
                personal_status.record(item, item["status"], actor, utcnow())
            item.update(version=item["version"] + 1, updated_at=utcnow())
            self._put(db, item)
            if old_due != item["source_due_at"]:
                item["deadline_revision"] = item.get("deadline_revision", 1) + 1
                self._invalidate_notices(db, item_id)
                self._put(db, item)
            self.audit(db, actor, "item.update", item_id, {"fields": sorted(changes), "version": item["version"]})
            if item.get("scheduled_start") or item["status"] in {"completed", "submitted", "cancelled"}:
                self._enqueue(db, "calendar_push", {"item_id": item_id, "version": item["version"]}, f"calendar:{item_id}:{item['version']}")
            if item["status"] in {"completed", "submitted", "cancelled"}:
                db.execute("UPDATE notifications SET state='completed' WHERE item_id=? AND state IN ('queued','failed','snoozed')", (item_id,))
            if request_key is not None:
                db.execute("INSERT INTO operations VALUES(?,?,?)", (operation, fp, dumps(item)))
        return item

    @staticmethod
    def _invalidate_notices(db, item_id):
        db.execute("UPDATE notifications SET state='superseded',lease_token=NULL,lease_until=NULL WHERE item_id=? AND state IN ('queued','failed','snoozed','sending','preview')", (item_id,))

    def ingest(self, source, records, healthy=True):
        """Merge source records into items. ``healthy=False`` when the caller knows the read itself failed: the
        source then keeps its last real success instead of looking freshly synced."""
        out = []
        with self.db.transaction() as db:
            for record in records:
                sid = str(record["source_id"])
                normalized = {k: record[k] for k in ("title", "course", "course_id", "course_site", "kind", "due_at", "submission_status", "url", "weight_pct", "estimate_minutes", "review_state", "evidence_text") if k in record}
                if "due_at" in normalized:
                    normalized["due_at"] = iso(normalized["due_at"])
                if "title" in normalized:  # one odd subject must not stop every record after it
                    title = str(normalized["title"] or "").strip()
                    if not title:
                        normalized["title"] = "(无标题)"
                    elif len(title) > 500:
                        normalized["title"] = title[:499] + "…"
                previous = db.execute("SELECT * FROM source_records WHERE source=? AND source_id=?", (source, sid)).fetchone()
                legacy = [str(value) for value in record.get("legacy_source_ids", []) if str(value) != sid]
                if legacy:
                    previous = self._adopt_legacy_identity(db, source, sid, previous, legacy) or previous
                if previous and previous["document"] == dumps(normalized):
                    unchanged = self._get(db, previous['item_id'])
                    personal_status.initialize(unchanged)
                    annotate(db, unchanged)
                    self._put(db, unchanged)
                    out.append(unchanged)
                    continue
                item = self._get(db, previous["item_id"]) if previous else None
                if item is None and normalized.get("course"):
                    # A title is not an identity for two activities from the same
                    # source. Only preserve an unambiguous cross-source match.
                    candidates = db.execute(
                        "SELECT document FROM items i WHERE json_extract(document,'$.dedup_key')=? "
                        "AND NOT EXISTS (SELECT 1 FROM source_records s WHERE s.item_id=i.id AND s.source=?)",
                        (canonical(normalized["course"]) + ":" + canonical(normalized["title"]), source),
                    ).fetchall()
                    item = json.loads(candidates[0][0]) if len(candidates) == 1 else None
                new = item is None
                if new:
                    item = self._new_item(normalized)
                elif not item.get('evidence'):
                    item['manual_origin'] = True
                old_due = item["source_due_at"]
                if not new:
                    personal_status.initialize(item)
                old_status = item["status"]
                protected = source.startswith('gmail:') and item.get('mail_review', {}).get('state') == 'confirmed'
                owner = item.get("owner_set") or {}
                if previous:
                    for field in ("title", "course", "kind", "weight_pct"):
                        if field in normalized and not (protected and field in {'title', 'course'}) and field not in owner:
                            item[field] = normalized[field]
                due = normalized.get("due_at")
                existing_evidence = [e for e in item["evidence"] if not (e["source"] == source and e["source_id"] == sid)]
                school_before = json.loads(previous["document"]).get("due_at") if previous else None
                open_date = not new and db.execute("SELECT 1 FROM conflicts WHERE item_id=? AND kind='source_date' AND state='open'",
                                                   (item["id"],)).fetchone()
                if not new and "due_at" in normalized and due != item["source_due_at"]:
                    if "source_due_at" in owner:
                        # The owner's date stands; only a real change at the school is worth asking about.
                        if due and due != school_before:
                            self._conflict(db, 'source_date', item['id'], {'current': item['source_due_at'], 'incoming': due, 'source': source, 'source_id': sid})
                            item['review_state'] = 'conflict'
                    elif protected or (open_date and due):
                        # An open question is answered by the owner, not by the next sync.
                        self._conflict(db, 'source_date', item['id'], {'current': item['source_due_at'], 'incoming': due, 'source': source, 'source_id': sid})
                        item['review_state'] = 'conflict'
                    elif open_date:
                        pass
                    elif previous and len(existing_evidence) == 0:
                        item["source_due_at"] = due
                    elif due and item["source_due_at"]:
                        self._conflict(db, "source_date", item["id"], {"current": item["source_due_at"], "incoming": due, "source": source, "source_id": sid})
                        item["review_state"] = "conflict"
                    elif due:
                        item["source_due_at"] = due
                evidence = {"source": source, "source_id": sid, **normalized, "observed_at": utcnow()}
                item["evidence"] = existing_evidence + [evidence]
                status = normalized.get("submission_status")
                # A failed observation is not evidence that submitted work reopened.
                # Keep the unknown observation in evidence, not as a destructive status update.
                personal_status.observe(item, status, new=new)
                if item["review_state"] != "conflict" and not protected:
                    item["review_state"] = normalized.get("review_state") or ("ready" if item["source_due_at"] else "needs_date")
                annotate(db, item)
                item.update(version=item["version"] if new else item["version"] + 1, updated_at=utcnow())
                self._put(db, item)
                if old_due != item["source_due_at"]:
                    item["deadline_revision"] = item.get("deadline_revision", 1) + 1
                    self._invalidate_notices(db, item["id"])
                    self._put(db, item)
                if item["status"] in {"submitted", "completed", "cancelled"}:
                    db.execute("UPDATE notifications SET state='completed',lease_token=NULL,lease_until=NULL WHERE item_id=? AND state IN ('queued','failed','snoozed','sending','preview')", (item["id"],))
                if not new and item.get("scheduled_start") and (old_due != item["source_due_at"] or old_status != item["status"] or previous):
                    self._enqueue(db, "calendar_push", {"item_id": item["id"], "version": item["version"]}, f"calendar:{item['id']}:{item['version']}")
                db.execute("INSERT OR REPLACE INTO source_records VALUES(?,?,?,?)", (source, sid, item["id"], dumps(normalized)))
                self.audit(db, "source:" + source, "item.ingest", item["id"], {"source_id": sid, "version": item["version"]})
                out.append(item)
        if healthy:
            self.source_health(source, True, detail={"records": len(records)})
        return out

    def _adopt_legacy_identity(self, db, source, sid, previous, legacy):
        """#2: the same activity was stored under an old source ID. Keep that item (it carries the deadline,
        schedule and history) under the new ID. A second item already on the new ID is retired only when the
        owner never touched it; otherwise both stay and the conflict is audited."""
        marks = ",".join("?" * len(legacy))
        old = db.execute(f"SELECT * FROM source_records WHERE source=? AND source_id IN ({marks}) ORDER BY source_id LIMIT 1", (source, *legacy)).fetchone()
        if old is None:
            return None
        if previous and previous["item_id"] == old["item_id"]:
            db.execute(f"DELETE FROM source_records WHERE source=? AND source_id IN ({marks})", (source, *legacy))
            return previous
        if previous:
            duplicate = self._get(db, previous["item_id"])
            untouched = duplicate and not duplicate.get("personal_status") and not duplicate.get("scheduled_start") \
                and duplicate["status"] not in {"completed", "submitted", "cancelled"}
            if not untouched:
                self.audit(db, "source:" + source, "item.identity_conflict", previous["item_id"], {"source_id": sid, "legacy_item": old["item_id"]})
                return previous
            duplicate.update(status="cancelled", superseded_by=old["item_id"], version=duplicate["version"] + 1, updated_at=utcnow())
            self._put(db, duplicate)
            db.execute("UPDATE notifications SET state='completed',lease_token=NULL,lease_until=NULL WHERE item_id=? AND state IN ('queued','failed','snoozed','sending','preview')", (duplicate["id"],))
            self.audit(db, "source:" + source, "item.superseded", duplicate["id"], {"by": old["item_id"], "source_id": sid})
        db.execute(f"DELETE FROM source_records WHERE source=? AND source_id IN (?,{marks})", (source, sid, *legacy))
        db.execute("INSERT INTO source_records VALUES(?,?,?,?)", (source, sid, old["item_id"], old["document"]))
        self.audit(db, "source:" + source, "item.identity_merge", old["item_id"], {"source_id": sid, "legacy": legacy})
        return db.execute("SELECT * FROM source_records WHERE source=? AND source_id=?", (source, sid)).fetchone()

    def source_health(self, source, ok, error=None, detail=None):
        now = utcnow()
        with self.db.transaction() as db:
            old = db.execute("SELECT last_success FROM sources WHERE id=?", (source,)).fetchone()
            db.execute("INSERT OR REPLACE INTO sources VALUES(?,?,?,?,?,?)", (source, "ok" if ok else "error", now if ok else (old[0] if old else None), now, error, dumps(detail or {})))
            history.record_source_run(db, source, ok)

    def health(self):
        with self.db.connect() as db:
            sources = [dict(r) for r in db.execute("SELECT * FROM sources ORDER BY id")]
        for source in sources:
            last = source.get("last_success")
            source["stale"] = not last or (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() > max(900, self.settings.sync_interval_seconds * 3)
        heartbeat = self.db.get_meta("heartbeat")
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(heartbeat)).total_seconds() if heartbeat else None
        return {"mode": self.settings.mode, "model_enabled": False, "heartbeat": heartbeat,
                "worker_online": age is not None and age < 90, "sources": sources,
                "authorizations": self.authorizations(sources),
                "consumers": self.consumers(), "latency": self.pipeline_latency(),
                "updated_at": utcnow(), "data_stale": age is None or age >= 90}

    def consumers(self):
        """Mail-feed consumers (Hermes): heartbeat, backlog and ok / never / stale / stuck."""
        now, limit = datetime.now(timezone.utc), self.settings.agent_stale_minutes * 60
        with self.db.connect() as db:
            cursors = dict(db.execute('SELECT name,cursor FROM mail_consumers').fetchall())
            meta = {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM meta WHERE key LIKE 'consumer-%'")}
            seen = {k[len('consumer-seen:'):] for k in meta if k.startswith('consumer-seen:')}
            names = sorted(set(cursors) | seen | ({'hermes'} if self.settings.agent_gateway_port else set()))
            out = []
            for name in names:
                cursor = cursors.get(name, 0)
                backlog, oldest = db.execute('SELECT COUNT(*),MIN(collected_at) FROM mail_feed WHERE sequence>?', (cursor,)).fetchone()
                out.append({'name': name, 'cursor': cursor, 'backlog': backlog, 'oldest_unacked_collected_at': oldest})
        def older(value):
            value = moment(value)
            return bool(value) and (now - value).total_seconds() > 2 * limit
        for entry in out:
            polled, acked = meta.get('consumer-seen:' + entry['name']), meta.get('consumer-ack:' + entry['name'])
            online = meta.get('consumer-online-since:' + entry['name'])
            if not moment(polled):
                state = 'never'
            elif (now - moment(polled)).total_seconds() > limit:
                state = 'stale'
            elif older(entry['oldest_unacked_collected_at']) and older(online) and (not acked or older(acked)):
                # Polling continuously for a long time without acknowledging; a reconnect or a draining backlog is not stuck.
                state = 'stuck'
            else:
                state = 'ok'
            entry.update(last_polled_at=polled, last_ack_at=acked, state=state, stale_after_minutes=self.settings.agent_stale_minutes)
        return out

    def pipeline_latency(self, window_hours=168):
        """p50/p95 seconds for received→collected and collected→consumed, over recently received mail only."""
        # health() runs on every feed/digest/board refresh; these aggregates move slowly (acks invalidate).
        cached = getattr(self, '_latency_cache', None)
        if cached and time.monotonic() - cached[0] < 60:
            return cached[1]
        value = self._pipeline_latency(window_hours)
        self._latency_cache = (time.monotonic(), value)
        return value

    def _pipeline_latency(self, window_hours):
        start = datetime.now(timezone.utc) - timedelta(hours=window_hours)
        def stats(values):
            values = sorted(values)
            def rank(p):  # nearest-rank percentile
                return values[max(0, -(-len(values) * p // 100) - 1)]
            return {'count': len(values), 'p50_seconds': round(rank(50), 1) if values else None, 'p95_seconds': round(rank(95), 1) if values else None}
        collection, consumption = [], {}
        with self.db.connect() as db:
            rows = db.execute('SELECT f.sequence,f.collected_at,m.received_at FROM mail_feed f JOIN mail m ON m.id=f.mail_key ORDER BY f.sequence DESC LIMIT 1000').fetchall()
            acks = db.execute('SELECT a.consumer,a.consumed_at,f.collected_at FROM mail_feed_acks a JOIN mail_feed f ON f.sequence=a.sequence ORDER BY a.sequence DESC LIMIT 5000').fetchall()
        for _, collected, received in rows:
            collected, received = moment(collected), moment(received)
            if collected and received and received >= start:
                collection.append(max(0.0, (collected - received).total_seconds()))
        for name, consumed, collected in acks:
            consumed, collected = moment(consumed), moment(collected)
            if consumed and collected and collected >= start:
                consumption.setdefault(name, []).append(max(0.0, (consumed - collected).total_seconds()))
        return {'window_hours': window_hours, 'collection': stats(collection),
                'consumption': {name: stats(values) for name, values in sorted(consumption.items())},
                'collection_interval_seconds': self.settings.sync_interval_seconds}

    def authorizations(self, sources):
        """Per Google account: ok / expiring / reauthorization_required / unknown_age, with the Testing-mode 7-day estimate.

        An alerted incident (meta auth-incident:<id>) stays open until a source of that account succeeds after it
        opened, so an intervening network error cannot masquerade as recovery."""
        testing = self.settings.google_oauth_publishing == 'testing'
        with self.db.connect() as db:
            incidents = {k[len('auth-incident:'):]: json.loads(v) for k, v in db.execute("SELECT key,value FROM meta WHERE key LIKE 'auth-incident:%'")}
        # Only currently configured sources: rows of a deselected calendar or disabled Gmail are never pruned.
        accounts = [('google', account, {'google:' + account['id']} | ({'gmail:' + account['id']} if account.get('gmail', True) else set()) | {
                        f"calendar:google:{account['id']}:{c['id']}" for c in account.get('calendars', []) if c.get('read', True) or c.get('write')})
                    for account in self.settings.google_accounts]
        # IMAP (app password) accounts report under gmail:<id> too; they have no OAuth age to track.
        accounts += [('imap', account, {'gmail:' + account['id']}) for account in self.settings.imap_accounts]
        out = []
        for kind, account, configured in accounts:
            aid = account['id']
            mine = [s for s in sources if s['id'] in configured]
            failing = [s for s in mine if s['status'] == 'error' and s.get('error') in REAUTHORIZATION_CODES]
            opened = incidents.get(aid) if isinstance(incidents.get(aid), dict) else None
            last_ok = max((t for t in (moment(s.get('last_success')) for s in mine if s['status'] == 'ok') if t), default=None)
            still_open = opened and not (last_ok and moment(opened.get('opened_at')) and last_ok > moment(opened['opened_at']))
            authorized = moment(account.get('authorized_at')) if kind == 'google' else None
            expires = authorized + timedelta(days=7) if testing and authorized else None
            if failing or still_open:
                state = 'reauthorization_required'
            elif kind == 'imap' or not testing:
                state = 'ok'
            elif not authorized:
                state = 'unknown_age'
            else:
                state = 'expiring' if datetime.now(timezone.utc) >= expires - timedelta(days=2) else 'ok'
            incident = opened['incident'] if opened else (min((s.get('last_success') or 'never') for s in failing) if failing else None)
            out.append({'account_id': aid, 'kind': kind, 'email': account.get('email' if kind == 'google' else 'username'), 'state': state,
                        'publishing': self.settings.google_oauth_publishing if kind == 'google' else None,
                        'authorized_at': authorized.isoformat() if authorized else None, 'expires_estimate': expires.isoformat() if expires else None,
                        'failing_sources': sorted(s['id'] for s in failing) or (opened or {}).get('sources', []), 'incident': incident})
        return out

    def resolve_conflict(self, conflict_id, choice, expected_version, actor="user"):
        if choice not in {"local", "remote"}:
            raise ValueError("choice must be local or remote")
        from .calendars import event_hash, event_time
        with self.db.transaction() as db:
            row = db.execute("SELECT * FROM conflicts WHERE id=?", (conflict_id,)).fetchone()
            if not row:
                raise KeyError(conflict_id)
            item = self._get(db, row["item_id"])
            if row["state"] != "open" or item["version"] != expected_version:
                raise Conflict("conflict_or_item_version_changed")
            detail = json.loads(row["document"])
            old_due = item["source_due_at"]
            if row["kind"] == "source_date":
                owner = dict(item.get("owner_set") or {})
                if choice == "remote":  # the school's date from now on
                    item["source_due_at"] = iso(detail["incoming"])
                    owner.pop("source_due_at", None)
                else:  # keeping my date is a decision the next sync must respect
                    owner["source_due_at"] = item["source_due_at"]
                item["owner_set"] = owner
            elif row["kind"] in {"calendar_edit", "calendar_write"}:
                event = detail.get("remote")
                if not event:
                    cached = db.execute("SELECT document FROM calendar_events WHERE provider=? AND calendar_id=? AND event_id=?", (detail["provider"], detail["calendar_id"], detail["event_id"])).fetchone()
                    event = json.loads(cached[0]) if cached else None
                if not event:
                    raise Conflict("refresh_calendar_before_resolving")
                if row["kind"] == "calendar_write" and detail.get("status") == 412 and not detail.get("remote"):
                    # The current cache must be newer than the failed conditional request.
                    if event.get("etag") == detail.get("observed_etag"):
                        raise Conflict("refresh_calendar_before_resolving")
                if choice == "remote":
                    if event.get("status") == "cancelled":
                        item.update(calendar_deleted=True, scheduled_start=None, scheduled_end=None)
                    else:
                        a, b = event_time(event.get("start", {}), self.settings.timezone), event_time(event.get("end", {}), self.settings.timezone)
                        if not a or not b:
                            raise ValueError("Remote event has no valid schedule")
                        item.update(scheduled_start=a.isoformat(), scheduled_end=b.isoformat(), title=event.get("summary", item["title"]))
                elif event.get("status") == "cancelled":
                    # Recreating a deleted event requires a new, explicitly confirmed draft.
                    item.update(calendar_deleted=True, scheduled_start=None, scheduled_end=None)
                db.execute("UPDATE calendar_mappings SET document=? WHERE provider=? AND calendar_id=? AND event_id=?", (dumps({"etag": event.get("etag"), "hash": event_hash(event), "deleted": event.get("status") == "cancelled"}), detail["provider"], detail["calendar_id"], detail["event_id"]))
                db.execute("UPDATE jobs SET status='superseded' WHERE kind='calendar_push' AND json_extract(payload,'$.item_id')=? AND status IN ('queued','failed','preview')", (item["id"],))
            else:
                raise ValueError("Unsupported conflict kind")
            item.update(version=item["version"] + 1, updated_at=utcnow())
            db.execute("UPDATE conflicts SET state='resolved' WHERE id=?", (conflict_id,))
            remaining = db.execute("SELECT 1 FROM conflicts WHERE item_id=? AND state='open'", (item["id"],)).fetchone()
            item["review_state"] = "conflict" if remaining else ("ready" if item["source_due_at"] else "needs_date")
            self._put(db, item)
            if old_due != item["source_due_at"]:
                item["deadline_revision"] = item.get("deadline_revision", 1) + 1
                self._invalidate_notices(db, item["id"])
                self._put(db, item)
                if item.get("scheduled_start"):
                    self._enqueue(db, "calendar_push", {"item_id": item["id"], "version": item["version"]}, f"calendar:{item['id']}:{item['version']}")
            if choice == "local" and row["kind"] != "source_date" and not item["calendar_deleted"]:
                self._enqueue(db, "calendar_push", {"item_id": item["id"], "version": item["version"]}, f"calendar:{item['id']}:{item['version']}")
            self.audit(db, actor, "conflict.resolve", conflict_id, {"choice": choice, "version": item["version"]})
            return item

    def _conflict(self, db, kind, item_id, detail):
        # One open conflict per exact fact; subsequent polls do not flood the inbox.
        encoded = dumps(detail)
        row = db.execute("SELECT id FROM conflicts WHERE kind=? AND item_id=? AND document=? AND state='open'", (kind, item_id, encoded)).fetchone()
        if row:
            return row[0]
        cid = identifier("conflict")
        db.execute("INSERT INTO conflicts(id,kind,item_id,document,created_at) VALUES(?,?,?,?,?)", (cid, kind, item_id, encoded, utcnow()))
        return cid

    def list_conflicts(self):
        with self.db.connect() as db:
            return [{**dict(r), "document": json.loads(r["document"])} for r in db.execute("SELECT * FROM conflicts WHERE state='open' ORDER BY created_at DESC")]

    @staticmethod
    def _operation(db, key, payload):
        fingerprint = hashlib.sha256(dumps(payload).encode()).hexdigest()
        row = db.execute("SELECT * FROM operations WHERE key=?", (key,)).fetchone()
        if row and row["fingerprint"] != fingerprint:
            raise Conflict("idempotency_key_payload_mismatch")
        return fingerprint, json.loads(row["result"]) if row else None

    def create_draft(self, changes, key, actor="user", metadata=None):
        if not key or not changes or len(changes) > 500:
            raise ValueError("A key and 1–500 changes are required")
        clean = []
        seen = set()
        for change in changes:
            if not isinstance(change, dict) or not {"item_id", "expected_version", "start", "end"} <= set(change) <= {"item_id", "expected_version", "start", "end", "blocks"}:
                raise ValueError("Each change requires item_id, expected_version, start and end (and optional blocks)")
            if not isinstance(change["item_id"], str) or type(change["expected_version"]) is not int or change["expected_version"] < 1:
                raise ValueError("Invalid item identity or version")
            if change["item_id"] in seen:
                raise ValueError("Only one schedule change per item is allowed")
            seen.add(change["item_id"])
            start, end = iso(change.get("start")), iso(change.get("end"))
            if not start or not end or end <= start:
                raise ValueError("A positive, timezone-aware schedule is required")
            entry = {"item_id": change["item_id"], "expected_version": change["expected_version"], "start": start, "end": end}
            if change.get("blocks"):
                entry["blocks"] = clean_blocks(change["blocks"])
                if (entry["blocks"][0]["start"], entry["blocks"][0]["end"]) != (start, end):
                    raise ValueError("start and end must be the first study block")
            clean.append(entry)
        with self.db.transaction() as db:
            fp, replay = self._operation(db, "draft:" + key, clean)
            if replay:
                return replay
            for change in clean:
                item = self._get(db, change["item_id"])
                if not formal(item):
                    raise Conflict('mail_candidate_requires_review')
                if item["version"] != change["expected_version"]:
                    raise Conflict("item_version_changed")
            result = {"id": identifier("draft"), "changes": clean, "state": "draft", "created_at": utcnow(), "metadata": metadata or {}}
            db.execute("INSERT INTO drafts VALUES(?,?,?,?)", (result["id"], dumps(result), "draft", result["created_at"]))
            db.execute("INSERT INTO operations VALUES(?,?,?)", ("draft:" + key, fp, dumps(result)))
            self.audit(db, actor, "draft.create", result["id"], {"changes": len(clean)})
        return result

    def advance_study_blocks(self, now=None):
        """An item's calendar event shows its current study block. When that block is over and the item is still
        open, move the schedule to the next block and push it to the calendar. Returns the item IDs moved."""
        now = now or datetime.now(timezone.utc)
        moved = []
        with self.db.transaction() as db:
            for row in db.execute("SELECT document FROM items").fetchall():
                item = json.loads(row[0])
                blocks = item.get("study_blocks")
                if not blocks or item["status"] not in {"pending", "in_progress", "unknown"} or not item.get("scheduled_end") or item.get("calendar_deleted"):
                    continue
                if datetime.fromisoformat(item["scheduled_end"]) > now:
                    continue
                upcoming = next((b for b in blocks if datetime.fromisoformat(b["end"]) > now and b["start"] >= item["scheduled_end"]), None)
                if not upcoming:
                    continue
                item.update(scheduled_start=upcoming["start"], scheduled_end=upcoming["end"], version=item["version"] + 1, updated_at=utcnow())
                self._put(db, item)
                self._enqueue(db, "calendar_push", {"item_id": item["id"], "version": item["version"]}, f"calendar:{item['id']}:{item['version']}")
                self.audit(db, "system", "item.next_study_block", item["id"], {"start": upcoming["start"]})
                moved.append(item["id"])
        return moved

    def list_drafts(self):
        with self.db.connect() as db:
            return [{**json.loads(r["document"]), "state": r["state"]} for r in db.execute("SELECT * FROM drafts ORDER BY created_at DESC")]

    def confirm_draft(self, draft_id, key, actor="user"):
        with self.db.transaction() as db:
            fp, replay = self._operation(db, "confirm:" + key, {"draft_id": draft_id})
            if replay:
                return replay
            row = db.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
            if not row:
                raise KeyError(draft_id)
            if row["state"] != "draft":
                raise Conflict("draft_already_confirmed")
            draft = json.loads(row["document"])
            items = [self._get(db, c["item_id"]) for c in draft["changes"]]
            self._validate_schedule(db, draft["changes"])
            for item, change in zip(items, draft["changes"]):
                if not formal(item):
                    raise Conflict('mail_candidate_requires_review')
                if item["version"] != change["expected_version"]:
                    raise Conflict("item_version_changed")
                if item["status"] in {"completed", "submitted", "cancelled"}:
                    raise Conflict("item_already_closed")
                last_end = change["blocks"][-1]["end"] if change.get("blocks") else change["end"]
                if item["source_due_at"] and last_end > item["source_due_at"]:
                    raise Conflict("schedule_after_deadline")
            jobs = []
            for item, change in zip(items, draft["changes"]):
                item.update(scheduled_start=change["start"], scheduled_end=change["end"], calendar_deleted=False, version=item["version"] + 1, updated_at=utcnow())
                if change.get("blocks"):
                    item["study_blocks"] = change["blocks"]  # the calendar shows the current block; see advance_study_blocks
                else:
                    item.pop("study_blocks", None)
                self._put(db, item)
                jobs.append(self._enqueue(db, "calendar_push", {"item_id": item["id"], "version": item["version"]}, f"calendar:{item['id']}:{item['version']}"))
            db.execute("UPDATE drafts SET state='confirmed' WHERE id=?", (draft_id,))
            result = {"draft_id": draft_id, "state": "confirmed", "job_ids": jobs}
            db.execute("INSERT INTO operations VALUES(?,?,?)", ("confirm:" + key, fp, dumps(result)))
            self.audit(db, actor, "draft.confirm", draft_id, result)
            return result

    def _validate_schedule(self, db, changes):
        from .calendars import calendar_busy
        from .sources import local_busy
        if self.settings.mode == "live":
            for account in self.settings.google_accounts:
                for calendar in account.get("calendars", []):
                    if not calendar.get('read', True) and not calendar.get('write'):
                        continue
                    source = f"calendar:google:{account['id']}:{calendar['id']}"
                    health = db.execute("SELECT status,last_success FROM sources WHERE id=?", (source,)).fetchone()
                    if not health or health["status"] != "ok" or not health["last_success"] or (datetime.now(timezone.utc) - datetime.fromisoformat(health["last_success"])).total_seconds() > max(900, self.settings.sync_interval_seconds * 3):
                        raise Conflict("calendar_snapshot_stale; sync calendars before confirming")
        ids = {c["item_id"] for c in changes}
        earliest = min(datetime.fromisoformat(c["start"]) for c in changes)
        latest = max(datetime.fromisoformat((c.get("blocks") or [c])[-1]["end"]) for c in changes)
        days = (latest - earliest).days + 2
        if days > 366:
            raise ValueError("A draft may span at most one year")
        busy = calendar_busy(self, earliest, days, exclude_items=ids) + local_busy(self, earliest, days)
        for row in db.execute("SELECT document FROM items"):
            item = json.loads(row[0])
            if item["id"] not in ids and item.get("scheduled_start") and item["status"] not in {"completed", "submitted", "cancelled"}:
                from .planner import item_blocks
                busy.extend({"start": a.isoformat(), "end": b.isoformat()} for a, b in item_blocks(item))
        for change in changes:
            for block in change.get("blocks") or [change]:
                a, b = datetime.fromisoformat(block["start"]), datetime.fromisoformat(block["end"])
                if any(a < datetime.fromisoformat(slot["end"]) and b > datetime.fromisoformat(slot["start"]) for slot in busy):
                    raise Conflict("schedule_overlap; refresh and adjust the draft")
                busy.append({"start": block["start"], "end": block["end"]})

    @staticmethod
    def _enqueue(db, kind, payload, unique_key):
        existing = db.execute("SELECT id FROM jobs WHERE unique_key=?", (unique_key,)).fetchone()
        if existing:
            return existing[0]
        jid = identifier("job")
        db.execute("INSERT INTO jobs(id,kind,payload,status,due_at,unique_key,created_at) VALUES(?,?,?,?,?,?,?)", (jid, kind, dumps(payload), "queued", time.time(), unique_key, utcnow()))
        return jid

    def enqueue(self, kind, payload, key, actor="system"):
        with self.db.transaction() as db:
            # Prevent a key from silently targeting a different action.
            old = db.execute("SELECT kind,payload FROM jobs WHERE unique_key=?", (key,)).fetchone()
            if old and (old["kind"] != kind or old["payload"] != dumps(payload)):
                raise Conflict("idempotency_key_payload_mismatch")
            jid = self._enqueue(db, kind, payload, key)
            self.audit(db, actor, "job.enqueue", jid, {"kind": kind})
            return {"id": jid}

    def list_jobs(self):
        with self.db.connect() as db:
            return [{**dict(r), "payload": json.loads(r["payload"]), "result": json.loads(r["result"]) if r["result"] else None} for r in db.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT 200")]

    def list_mail(self, limit=100, offset=0, query=None):
        if not 1 <= limit <= 300 or offset < 0:
            raise ValueError("Mail pagination requires limit 1–300 and offset >= 0")
        with self.db.connect() as db:
            if query:
                if len(query) > 500:
                    raise ValueError("Search query is too long")
                escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                rows = db.execute("SELECT json_remove(document,'$.body') FROM mail WHERE document LIKE ? ESCAPE '\\' ORDER BY received_at DESC LIMIT ? OFFSET ?", ("%" + escaped + "%", limit, offset))
            else:
                rows = db.execute("SELECT json_remove(document,'$.body') FROM mail ORDER BY received_at DESC LIMIT ? OFFSET ?", (limit, offset))
            return [json.loads(r[0]) for r in rows]

    def get_mail(self, mail_key):
        with self.db.connect() as db:
            row = db.execute("SELECT document FROM mail WHERE id=?", (mail_key,)).fetchone()
            if not row:
                raise KeyError(mail_key)
            result = json.loads(row[0])
            from .mail_reason import attach
            result['linked_items'] = attach(db, linked_items(db, mail_key), self.settings.timezone)
            return result

    def list_artifacts(self):
        with self.db.connect() as db:
            return [{"id": r["id"], "kind": r["kind"], **json.loads(r["document"])} for r in db.execute("SELECT * FROM artifacts")]

    def list_calendars(self):
        with self.db.connect() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT document FROM calendars")]
