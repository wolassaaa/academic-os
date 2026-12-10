"""IMAP + app password source: no network, fictional mail only (example.edu / example.test)."""
import imaplib
import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate

import pytest

from academic_os import imap_source
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database
from academic_os.mail_triage import review_state

PASSWORD = 'fake-app-pass-qzx7'  # fictional app password; must never surface anywhere


class MemorySecrets:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, key):
        if key not in self.values:
            raise RuntimeError(f'credential_missing:{key}')
        return self.values[key]

    def set(self, key, value):
        self.values[key] = value

    def delete(self, key):
        self.values.pop(key, None)


def mime(sender, subject, body, charset='utf-8', encoding='base64', subtype='plain', message_id=None):
    part = MIMEText('', subtype, charset)
    del part['Content-Transfer-Encoding']
    payload = body.encode(charset)
    if encoding == 'base64':
        import base64
        part.set_payload(base64.encodebytes(payload).decode('ascii'))
    else:
        import quopri
        part.set_payload(quopri.encodestring(payload).decode('ascii'))
    part['Content-Transfer-Encoding'] = encoding
    part['From'] = formataddr(sender, charset) if isinstance(sender, tuple) else sender
    part['To'] = 'student@example.test'
    part['Subject'] = Header(subject, charset).encode()
    part['Date'] = formatdate(1764900000)
    part['Message-ID'] = message_id or f'<{abs(hash((sender, subject)))}@example.test>'
    return part.as_bytes()


SCHOOL_UTF8 = mime('Registry Office <registry@example.edu>', '期末考试报名通知', '期末考试报名截止 2026-12-20 23:59，请按时完成。')
SCHOOL_GBK = mime(('教务处', 'notice@mail.example.edu'), '论文提交提醒', '论文提交截止：2026-12-18 17:00。', charset='gbk', encoding='quoted-printable')
SHOP = mime('Shop <deals@example.test>', 'Winter sale', 'Sale ends 2026-12-15.')


class FakeServer:
    """Just enough of imaplib.IMAP4_SSL for the source: read-only and recorded."""

    def __init__(self, messages, uidvalidity=7, password=PASSWORD, down=False):
        self.uidvalidity, self.password, self.down = uidvalidity, password, down
        self.messages = dict(messages)  # uid -> (raw, gm_msgid or None)
        self.commands = []
        self.logins = []

    def connect(self, host, port, timeout=None, ssl_context=None):
        self.commands.append(('CONNECT', host, port))
        if self.down:
            raise OSError('network unreachable')
        return FakeConnection(self)


class FakeConnection:
    def __init__(self, server):
        self.server = server
        self.selected = False

    def login(self, user, password):
        self.server.logins.append(user)
        if password != self.server.password:
            raise imaplib.IMAP4.error(b'[AUTHENTICATIONFAILED] Invalid credentials (Failure)')
        return 'OK', [b'authenticated']

    def select(self, mailbox, readonly=False):
        self.server.commands.append(('SELECT', mailbox, readonly))
        self.selected = True
        return 'OK', [str(len(self.server.messages)).encode()]

    def response(self, code):
        assert code == 'UIDVALIDITY' and self.selected
        return code, [str(self.server.uidvalidity).encode()]

    def uid(self, command, *args):
        self.server.commands.append(('UID', command.upper(), *args))
        command = command.upper()
        uids = sorted(self.server.messages)
        if command == 'SEARCH':
            if args[0] == 'UID':
                low = int(args[1].split(':')[0])
                found = [u for u in uids if u >= low] or uids[-1:]  # RFC 3501: n:* always matches the highest UID
            else:
                found = uids
            return 'OK', [' '.join(map(str, found)).encode()]
        if command == 'FETCH':
            assert 'BODY.PEEK[]' in args[1] and 'BODY[]' not in args[1].replace('BODY.PEEK[]', '')
            uid = int(args[0])
            if uid not in self.server.messages:
                return 'OK', [None]
            raw, gm = self.server.messages[uid]
            head = f'1 (UID {uid} INTERNALDATE "05-Dec-2026 10:00:00 +0800"' + (f' X-GM-MSGID {gm}' if gm else '') + f' BODY[] {{{len(raw)}}}'
            return 'OK', [(head.encode(), raw), b')']
        raise AssertionError('write command issued: ' + command)

    def logout(self):
        return 'BYE', []


