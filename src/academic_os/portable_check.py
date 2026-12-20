"""Offline packaged-runtime diagnostic. Uses only temporary data and loopback HTTP."""
from __future__ import annotations

import json
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time


def diagnose_oauth_client(connection, secrets, bundled_path):
    """Packages built with an application client must load it into a fresh store;
    self-hosted packages (build-portable.ps1 -SelfHosted) must ship no client at all."""
    configured = connection.summary()['google_client_configured']
    if Path(bundled_path).exists():
        assert configured
        bundled = json.loads(secrets.get('google-oauth-client'))
        assert set(bundled) == {'client_id', 'client_secret'}
        return ['fresh_credential_store_bundled_client']
    assert not configured
    try:
        secrets.get('google-oauth-client')
    except RuntimeError:
        return ['self_hosted_no_bundled_client']
    raise AssertionError('self_hosted_client_present')


def diagnose_mail_triage(directory):
    from datetime import datetime, timedelta, timezone
    from .config import Settings
    from .core import Core
    from .db import Database, dumps
    from .mail_query import search_mail
    from .notifications import Notifications

    settings = Settings(data_dir=Path(directory))
    core = Core(Database(settings.database_path), settings)
    due = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    with core.db.transaction() as db:
        db.execute('INSERT INTO mail VALUES(?,?,?,?)', ('diagnostic:m1', 'diagnostic', dumps(
            {'id': 'm1', 'key': 'diagnostic:m1', 'account': 'diagnostic', 'body': 'offline original', 'subject': 'Diagnostic', 'date_nodes': []}), due))
    first, second = core.ingest('gmail:diagnostic', [
        {'source_id': 'm1:deadline', 'title': 'Dated candidate', 'due_at': due, 'review_state': 'needs_analysis'},
        {'source_id': 'm1:unknown', 'title': 'Undated candidate', 'review_state': 'needs_analysis'}])
    assert not core.list_items(view='formal')
    notices = Notifications(core)
    assert notices.generate()['considered'] == 0 and not notices.list()
    assert search_mail(core, review='pending')['total'] == 1
    confirmed = core.review_mail_item(first['id'], 'confirm', first['version'], 'confirm-offline')
    assert confirmed == core.review_mail_item(first['id'], 'confirm', first['version'], 'confirm-offline')
    assert notices.generate()['considered'] == 1 and notices.list()
    ignored = core.review_mail_item(second['id'], 'ignore', second['version'], 'ignore-offline')
    restored = core.review_mail_item(second['id'], 'restore', ignored['version'], 'restore-offline')
    assert restored['source_due_at'] is None
    assert len(core.get_mail('diagnostic:m1')['linked_items']) == 2
    assert core.get_mail('diagnostic:m1')['body'] == 'offline original'
    assert len(Core(core.db, settings).list_items(view='formal')) == 1
    from .tags import Tags
    from .mail_digest import digest, feed, acknowledge
    tag = Tags(core).create('Offline course', 'course', 'diagnostic', 'offline-tag')
    tagged = Tags(core).assign(first['id'], [tag['id']], confirmed['version'], 'offline-tags')
    assert tagged['tags'][0]['id'] == tag['id']
    assert Core(core.db, settings).get_item(first['id'])['tags'][0]['id'] == tag['id']
    assert digest(core)['items'][0]['body_excerpt'] == 'offline original'
    arrivals = feed(core)
    assert arrivals['items'][0]['key'] == 'diagnostic:m1'
    acknowledge(core, 'hermes', arrivals['next_cursor'], 0)
    assert feed(core)['items'] == []
    return ['mail_triage_independent_candidates', 'mail_triage_confirm_idempotency', 'mail_triage_reminder_gate', 'mail_triage_ignore_restore_unknown_date', 'mail_triage_links_restart', 'scoped_tags_persistence', 'mail_original_digest', 'mail_durable_feed']


