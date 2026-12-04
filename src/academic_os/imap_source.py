"""Read-only IMAP mail source with an app password, for accounts where Google OAuth is not an option.

Messages become the same documents the Gmail API source stores and are ingested as ``gmail:<account>``,
so review, triage and the mail board need no change. Standard library only (``imaplib``, ``email``).

Read-only by construction: the folder is opened with EXAMINE (``select(readonly=True)``) and bodies are
fetched with ``BODY.PEEK[]``, so nothing is marked as read, moved or deleted. Increments use UID plus
UIDVALIDITY; when UIDVALIDITY changes the folder is rescanned and the stored message identity
(X-GM-MSGID on Gmail, else the Message-ID header) prevents duplicates.

The app password is read from the secret store at connect time and never written to configuration,
logs, audit, errors or API responses. Errors carry only a fixed code.
"""
from __future__ import annotations

import hashlib
import imaplib
import json
import re
import ssl
import time
from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from email.header import decode_header
from email.utils import parsedate_to_datetime

from .db import dumps
from .sources import html_text, store_mail

CONNECT = imaplib.IMAP4_SSL
TIMEOUT_SECONDS = 30
FIRST_SYNC_DAYS = 30
GMAIL_HOSTS = {'imap.gmail.com', 'imap.googlemail.com'}
MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
# GB2312 and GBK are subsets of GB18030; decoding with the superset avoids errors on extended characters.
CHARSETS = {'gb2312': 'gb18030', 'gbk': 'gb18030', 'x-gbk': 'gb18030', 'cp936': 'gb18030', 'gb_2312-80': 'gb18030'}


class ImapError(RuntimeError):
    """Base IMAP failure. The message is a fixed code: never server text or credentials."""
    code = 'imap_failed'

    def __init__(self):
        super().__init__(self.code)


class ImapAuthenticationError(ImapError):
    # Shares the *_reauthorization_required suffix that drives the existing re-authorization alert.
    code = 'imap_reauthorization_required'


class ImapNetworkError(ImapError):
    code = 'imap_network_failed'


class ImapFolderError(ImapError):
    code = 'imap_folder_unavailable'


class ImapProtocolError(ImapError):
    code = 'imap_protocol_error'


# ---------------------------------------------------------------- MIME decoding

def decode_bytes(data, charset=None):
    names = [charset, 'utf-8', 'gb18030'] if charset else ['utf-8', 'gb18030']
    for name in names:
        name = name.strip().strip('"').casefold()
        try:
            return data.decode(CHARSETS.get(name, name))
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode('utf-8', errors='replace')


def header_text(value):
    if value is None:
        return ''
    try:
        chunks = decode_header(value)
    except Exception:  # noqa: BLE001 - a malformed header must not drop the message
        return re.sub(r'\s+', ' ', str(value)).strip()
    text = ''.join(decode_bytes(chunk, charset) if isinstance(chunk, bytes) else chunk for chunk, charset in chunks)
    return re.sub(r'\s+', ' ', text).strip()


def body_text(message):
    """Plain text preferred; HTML stripped only when a message has no text part. Attachments skipped."""
    plain, rich = [], []
    for part in message.walk():
        if part.is_multipart() or part.get_content_disposition() == 'attachment':
            continue
        kind = part.get_content_type()
        if kind not in {'text/plain', 'text/html'}:
            continue
        payload = part.get_payload(decode=True) or b''
        (plain if kind == 'text/plain' else rich).append(decode_bytes(payload, part.get_content_charset()))
    if plain:
        return '\n'.join(plain)[:200000]
    return html_text('\n'.join(rich))


def parse_message(raw):
    message = message_from_bytes(raw)
    return {'subject': header_text(message['Subject']), 'from': header_text(message['From']), 'body': body_text(message),
            'message_id': header_text(message['Message-ID']), 'date': message['Date']}


# ---------------------------------------------------------------- IMAP session

