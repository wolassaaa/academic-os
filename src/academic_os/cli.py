from __future__ import annotations

import argparse
import copy
import getpass
import json
import logging
import signal
import sys
import threading
import zipfile
from pathlib import Path

from .config import Settings
from .core import Core, identifier
from .db import Database
from .runtime import InstanceLock, Runtime
from .security import Auth, SecretStore


def package_source(root, output):
    """Allowlisted source package. Data, actual configs and credentials never enter it."""
    root, output = Path(root).resolve(), Path(output).resolve()
    allowed_files = ('pyproject.toml', 'README.md', 'config.example.json', 'THIRD-PARTY-NOTICES.md', 'requirements.lock.txt')
    paths = [root / name for name in allowed_files if (root / name).is_file()]
    for name in ('src', 'scripts', 'docs', 'schemas', 'tests'):
        if (root / name).is_dir():
            paths.extend(path for path in (root / name).rglob('*') if path.is_file()
                         and '__pycache__' not in path.parts and path.suffix not in {'.pyc', '.pyo'}
                         and not any(part.endswith('.egg-info') for part in path.relative_to(root).parts)
                         and not any(part.startswith('.') for part in path.relative_to(root).parts))
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(paths):
            if path != output:
                archive.write(path, path.relative_to(root).as_posix())
    return output