ACCOUNT = {'id': 'personal', 'username': 'student@example.test', 'secret_ref': 'imap-personal', 'school_domains': ['example.edu']}


def hub(tmp_path, **overrides):
    settings = Settings(data_dir=tmp_path / 'data', imap_accounts=[dict(ACCOUNT)], **overrides)
    return Core(Database(settings.database_path), settings)


def server_with_three():
    return FakeServer({3: (SCHOOL_UTF8, 1801), 4: (SCHOOL_GBK, 1802), 5: (SHOP, 1803)})


def mail_rows(core):
    with core.db.connect() as db:
        return [json.loads(r[0]) for r in db.execute('SELECT document FROM mail ORDER BY id')]


def sync(core, server, secrets=None):
    account = core.settings.imap_accounts[0]
    return imap_source.collect_imap(core, account, secrets or MemorySecrets({'imap-personal': PASSWORD}), connect=server.connect)


def test_first_sync_matches_gmail_shape_and_only_school_mail_becomes_candidates(tmp_path):
    core = hub(tmp_path)
    server = server_with_three()
    assert sync(core, server) == {'messages': 3}
    rows = mail_rows(core)
    assert len(rows) == 3
    for mail in rows:
        assert {'id', 'key', 'account', 'subject', 'from', 'body', 'received_at', 'labels', 'analysis_status', 'date_nodes'} <= set(mail)
        assert mail['account'] == 'personal' and mail['key'] == 'personal:' + mail['id'] and mail['ingested'] is True
        assert mail['analysis_status'] == 'disabled'
    # The Gmail API message ID is X-GM-MSGID in hex, so the candidate link opens the right message.
    assert {m['id'] for m in rows} == {format(n, 'x') for n in (1801, 1802, 1803)}
    items = core.list_items()
    assert len(items) == 2
    assert all(e['source'] == 'gmail:personal' for i in items for e in i['evidence'])
    assert all(review_state(i) == 'pending' for i in items)
    assert {i['title'] for i in items} == {'期末考试报名通知 · registration', '论文提交提醒 · submission'}
    due = datetime(2026, 12, 20, 23, 59, tzinfo=ZoneInfo('Asia/Hong_Kong'))
    assert any(i['source_due_at'] and datetime.fromisoformat(i['source_due_at']) == due for i in items)
    with core.db.connect() as db:
        urls = {json.loads(r[0])['url'] for r in db.execute("SELECT document FROM source_records WHERE source='gmail:personal'")}
    assert urls == {'https://mail.google.com/mail/u/0/#all/' + format(n, 'x') for n in (1801, 1802)}
    # Read-only: EXAMINE (readonly select) and BODY.PEEK only; FakeConnection rejects any write command.
    assert ('SELECT', '"INBOX"', True) in server.commands
    assert server.logins == ['student@example.test']
    source = next(s for s in core.health()['sources'] if s['id'] == 'gmail:personal')
    assert source['status'] == 'ok'


def test_incremental_sync_only_fetches_new_uids(tmp_path):
    core = hub(tmp_path)
    server = server_with_three()
    sync(core, server)
    server.commands.clear()
    assert sync(core, server) == {'messages': 0}
    assert ('UID', 'SEARCH', 'UID', '6:*') in server.commands
    assert not [c for c in server.commands if c[:2] == ('UID', 'FETCH')]
    server.messages[6] = (mime('Tutor <tutor@example.edu>', 'Workshop', 'Workshop 2026-12-22 14:00 in room 1.'), 1804)
    server.commands.clear()
    assert sync(core, server) == {'messages': 1}
    assert [c[2] for c in server.commands if c[:2] == ('UID', 'FETCH')] == ['6']
    assert len(mail_rows(core)) == 4 and len(core.list_items()) == 3