def diagnose():
    import certifi
    import httpx
    import keyring
    import tkinter
    from mcp.server.fastmcp import FastMCP

    from .config import Settings
    from .core import Core
    from .db import Database
    from .exports import write_summary
    from .runtime import Runtime
    from .sources import moodle_command
    from .connections import Connections

    gui = tkinter.Tk()
    gui.withdraw()
    gui.update()
    gui.destroy()
    assert Path(certifi.where()).is_file()
    assert keyring.get_keyring().priority > 0
    assert FastMCP("portable-diagnostic")
    checks = ["tk_gui", "tls_certificates", "credential_manager_backend", "mcp_sdk"]
    with tempfile.TemporaryDirectory(prefix="Academic OS 离线-") as directory:
        def free_port():
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                return sock.getsockname()[1]

        port, remote_port, gateway_port = free_port(), free_port(), free_port()
        while len({port, remote_port, gateway_port}) < 3:
            remote_port, gateway_port = free_port(), free_port()
        settings = Settings(data_dir=Path(directory) / "data", port=port, dashboard_port=remote_port, agent_gateway_port=gateway_port, remote_access="full")
        config = Path(directory) / "config.json"
        settings.save(config)
        core = Core(Database(settings.database_path), settings)
        class EmptyCredentialStore:
            def __init__(self):
                self.values = {}

            def get(self, name):
                if name not in self.values:
                    raise RuntimeError('missing')
                return self.values[name]

            def set(self, name, value):
                self.values[name] = value

        isolated_secrets = EmptyCredentialStore()
        connection = Connections(core, config, isolated_secrets)
        from . import connections as connections_module
        checks += diagnose_oauth_client(connection, isolated_secrets, Path(connections_module.__file__).with_name('oauth-client.json'))
        assert not settings.google_accounts and not settings.moodle
        assert settings.google_network_mode == 'auto'
        checks += ['no_personal_tokens', 'automatic_network_default']
        failures = []
        for restart in range(2):
            stop = threading.Event()
            runtime = Runtime(core, config)

            def run():
                try:
                    runtime.run(stop)
                except BaseException as exc:
                    failures.append(type(exc).__name__)

            thread = threading.Thread(target=run)
            thread.start()
            try:
                with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10) as client:
                    deadline = time.monotonic() + 30
                    while not (len(runtime.servers) == 3 and all(s.started for s in runtime.servers)):
                        if failures or time.monotonic() > deadline:
                            raise RuntimeError("diagnostic_startup_failed")
                        time.sleep(.1)
                    assert client.get("/").status_code == 200
                    assert "reset-password" in client.get("/assets/app.js").text
                    if not restart:
                        assert client.post("/api/v1/setup", json={"username": "diagnostic", "password": "eight888"}).status_code == 200
                    login = client.post("/api/v1/login", json={"username": "diagnostic", "password": "eight888"})
                    assert login.status_code == 200
                    headers = {"X-CSRF-Token": login.json()["csrf_token"], "Idempotency-Key": "diagnostic-item"}
                    item = client.post("/api/v1/items", headers=headers, json={"title": "离线测试事项", "estimate_minutes": 30})
                    assert item.status_code == 200
                    assert len(client.get("/api/v1/items").json()) == 1
                    assert client.get("/api/v1/health").json()["model_enabled"] is False
                    assert httpx.get(f"http://127.0.0.1:{remote_port}/api/v1/dashboard", trust_env=False).status_code == 401
                    assert httpx.get(f"http://127.0.0.1:{remote_port}/api/v1/items", trust_env=False).status_code == 404
                    # Remote full mode: tailnet identity unlocks reads; account management stays 404; no identity stays dashboard.
                    tailnet = {"Tailscale-User-Login": "diagnostic@example.test"}
                    with httpx.Client(base_url=f"http://127.0.0.1:{remote_port}", trust_env=False, timeout=10) as remote_client:
                        remote_login = remote_client.post("/api/v1/login", json={"username": "diagnostic", "password": "eight888"}, headers=tailnet)
                        assert remote_login.status_code == 200
                        session_cookie = {"Cookie": "aos_remote=" + remote_login.cookies["aos_remote"]}
                        assert remote_client.get("/api/v1/items", headers={**tailnet, **session_cookie}).status_code == 200
                        assert remote_client.get("/api/v1/connections", headers={**tailnet, **session_cookie}).status_code == 404
                        assert remote_client.get("/api/v1/items", headers=session_cookie).status_code == 404
                    # Cross-host agent gateway: bearer required, caller token forwarded to the business API.
                    from .security import Auth
                    agent = Auth(core.db, settings).issue_token(f"diagnostic-gateway-{restart}", ["read"])
                    rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "health", "arguments": {}}}
                    mcp_headers = {"Accept": "application/json, text/event-stream", "Host": "diagnostic.example-tailnet.ts.net"}
                    gateway = f"http://127.0.0.1:{gateway_port}/mcp"
                    assert httpx.post(gateway, json=rpc, headers=mcp_headers, trust_env=False, timeout=10).status_code == 401
                    reply = httpx.post(gateway, json=rpc, headers={**mcp_headers, "Authorization": "Bearer " + agent}, trust_env=False, timeout=10)
                    assert reply.status_code == 200 and 'authorizations' in json.loads(reply.json()["result"]["content"][0]["text"]), reply.text[:200]
                    assert write_summary(core).is_file()
            finally:
                stop.set()
                thread.join(timeout=90)
                if thread.is_alive():
                    raise RuntimeError("diagnostic_shutdown_failed")
            assert not failures, failures
        checks += ["http_start_stop_restart", "eight_character_login", "persistent_items", "remote_readonly_boundary", "remote_full_tailnet_only", "agent_gateway_bearer", "markdown_export"]
        checks += diagnose_mail_triage(Path(directory) / 'triage')
        # Exercise the packaged parser with the actual Windows trailing-slash shape.
        # The school API and credentials are isolated; no external login is used.
        import base64
        import hashlib
        fingerprint = hashlib.md5(b'https://school.invaliddiagnostic-passport').hexdigest()
        state, flow = connection.new_flow('moodle', client.cookies.get('aos_local'),
                                          site='https://school.invalid', fingerprint=fingerprint)
        connection.probe_moodle = lambda site, token: {'site_name': 'Diagnostic', 'username': 'diagnostic', 'courses': 1}
        callback = 'academicos://token=' + base64.b64encode((fingerprint + ':::diagnostic-token').encode()).decode() + '/'
        assert connection.finish_moodle(callback)['ok'] and flow['status'] == 'done'
        try:
            connection.finish_moodle(callback)
        except ValueError:
            pass
        else:
            raise AssertionError('callback_replay_accepted')
        checks += ['windows_moodle_callback_slash_and_replay']
        result = subprocess.run(moodle_command(), input="{}", capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert result.returncode == 0
        assert json.loads(result.stdout)["complete"] is False
        try:
            Settings(data_dir=Path(directory) / "model-check", model={"enabled": True})
        except ValueError:
            pass
        else:
            raise AssertionError("model_enabled_accepted")
        checks += ["isolated_moodle_subprocess", "model_disabled"]
    print(json.dumps({"ok": True, "checks": checks}, ensure_ascii=False))
    return 0