def parser():
    result = argparse.ArgumentParser(description='Academic OS local administration')
    result.add_argument('--config', type=Path, default=Path('config.json'))
    commands = result.add_subparsers(dest='command', required=True)
    init = commands.add_parser('init')
    init.add_argument('--username', default='owner')
    init.add_argument('--data-dir', type=Path)
    commands.add_parser('run')
    commands.add_parser('check')
    reset = commands.add_parser('reset-password', help='Host-local account recovery; revokes browser sessions')
    reset.add_argument('--username', help='Optional when exactly one account exists')
    commands.add_parser('shadow')
    cutover = commands.add_parser('cutover')
    cutover.add_argument('--legacy-stopped', action='store_true', help='Attest that legacy external-writer jobs are stopped')
    cutover.add_argument('--backup-dir', type=Path, required=True, help='New empty destination for the pre-cutover backup')
    token = commands.add_parser('token')
    token.add_argument('--name', default='local-agent')
    token.add_argument('--scopes', nargs='+', choices=['read', 'draft', 'sync', 'confirm', 'notify'], default=['read', 'draft', 'sync'])
    token.add_argument('--store-ref', help='Store bearer token in this Windows identity Credential Manager')
    revoke = commands.add_parser('token-revoke')
    revoke.add_argument('--name', required=True, help='Revoke all tokens issued with this name')
    secret = commands.add_parser('secret')
    secret.add_argument('name', help='Credential Manager reference; value is prompted invisibly')
    imap = commands.add_parser('imap-account', help='Add, update or remove an IMAP (app password) mail account; stop the service first (docs/IMAP.md)')
    imap.add_argument('account_id', help='Local account ID, e.g. personal-gmail')
    imap.add_argument('--username', help='IMAP login, usually the full Gmail address')
    imap.add_argument('--host', help='Default imap.gmail.com')
    imap.add_argument('--port', type=int, help='Default 993 (SSL)')
    imap.add_argument('--folder', help='Folder to read, default INBOX')
    imap.add_argument('--school-domain', action='append', help='Sender domain whose mail becomes candidates; repeat for several')
    imap.add_argument('--remove', action='store_true', help='Remove the account and its stored app password')
    imap_password = commands.add_parser('imap-password', help='Store (prompted invisibly) or delete the app password of an IMAP account')
    imap_password.add_argument('account_id')
    imap_password.add_argument('--delete', action='store_true')
    imap_test = commands.add_parser('imap-test', help='Log in once and report ok / auth_failed / network_failed')
    imap_test.add_argument('account_id')
    backup = commands.add_parser('backup')
    backup.add_argument('destination', type=Path)
    restore = commands.add_parser('restore')
    restore.add_argument('backup', type=Path)
    legacy = commands.add_parser('import-legacy')
    legacy.add_argument('root', type=Path)
    legacy.add_argument('--import-credentials', action='store_true')
    kpi = commands.add_parser('kpi', help='Read-only weekly KPI report (service stopped; use /api/v1/kpi or MCP kpi_report while running)')
    kpi.add_argument('--days', type=int, default=7)
    kpi.add_argument('--markdown', action='store_true', help='Print Markdown instead of JSON')
    kpi.add_argument('--save', action='store_true', help='Also write data/exports/kpi-YYYY-Www.md')
    replay = commands.add_parser('replay', help='Read-only semester replay: missed deadlines, coverage, mail precision, plan coverage '
                                 '(service stopped; use /api/v1/replay or MCP replay_report while running)')
    replay.add_argument('--from', dest='start', required=True, help='First day, YYYY-MM-DD (local timezone)')
    replay.add_argument('--to', dest='end', required=True, help='Last day, YYYY-MM-DD (inclusive)')
    replay.add_argument('--markdown', action='store_true', help='Print Markdown instead of JSON')
    replay.add_argument('--save', action='store_true', help='Also write data/exports/replay-FROM-TO.md')
    replay.add_argument('--mail-dry-run', metavar='ACCOUNT_ID', help='Also read the school mail in the window from Gmail (read-only) and '
                        'write candidates to data/exports/replay-mail-FROM-TO.csv for labelling; nothing enters the database')
    replay.add_argument('--max-messages', type=int, default=3000, help='Upper bound for the mail dry run (default 3000)')
    replay.add_argument('--mail-labels', type=Path, help='Labelled dry-run CSV (default: data/exports/replay-mail-FROM-TO.csv)')
    kit = commands.add_parser('agent-kit', help='MCP config fragment for an agent on another machine or a cloud PC; never prints a token')
    kit.add_argument('--agent', choices=['hermes', 'openclaw', 'generic'], required=True)
    kit.add_argument('--url', required=True, help='Agent gateway address as the agent sees it, e.g. https://host.tailnet.ts.net:8443/mcp')
    kit.add_argument('--token-env', default='ACADEMIC_OS_TOKEN', help='Environment variable that holds the token on the agent side')
    kit.add_argument('--consumer', help='mail_feed consumer name (default: the agent name)')
    kit.add_argument('--write', action='store_true', help='Also allow planning drafts and sync (scopes read draft sync); default read only')
    kit.add_argument('--output', type=Path, help='Write the kit into this new directory instead of printing it')
    demo = commands.add_parser('demo', help='Build a new fictional demo instance for recordings and tryouts; never touches real data')
    demo.add_argument('--output', type=Path, required=True, help='New directory for config.json and data/ (must not exist)')
    demo.add_argument('--port', type=int, default=8775, help='Workbench port; the read-only board uses port+1')
    demo.add_argument('--password', help='Demo login password (default: random, printed once)')
    package = commands.add_parser('package')
    package.add_argument('output', type=Path)
    package.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[2])
    return result