def test_uidvalidity_change_rescans_without_duplicates(tmp_path):
    core = hub(tmp_path)
    server = server_with_three()
    sync(core, server)
    with core.db.connect() as db:
        notices = db.execute('SELECT COUNT(*) FROM notifications').fetchone()[0]
    assert notices == 2
    # The server renumbered the folder: same messages, new UIDs.
    server.uidvalidity = 99
    server.messages = {10: (SCHOOL_UTF8, 1801), 11: (SCHOOL_GBK, 1802), 12: (SHOP, 1803)}
    server.commands.clear()
    assert sync(core, server) == {'messages': 0}
    assert [c for c in server.commands if c[:3] == ('UID', 'SEARCH', 'SINCE')]
    assert len(mail_rows(core)) == 3 and len(core.list_items()) == 2
    with core.db.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM notifications').fetchone()[0] == notices
        cursor = json.loads(db.execute("SELECT value FROM cursors WHERE key='imap:personal'").fetchone()[0])
    assert cursor == {'uidvalidity': 99, 'last_uid': 12}


def test_repeat_full_sync_never_duplicates(tmp_path):
    core = hub(tmp_path)
    server = server_with_three()
    sync(core, server)
    with core.db.transaction() as db:
        db.execute("DELETE FROM cursors WHERE key='imap:personal'")
    assert sync(core, server) == {'messages': 0}
    assert len(mail_rows(core)) == 3 and len(core.list_items()) == 2
    with core.db.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM mail_feed').fetchone()[0] == 3


def test_non_gmail_server_uses_message_id_identity(tmp_path):
    core = hub(tmp_path)
    server = FakeServer({1: (SCHOOL_UTF8, None)})
    sync(core, server)
    sync(core, FakeServer({1: (SCHOOL_UTF8, None)}, uidvalidity=8))
    rows = mail_rows(core)
    assert len(rows) == 1 and rows[0]['id'].startswith('imap') and ':' not in rows[0]['id']
    assert len(core.list_items()) == 1


def test_mime_decoding():
    message = imap_source.parse_message(SCHOOL_GBK)
    assert message['subject'] == '论文提交提醒'
    assert '教务处' in message['from'] and 'notice@mail.example.edu' in message['from']
    assert message['body'].strip() == '论文提交截止：2026-12-18 17:00。'
    assert imap_source.parse_message(SCHOOL_UTF8)['body'].startswith('期末考试报名截止')
    gb2312 = mime('a@example.edu', '通知', '讲座时间 2026-12-19', charset='gb2312', encoding='base64')
    assert imap_source.parse_message(gb2312)['body'].strip() == '讲座时间 2026-12-19'

    alternative = MIMEMultipart('alternative')
    alternative['Subject'] = '=?utf-8?q?Mixed_=E9=80=9A=E7=9F=A5?='
    alternative['From'] = 'x@example.edu'
    alternative.attach(MIMEText('<p>HTML &amp; version</p>', 'html', 'utf-8'))
    alternative.attach(MIMEText('plain version', 'plain', 'utf-8'))
    attachment = MIMEText('attached text', 'plain', 'utf-8')
    attachment.add_header('Content-Disposition', 'attachment', filename='notes.txt')
    mixed = MIMEMultipart('mixed')
    mixed['Subject'], mixed['From'] = alternative['Subject'], alternative['From']
    mixed.attach(alternative)
    mixed.attach(attachment)
    parsed = imap_source.parse_message(mixed.as_bytes())
    assert parsed['subject'] == 'Mixed 通知'
    assert parsed['body'].strip() == 'plain version'

    html_only = mime('x@example.edu', 'H', '<div>Deadline&nbsp;2026-12-21<br>Room&amp;Hall</div>', subtype='html', encoding='quoted-printable')
    body = imap_source.parse_message(html_only)['body']
    assert 'Deadline' in body and '2026-12-21' in body and 'Room&Hall' in body and '<div>' not in body

    broken = b'From: x@example.edu\r\nSubject: =?x-unknown?b?AAAA?=\r\nContent-Type: text/plain; charset=x-unknown\r\n\r\nhello\r\n'
    parsed = imap_source.parse_message(broken)
    assert parsed['body'].strip() == 'hello' and isinstance(parsed['subject'], str)