def quote(folder):
    return '"' + folder.replace('\\', '\\\\').replace('"', '\\"') + '"'


def imap_date(value):
    return f'{value.day:02d}-{MONTHS[value.month - 1]}-{value.year}'


def password_of(account, secrets):
    try:
        value = secrets.get(account['secret_ref'])
    except Exception:  # noqa: BLE001 - a missing password needs the owner, like a revoked one
        raise ImapAuthenticationError() from None
    if not value:
        raise ImapAuthenticationError()
    return value


def login(account, secrets, connect=None):
    password = password_of(account, secrets)
    try:
        session = (connect or CONNECT)(account['host'], account['port'], timeout=TIMEOUT_SECONDS, ssl_context=ssl.create_default_context())
    except (OSError, imaplib.IMAP4.error):
        raise ImapNetworkError() from None
    try:
        session.login(account['username'], password)
    except imaplib.IMAP4.abort:
        logout(session)
        raise ImapNetworkError() from None
    except imaplib.IMAP4.error:
        logout(session)
        raise ImapAuthenticationError() from None
    except OSError:
        logout(session)
        raise ImapNetworkError() from None
    return session


def logout(session):
    try:
        session.logout()
    except Exception:  # noqa: BLE001 - closing is best effort
        pass


def test_connection(account, secrets, connect=None):
    """'ok', 'auth_failed' or 'network_failed'; nothing else leaves this function."""
    try:
        logout(login(account, secrets, connect))
        return 'ok'
    except ImapAuthenticationError:
        return 'auth_failed'
    except ImapError:
        return 'network_failed'


def command(call, *args):
    try:
        kind, data = call(*args)
    except imaplib.IMAP4.abort:
        raise ImapNetworkError() from None
    except imaplib.IMAP4.error:
        raise ImapProtocolError() from None
    except OSError:
        raise ImapNetworkError() from None
    if kind != 'OK':
        raise ImapProtocolError()
    return data


def examine(session, folder):
    try:
        kind, _ = session.select(quote(folder), readonly=True)
    except imaplib.IMAP4.abort:
        raise ImapNetworkError() from None
    except imaplib.IMAP4.error:
        raise ImapFolderError() from None
    except OSError:
        raise ImapNetworkError() from None
    if kind != 'OK':
        raise ImapFolderError()
    _, values = session.response('UIDVALIDITY')
    try:
        return int(values[-1])
    except (TypeError, ValueError, IndexError):
        raise ImapProtocolError() from None


def search(session, *criteria):
    data = command(session.uid, 'SEARCH', *criteria)
    return sorted({int(value) for line in data if line for value in line.split()})


def fetch(session, uid, gmail):
    items = '(UID INTERNALDATE X-GM-MSGID X-GM-LABELS BODY.PEEK[])' if gmail else '(UID INTERNALDATE BODY.PEEK[])'
    data = command(session.uid, 'FETCH', str(uid), items)
    meta, raw = [], None
    for entry in data:
        if isinstance(entry, tuple):
            meta.append(entry[0])
            raw = entry[1] if raw is None else raw
        elif isinstance(entry, bytes):
            meta.append(entry)
    if raw is None:
        return None  # expunged between SEARCH and FETCH
    return b' '.join(meta).decode('utf-8', errors='replace'), raw


def internal_date(meta):
    match = re.search(r'INTERNALDATE "\s*(\d{1,2})-([A-Za-z]{3})-(\d{4}) (\d{2}):(\d{2}):(\d{2}) ([+-])(\d{2})(\d{2})"', meta)
    if not match or match[2].title() not in MONTHS:
        return None
    day, month, year, hour, minute, second, sign, zh, zm = match.groups()
    offset = timedelta(hours=int(zh), minutes=int(zm)) * (1 if sign == '+' else -1)
    return datetime(int(year), MONTHS.index(month.title()) + 1, int(day), int(hour), int(minute), int(second), tzinfo=timezone(offset)).astimezone(timezone.utc)