def cutover(core, config, backup_dir, legacy_stopped):
    """Explicit, stopped-runtime cutover; no network calls or service activation."""
    if not legacy_stopped:
        raise ValueError('Cutover requires --legacy-stopped after stopping legacy calendar/notification jobs')
    if core.settings.mode != 'shadow':
        raise ValueError('Cutover requires shadow mode')
    with core.db.connect() as db:
        if not db.execute('SELECT 1 FROM users').fetchone():
            raise ValueError('Initialize an owner before cutover')
    accounts = core.settings.google_accounts
    if not any(c.get('write') for account in accounts for c in account.get('calendars', [])):
        raise ValueError('Configure a writable Google calendar before cutover')
    feishu = core.settings.feishu
    notices = core.settings.notifications
    mail_target = notices.get('email_recipients') and notices.get('google_account') in {a['id'] for a in accounts}
    if not ((feishu.get('chat_id') and feishu.get('secret_ref')) or mail_target):
        raise ValueError('Configure a Feishu or email notification target before cutover')
    secrets = SecretStore()
    for account in accounts:
        credential = json.loads(secrets.get(account['secret_ref']))
        if not all(credential.get(key) for key in ('client_id', 'client_secret', 'refresh_token')):
            raise ValueError('Google Credential Manager entry is incomplete')
    if feishu.get('secret_ref'):
        credential = json.loads(secrets.get(feishu['secret_ref']))
        if not all(credential.get(key) for key in ('app_id', 'app_secret')):
            raise ValueError('Feishu Credential Manager entry is incomplete')
    from .migration import backup_data
    manifest = backup_data(core, backup_dir)
    cutover_id = identifier('cutover')
    with core.db.transaction() as db:
        db.execute("UPDATE jobs SET status='superseded',lease_token=NULL,lease_until=NULL WHERE kind IN ('calendar_push','calendar_sync') AND status IN ('queued','failed','preview','running')")
        # Retain the audit history, release old dedup keys, and regenerate only CURRENT reminders on restart.
        db.execute("UPDATE notifications SET unique_key=unique_key || ':superseded:' || id,state='superseded',lease_token=NULL,lease_until=NULL WHERE channel!='workbench' AND state IN ('queued','failed','preview','sending','snoozed')")
        pushed = 0
        for row in db.execute('SELECT document FROM items').fetchall():
            item = json.loads(row[0])
            mapped = db.execute('SELECT 1 FROM calendar_mappings WHERE item_id=?', (item['id'],)).fetchone()
            if item.get('scheduled_start') or mapped:
                core._enqueue(db, 'calendar_push', {'item_id': item['id'], 'version': item['version']}, f"{cutover_id}:{item['id']}:{item['version']}")
                pushed += 1
        core._enqueue(db, 'calendar_sync', {}, cutover_id + ':calendar_sync')
        core.audit(db, 'owner:cli', 'runtime.cutover', cutover_id, {'backup': str(manifest), 'current_calendar_jobs': pushed, 'legacy_stopped_attested': True})
    core.settings.mode = 'live'
    core.settings.save(config)
    return {'mode': 'live', 'backup': str(manifest), 'current_calendar_jobs': pushed, 'runtime_started': False}


def print_text(text):
    # A GBK console (Chinese Windows) cannot encode every character; degrade instead of failing the report.
    encoding = getattr(sys.stdout, 'encoding', None) or 'utf-8'
    print(text.encode(encoding, 'replace').decode(encoding))


def replay_command(core, args):
    from .replay import mail_dry_run, render_markdown, replay_report, save_markdown
    dry_run = None
    if args.mail_dry_run:
        if not 1 <= args.max_messages <= 20000:
            raise ValueError('--max-messages must be 1–20000')
        account = next((a for a in core.settings.google_accounts if a['id'] == args.mail_dry_run), None)
        if account is None:
            raise ValueError('Unknown Google account id for --mail-dry-run')
        from .providers import Google
        provider = Google(SecretStore(), account['secret_ref'], core.settings.google_proxy, network_mode=core.settings.google_network_mode)
        try:
            dry_run = mail_dry_run(core, account, provider, args.start, args.end, max_messages=args.max_messages)
        finally:
            provider.http.close()
    report = replay_report(core, args.start, args.end, labels=args.mail_labels, dry_run=dry_run)
    if args.save:
        report['saved_to'] = str(save_markdown(core, report))
    return render_markdown(report) if args.markdown else json.dumps(report, ensure_ascii=False, indent=2)


def imap_account(settings, account_id):
    account = next((a for a in settings.imap_accounts if a['id'] == account_id), None)
    if account is None:
        raise ValueError(f'No IMAP account {account_id!r}; add it with imap-account first')
    return account