def test_auth_failure_raises_reauthorization_alert_and_counts_in_health(tmp_path, monkeypatch, caplog):
    from academic_os import worker as worker_module
    from academic_os.kpi import weekly_report
    from academic_os.notifications import Notifications
    caplog.set_level(logging.DEBUG)
    core = hub(tmp_path)
    server = FakeServer({}, password='the-real-one')
    monkeypatch.setattr(imap_source, 'CONNECT', server.connect)
    monkeypatch.setattr(worker_module, 'SecretStore', lambda: MemorySecrets({'imap-personal': PASSWORD}))
    result = worker_module.Worker(core, handlers={}).collect({}, [])
    assert result['personal'] == {'error': 'ImapAuthenticationError'}
    source = next(s for s in core.health()['sources'] if s['id'] == 'gmail:personal')
    assert source['status'] == 'error' and source['error'] == 'imap_reauthorization_required'
    state = next(a for a in core.health()['authorizations'] if a['account_id'] == 'personal')
    assert state['state'] == 'reauthorization_required' and state['kind'] == 'imap'
    Notifications(core).health_alerts()
    with core.db.connect() as db:
        alerts = [json.loads(r[0]) for r in db.execute("SELECT document FROM notifications WHERE unique_key LIKE 'auth-required:workbench:personal:%'")]
    assert len(alerts) == 1
    assert 'imap-password' in alerts[0]['body'] and 'OAuth' not in alerts[0]['body']
    report = weekly_report(core)
    assert report['kpis']['H1_reauthorizations']['value'] == 1
    assert report['kpis']['H3_sync_success_rate']['by_source']['gmail:personal'] == {'ok': 0, 'runs': 1}
    # A later successful login closes the incident.
    server.password = PASSWORD
    worker_module.Worker(core, handlers={}).collect({}, [])
    assert next(a for a in core.health()['authorizations'] if a['account_id'] == 'personal')['state'] == 'ok'
    assert PASSWORD not in caplog.text
    with core.db.connect() as db:
        for table in ('audit', 'sources', 'notifications', 'jobs', 'meta'):
            assert PASSWORD not in json.dumps([list(r) for r in db.execute(f'SELECT * FROM {table}')], ensure_ascii=False)


def test_missing_password_and_network_failure(tmp_path, monkeypatch):
    from academic_os import worker as worker_module
    core = hub(tmp_path)
    monkeypatch.setattr(worker_module, 'SecretStore', lambda: MemorySecrets())
    monkeypatch.setattr(imap_source, 'CONNECT', server_with_three().connect)
    worker_module.Worker(core, handlers={}).collect({}, [])
    source = next(s for s in core.health()['sources'] if s['id'] == 'gmail:personal')
    assert source['error'] == 'imap_reauthorization_required'

    core = hub(tmp_path / 'b')
    monkeypatch.setattr(worker_module, 'SecretStore', lambda: MemorySecrets({'imap-personal': PASSWORD}))
    monkeypatch.setattr(imap_source, 'CONNECT', FakeServer({}, down=True).connect)
    worker_module.Worker(core, handlers={}).collect({}, [])
    source = next(s for s in core.health()['sources'] if s['id'] == 'gmail:personal')
    assert source['error'] == 'imap_network_failed'
    assert next(a for a in core.health()['authorizations'] if a['account_id'] == 'personal')['state'] == 'ok'