def gmail_labels(meta):
    match = re.search(r'X-GM-LABELS \(([^)]*)\)', meta)
    if not match:
        return []
    names = [a or b for a, b in re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', match[1])]
    system = {'\\Inbox': 'INBOX', '\\Important': 'IMPORTANT', '\\Starred': 'STARRED', '\\Sent': 'SENT'}
    return [system.get(name, name) for name in names]


def mail_document(account, meta, raw):
    parsed = parse_message(raw)
    gm = re.search(r'X-GM-MSGID (\d+)', meta)
    if gm:
        # Gmail API message IDs are X-GM-MSGID in hexadecimal: the stored ID and its web link match the API source.
        message_id = format(int(gm[1]), 'x')
    else:
        identity = parsed['message_id'] or hashlib.sha256(raw).hexdigest()
        message_id = 'imap' + hashlib.sha256(identity.encode('utf-8', errors='replace')).hexdigest()[:24]
    received = internal_date(meta)
    if received is None:
        try:
            received = parsedate_to_datetime(parsed['date']).astimezone(timezone.utc)
        except (TypeError, ValueError, IndexError):
            received = datetime.now(timezone.utc)
    document = {'id': message_id, 'key': account['id'] + ':' + message_id, 'account': account['id'],
                'subject': parsed['subject'] or '(无主题)', 'from': parsed['from'], 'body': parsed['body'],
                'received_at': received.isoformat(), 'analysis_status': 'disabled', 'labels': gmail_labels(meta),
                'transport': 'imap'}
    if not gm:
        document['url'] = ''  # no web link outside Gmail
    return document


# ---------------------------------------------------------------- collection

def collect_imap(core, account, secrets, connect=None, budget_seconds=300, now=None):
    deadline = time.monotonic() + budget_seconds

    def check_budget():
        if getattr(core, 'stop_event', None) and core.stop_event.is_set():
            raise RuntimeError('imap_collection_cancelled')
        if time.monotonic() >= deadline:
            raise RuntimeError('imap_collection_budget_exhausted')

    check_budget()
    account_id = account['id']
    cursor_key = 'imap:' + account_id
    gmail = account['host'].casefold() in GMAIL_HOSTS
    session = login(account, secrets, connect)
    count = 0
    try:
        validity = examine(session, account['folder'])
        with core.db.connect() as db:
            row = db.execute('SELECT value FROM cursors WHERE key=?', (cursor_key,)).fetchone()
        cursor = json.loads(row[0]) if row else None
        if isinstance(cursor, dict) and cursor.get('uidvalidity') == validity:
            last = int(cursor.get('last_uid', 0))
            # RFC 3501: "n:*" always matches the highest UID, even below n.
            uids = [uid for uid in search(session, 'UID', f'{last + 1}:*') if uid > last]
        else:
            # First run or a renumbered folder: rescan a window; stored identities deduplicate.
            last = 0
            since = (now or datetime.now(timezone.utc)) - timedelta(days=FIRST_SYNC_DAYS)
            uids = search(session, 'SINCE', imap_date(since))

        def save_cursor():
            with core.db.transaction() as db:
                db.execute('INSERT OR REPLACE INTO cursors VALUES(?,?)', (cursor_key, dumps({'uidvalidity': validity, 'last_uid': last})))

        for uid in uids:
            check_budget()
            fetched = fetch(session, uid, gmail)
            if fetched is not None:
                mail = mail_document(account, *fetched)
                with core.db.connect() as db:
                    stored = db.execute('SELECT document FROM mail WHERE id=?', (mail['key'],)).fetchone()
                if not (stored and json.loads(stored[0]).get('ingested')):
                    store_mail(core, account, mail)
                    count += 1
            last = max(last, uid)
            save_cursor()
        save_cursor()
    finally:
        logout(session)
    core.source_health('gmail:' + account_id, True, detail={'new_messages': count, 'transport': 'imap'})
    return {'messages': count}