def save_imap_account(core, config, args):
    """Configuration only: the app password is never accepted here (see imap-password)."""
    existing = next((a for a in core.settings.imap_accounts if a['id'] == args.account_id), None)
    others = [a for a in core.settings.imap_accounts if a['id'] != args.account_id]
    candidate = copy.deepcopy(core.settings)
    if args.remove:
        if existing is None:
            raise ValueError(f'No IMAP account {args.account_id!r}')
        candidate.imap_accounts = others
        action, detail = 'imap.account_removed', {}
    else:
        account = dict(existing or {'id': args.account_id, 'secret_ref': 'imap-' + args.account_id})
        for key in ('username', 'host', 'port', 'folder'):
            if getattr(args, key) is not None:
                account[key] = getattr(args, key)
        if args.school_domain:
            account['school_domains'] = [d.strip().casefold() for d in args.school_domain]
        if not account.get('username'):
            raise ValueError('--username is required for a new IMAP account')
        candidate.imap_accounts = [*others, account]
        action = 'imap.account_saved'
    candidate.__post_init__()
    candidate.save(config)
    if args.remove:
        SecretStore().delete(existing['secret_ref'])
    else:
        saved = next(a for a in candidate.imap_accounts if a['id'] == args.account_id)
        detail = {k: saved.get(k) for k in ('host', 'port', 'folder', 'school_domains')}
    with core.db.transaction() as db:
        core.audit(db, 'owner:cli', action, args.account_id, detail)
    return {'account': args.account_id, 'saved': not args.remove, 'removed': bool(args.remove), **detail}