def test_settings_validation(tmp_path):
    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, imap_accounts=[{**ACCOUNT, 'password': PASSWORD}])
    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, imap_accounts=[{k: v for k, v in ACCOUNT.items() if k != 'secret_ref'}])
    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, imap_accounts=[{**ACCOUNT, 'port': 0}])
    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, imap_accounts=[ACCOUNT, dict(ACCOUNT)])
    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, imap_accounts=[ACCOUNT], google_accounts=[{'id': 'personal', 'secret_ref': 'x'}])
    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, imap_accounts=[{**ACCOUNT, 'id': 'bad:id'}])
    account = Settings(data_dir=tmp_path, imap_accounts=[dict(ACCOUNT)]).imap_accounts[0]
    assert (account['host'], account['port'], account['folder']) == ('imap.gmail.com', 993, 'INBOX')


def run_cli(monkeypatch, capsys, config, *args, password=PASSWORD):
    from academic_os import cli
    monkeypatch.setattr(cli.getpass, 'getpass', lambda prompt='': password)
    code = cli.main(['--config', str(config), *args])
    out = capsys.readouterr()
    return code, out.out + out.err


def test_cli_account_password_and_test_never_leak_password(tmp_path, monkeypatch, capsys, caplog):
    from academic_os import cli
    from fastapi.testclient import TestClient
    from academic_os.api import create_app
    from academic_os.security import Auth
    caplog.set_level(logging.DEBUG)
    secrets = MemorySecrets()
    monkeypatch.setattr(cli, 'SecretStore', lambda: secrets)
    config = tmp_path / 'config.json'
    Settings(data_dir=tmp_path / 'data').save(config)

    code, text = run_cli(monkeypatch, capsys, config, 'imap-account', 'personal', '--username', 'student@example.test', '--school-domain', 'example.edu')
    assert code == 0, text
    saved = json.loads(config.read_text(encoding='utf-8'))['imap_accounts']
    assert saved == [{'id': 'personal', 'host': 'imap.gmail.com', 'port': 993, 'username': 'student@example.test', 'folder': 'INBOX',
                      'school_domains': ['example.edu'], 'secret_ref': 'imap-personal'}]

    code, text = run_cli(monkeypatch, capsys, config, 'imap-password', 'personal')
    assert code == 0 and secrets.values == {'imap-personal': PASSWORD} and PASSWORD not in text

    server = FakeServer({})
    monkeypatch.setattr(imap_source, 'CONNECT', server.connect)
    code, text = run_cli(monkeypatch, capsys, config, 'imap-test', 'personal')
    assert code == 0 and '成功' in text
    server.password = 'another'
    code, text = run_cli(monkeypatch, capsys, config, 'imap-test', 'personal')
    assert code == 1 and '认证失败' in text and 'AUTHENTICATIONFAILED' not in text
    server.down = True
    code, text = run_cli(monkeypatch, capsys, config, 'imap-test', 'personal')
    assert code == 1 and '网络失败' in text and 'unreachable' not in text

    settings = Settings.load(config)
    core = Core(Database(settings.database_path), settings)
    Auth(core.db, settings).set_password('owner', 'eight888')
    from academic_os.connections import Connections
    client = TestClient(create_app(core, config_path=config, connections=Connections(core, config, secrets)))
    client.post('/api/v1/login', json={'username': 'owner', 'password': 'eight888'})
    for path in ('/api/v1/config', '/api/v1/connections', '/api/v1/health'):
        response = client.get(path)
        assert response.status_code == 200 and PASSWORD not in response.text
    summary = client.get('/api/v1/connections').json()['imap_accounts'][0]
    assert summary['password_set'] is True and 'secret_ref' not in summary

    code, text = run_cli(monkeypatch, capsys, config, 'imap-password', 'personal', '--delete')
    assert code == 0 and secrets.values == {}
    code, text = run_cli(monkeypatch, capsys, config, 'imap-test', 'personal')
    assert code == 1 and '认证失败' in text

    code, text = run_cli(monkeypatch, capsys, config, 'imap-account', 'personal', '--remove')
    assert code == 0 and json.loads(config.read_text(encoding='utf-8'))['imap_accounts'] == []
    assert PASSWORD not in config.read_text(encoding='utf-8')
    assert PASSWORD not in caplog.text
    with core.db.connect() as db:
        assert PASSWORD not in json.dumps([list(r) for r in db.execute('SELECT * FROM audit')], ensure_ascii=False)