def main(argv=None):
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    try:
        if args.command == 'package':
            print(package_source(args.source, args.output))
            return 0
        if args.command == 'agent-kit':
            # Needs no data directory and no lock: it only renders text and never touches a token.
            from .agent_kit import render, write_kit
            kit = render(args.agent, args.url, args.token_env, args.consumer, args.write)
            if args.output:
                kit = {**kit, 'written': write_kit(kit, args.output), 'files': sorted(kit['files'])}
            print(json.dumps(kit, ensure_ascii=False, indent=2))
            return 0
        if args.command == 'demo':
            # Needs no configuration: it creates a brand-new, fictional instance in a new directory.
            from .demo import create
            print(json.dumps(create(args.output, args.port, args.password), ensure_ascii=False, indent=2))
            return 0
        if args.command == 'secret':
            value = getpass.getpass('Secret value (never logged): ')
            if not value:
                raise ValueError('Secret must not be empty')
            SecretStore().set(args.name, value)
            print('Credential stored for the current Windows identity.')
            return 0
        config = args.config.resolve()
        if args.command == 'init':
            if config.exists():
                raise ValueError('Configuration already exists; refusing to replace it')
            settings = Settings(data_dir=args.data_dir or config.parent / 'data')
            with InstanceLock(settings.data_dir):
                core = Core(Database(settings.database_path), settings)
                with core.db.connect() as db:
                    if db.execute('SELECT 1 FROM users').fetchone():
                        raise ValueError('Data directory already has an owner')
                password = getpass.getpass('Owner password (at least 8 characters): ')
                if password != getpass.getpass('Repeat owner password: '):
                    raise ValueError('Passwords do not match')
                Auth(core.db, settings).set_password(args.username, password)
                config.parent.mkdir(parents=True, exist_ok=True)
                settings.save(config)
            print(f'Initialized in shadow mode: {config}')
            return 0
        settings = Settings.load(config)
        if args.command == 'reset-password':
            # A single SQLite transaction safely serializes with running logins.
            password = getpass.getpass('New password (at least 8 characters): ')
            if password != getpass.getpass('Repeat new password: '):
                raise ValueError('Passwords do not match')
            username = Auth(Database(settings.database_path), settings).reset_password(args.username, password)
            print(f'Password reset for {username}. Local and remote browser sessions revoked.')
            return 0
        if args.command == 'imap-password':
            # Credential Manager only; a running service picks the new password up at its next sync.
            account = imap_account(settings, args.account_id)
            if args.delete:
                SecretStore().delete(account['secret_ref'])
                print(f'App password of IMAP account {args.account_id} deleted.')
                return 0
            # Google shows app passwords in groups of four; the spaces are not part of the password.
            value = ''.join(getpass.getpass('App password (spaces ignored, never shown or logged): ').split())
            if not value:
                raise ValueError('App password must not be empty')
            SecretStore().set(account['secret_ref'], value)
            print(f'App password stored in Credential Manager. Check it with: imap-test {args.account_id}')
            return 0
        if args.command == 'imap-test':
            from .imap_source import test_connection
            result = test_connection(imap_account(settings, args.account_id), SecretStore())
            text = json.dumps({'account': args.account_id, 'result': result,
                               'message': {'ok': '成功', 'auth_failed': '认证失败', 'network_failed': '网络失败'}[result]}, ensure_ascii=False)
            encoding = getattr(sys.stdout, 'encoding', None) or 'utf-8'
            print(text.encode(encoding, 'replace').decode(encoding))
            return 0 if result == 'ok' else 1
        if args.command == 'run':
            stop = threading.Event()
            previous = {}
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous[signum] = signal.signal(signum, lambda *_: stop.set())
            try:
                # Database schema initialization is protected from a competing runtime.
                with InstanceLock(settings.data_dir):
                    core = Core(Database(settings.database_path), settings)
                Runtime(core, config).run(stop)
            finally:
                for signum, handler in previous.items():
                    signal.signal(signum, handler)
            return 0
        with InstanceLock(settings.data_dir):
            core = Core(Database(settings.database_path), settings)
            if args.command == 'check':
                with core.db.connect() as db:
                    integrity = db.execute('PRAGMA integrity_check').fetchone()[0]
                print(json.dumps({'integrity': integrity, 'mode': settings.mode, 'database': str(settings.database_path), 'model_enabled': False}, ensure_ascii=False))
                return 0 if integrity == 'ok' else 1
            if args.command == 'shadow':
                settings.mode = 'shadow'
                settings.save(config)
                with core.db.transaction() as db:
                    core.audit(db, 'owner:cli', 'runtime.shadow', None, {})
                print('Shadow mode saved. Runtime has not been started.')
                return 0
            if args.command == 'cutover':
                print(json.dumps(cutover(core, config, args.backup_dir, args.legacy_stopped), ensure_ascii=False))
                return 0
            if args.command == 'kpi':
                from .kpi import render_markdown, save_markdown, weekly_report
                report = weekly_report(core, days=args.days)
                if args.save:
                    report['saved_to'] = str(save_markdown(core, report))
                text = render_markdown(report) if args.markdown else json.dumps(report, ensure_ascii=False, indent=2)
                # A GBK console (Chinese Windows) cannot encode every character; degrade instead of failing the report.
                encoding = getattr(sys.stdout, 'encoding', None) or 'utf-8'
                print(text.encode(encoding, 'replace').decode(encoding))
                return 0
            if args.command == 'replay':
                print_text(replay_command(core, args))
                return 0
            if args.command == 'imap-account':
                print(json.dumps(save_imap_account(core, config, args), ensure_ascii=False))
                return 0
            if args.command == 'token-revoke':
                with core.db.transaction() as db:
                    count = db.execute('DELETE FROM tokens WHERE name=?', (args.name,)).rowcount
                    core.audit(db, 'owner:cli', 'token.revoke', args.name, {'count': count})
                print(json.dumps({'revoked': count}))
                return 0
            if args.command == 'token':
                value = Auth(core.db, settings).issue_token(args.name, args.scopes)
                if args.store_ref:
                    SecretStore().set(args.store_ref, value)
                    print('Agent token stored in Credential Manager.')
                else:
                    print(value)
                return 0
            from . import migration
            if args.command == 'backup':
                result = migration.backup_data(core, args.destination)
            elif args.command == 'restore':
                result = migration.restore_data(core, args.backup)
                core.settings.mode = 'shadow'
                core.settings.model['enabled'] = False
                core.settings.save(config)
            else:
                result = migration.import_legacy(core, args.root, import_credentials=args.import_credentials)
                core.settings.save(config)
            print(json.dumps(result, ensure_ascii=False, default=str))
        return 0
    except (ValueError, RuntimeError, OSError) as exc:
        print(f'Academic OS: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
