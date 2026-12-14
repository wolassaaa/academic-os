import importlib.util
import socket
import threading
import time

import httpx
import pytest

from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database


def module():
    assert importlib.util.find_spec('academic_os.runtime'), 'runtime implementation is missing'
    from academic_os import runtime
    return runtime


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def test_instance_lock_rejects_competing_process_and_releases(tmp_path):
    runtime = module()
    with runtime.InstanceLock(tmp_path), pytest.raises(RuntimeError, match='already'), runtime.InstanceLock(tmp_path):
        pass
    with runtime.InstanceLock(tmp_path):
        pass


def test_instance_lock_rejects_other_process_and_survives_crash(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    runtime = module()
    env = {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')}
    child = "from academic_os.runtime import InstanceLock\nimport sys,time\ntry:\n with InstanceLock(sys.argv[1]):\n  print('acquired',flush=True)\n  time.sleep(60)\nexcept RuntimeError:\n sys.exit(42)\n"
    with runtime.InstanceLock(tmp_path):
        result = subprocess.run([sys.executable, '-c', child, str(tmp_path)], env=env, capture_output=True, text=True, timeout=10)
        assert result.returncode == 42
    process = subprocess.Popen([sys.executable, '-c', child, str(tmp_path)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == 'acquired'
    finally:
        process.terminate()
        process.communicate(timeout=10)
    with runtime.InstanceLock(tmp_path):
        pass


def test_both_real_servers_one_worker_and_graceful_stop(tmp_path, monkeypatch):
    runtime = module()
    settings = Settings(data_dir=tmp_path, port=free_port(), dashboard_port=free_port())
    core = Core(Database(settings.database_path), settings)
    stop = threading.Event()
    errors = []
    service = runtime.Runtime(core)
    original_get = httpx.get
    probes = []
    def startup_probe(*args, **kwargs):
        if not probes:
            probes.append("accepted_before_ready")
            raise httpx.ReadTimeout("synthetic transition between socket bind and HTTP readiness")
        return original_get(*args, **kwargs)
    monkeypatch.setattr(httpx, "get", startup_probe)
    def run():
        try:
            service.run(stop)
        except Exception as exc:  # noqa: BLE001 - propagate background failures into the assertion
            errors.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    try:
        until = time.monotonic() + 15
        for port in (settings.port, settings.dashboard_port):
            while True:
                try:
                    result = httpx.get(f'http://127.0.0.1:{port}/api/v1/session', timeout=1, trust_env=False)
                    assert result.status_code == 200
                    break
                except (httpx.ConnectError, httpx.TimeoutException):
                    # The runtime binds sockets before Uvicorn accepts HTTP;
                    # transient reads can time out within this same bounded budget.
                    assert not errors, errors
                    assert time.monotonic() < until
                    time.sleep(.05)
        assert httpx.post(f'http://127.0.0.1:{settings.dashboard_port}/api/v1/items', json={'title':'x'}, trust_env=False).status_code == 404
        until = time.monotonic() + 5
        while not core.health()['worker_online'] and time.monotonic() < until:
            time.sleep(.05)
        assert core.health()['worker_online']
        with pytest.raises(RuntimeError, match='already'), runtime.InstanceLock(tmp_path):
            pass
    finally:
        stop.set()
        thread.join(20)
    assert not thread.is_alive()
    assert not errors
    with core.db.connect() as db:
        assert db.execute('SELECT count(*) FROM locks').fetchone()[0] == 0


def test_port_collision_starts_no_worker(tmp_path):
    runtime = module()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        settings = Settings(data_dir=tmp_path, port=sock.getsockname()[1], dashboard_port=free_port())
        core = Core(Database(settings.database_path), settings)
        with pytest.raises(OSError):
            runtime.Runtime(core).run(threading.Event())
        assert core.db.get_meta('heartbeat') is None


def test_worker_crash_stops_servers_and_is_not_success(tmp_path, monkeypatch):
    runtime = module()
    settings = Settings(data_dir=tmp_path, port=free_port(), dashboard_port=free_port())
    core = Core(Database(settings.database_path), settings)
    def crash(self, stop):
        raise RuntimeError('worker deliberately crashed')
    monkeypatch.setattr(runtime.Worker, 'run', crash)
    with pytest.raises(RuntimeError, match='worker'):
        runtime.Runtime(core).run(threading.Event())


def distinct_ports(count=2):
    ports = []
    while len(ports) < count:
        port = free_port()
        if port not in ports:
            ports.append(port)
    return ports


def run_in_thread(service, stop):
    errors = []

    def run():
        try:
            service.run(stop)
        except Exception as exc:  # noqa: BLE001 - surfaced through the assertion
            errors.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    return thread, errors


def test_restart_after_hard_kill_takes_over_the_stale_worker_lease(tmp_path):
    runtime = module()
    port, dashboard_port = distinct_ports()
    settings = Settings(data_dir=tmp_path, port=port, dashboard_port=dashboard_port)
    core = Core(Database(settings.database_path), settings)
    # A hard kill or reboot leaves the dead worker's lease valid for lease_seconds (20 minutes).
    with core.db.transaction() as db:
        db.execute("INSERT INTO locks VALUES('active-worker','worker-killed',?)", (time.time() + settings.lease_seconds,))
    stop = threading.Event()
    thread, errors = run_in_thread(runtime.Runtime(core), stop)
    try:
        until = time.monotonic() + 15
        while not core.health()['worker_online']:
            assert not errors, errors
            assert time.monotonic() < until, 'worker never started'
            time.sleep(.05)
        with core.db.connect() as db:
            assert db.execute("SELECT owner FROM locks WHERE name='active-worker'").fetchone()[0] != 'worker-killed'
    finally:
        stop.set()
        thread.join(30)
    assert not thread.is_alive() and not errors


def test_worker_failure_after_it_set_stop_is_still_a_failure(tmp_path, monkeypatch):
    runtime = module()
    port, dashboard_port = distinct_ports()
    settings = Settings(data_dir=tmp_path, port=port, dashboard_port=dashboard_port)
    core = Core(Database(settings.database_path), settings)

    def crash(self, stop):
        # The real Worker.run sets stop in its finally block before the exception leaves it.
        stop.set()
        time.sleep(.5)
        raise PermissionError('synthetic export lock')
    monkeypatch.setattr(runtime.Worker, 'run', crash)
    with pytest.raises(RuntimeError, match='worker failed: PermissionError'):
        runtime.Runtime(core).run(threading.Event())
    assert not (tmp_path / 'runtime.json').exists()


def test_desktop_fallback_moves_only_the_management_port_and_never_rewrites_config(tmp_path, monkeypatch):
    import json
    runtime = module()
    from academic_os.portable import existing_instance_url
    monkeypatch.setattr(runtime.Worker, 'run', lambda self, stop: stop.wait())
    port, dashboard_port = distinct_ports()
    config = tmp_path / 'config.json'
    Settings(data_dir=tmp_path / 'data', port=port, dashboard_port=dashboard_port).save(config)
    before = config.read_text(encoding='utf-8')
    for occupied_port in (port, dashboard_port):
        settings = Settings.load(config)
        core = Core(Database(settings.database_path), settings)
        service = runtime.Runtime(core, config, allow_port_fallback=True)
        stop = threading.Event()
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1', occupied_port))
            thread, errors = run_in_thread(service, stop)
            try:
                until = time.monotonic() + 15
                while not service.ready.is_set():
                    assert not errors, errors
                    assert time.monotonic() < until, 'runtime never became ready'
                    time.sleep(.05)
                actual = json.loads((settings.data_dir / 'runtime.json').read_text(encoding='utf-8'))
                if occupied_port == port:
                    # Only the management port falls back; the read-only port stays where Tailscale points.
                    assert actual['port'] not in {port, dashboard_port}
                    assert actual['dashboard_port'] == dashboard_port
                    assert service.unavailable == {}
                    assert httpx.get(f'http://127.0.0.1:{dashboard_port}/api/v1/session', trust_env=False).status_code == 200
                else:
                    # A taken read-only port is reported, never moved.
                    assert actual['port'] == port
                    assert actual['dashboard_port'] is None
                    assert service.unavailable == {'dashboard_port': dashboard_port}
                    assert len(service.servers) == 1
                assert service.ports == {'port': actual['port'], 'dashboard_port': actual['dashboard_port']}
                assert existing_instance_url(config) == f"http://127.0.0.1:{actual['port']}"
                assert httpx.get(f"http://127.0.0.1:{actual['port']}/api/v1/session", trust_env=False).status_code == 200
                # The configured ports stay in memory too, so a later settings save cannot persist a fallback.
                assert (core.settings.port, core.settings.dashboard_port) == (port, dashboard_port)
            finally:
                stop.set()
                thread.join(30)
            assert not thread.is_alive() and not errors
        assert config.read_text(encoding='utf-8') == before


def test_cli_and_service_keep_the_configured_read_only_port(tmp_path):
    runtime = module()
    port, dashboard_port = distinct_ports()
    settings = Settings(data_dir=tmp_path, port=port, dashboard_port=dashboard_port)
    core = Core(Database(settings.database_path), settings)
    with socket.socket() as occupied:
        occupied.bind(('127.0.0.1', dashboard_port))
        with pytest.raises(OSError) as error:
            runtime.Runtime(core).run(threading.Event())
    assert error.value.aos_port == dashboard_port
    assert core.db.get_meta('heartbeat') is None


def test_cli_run_prints_the_actual_addresses(tmp_path, monkeypatch, capsys):
    runtime = module()
    from academic_os import cli
    # The worker stops the runtime right away, as a clean Ctrl+C would.
    monkeypatch.setattr(runtime.Worker, 'run', lambda self, stop: stop.set())
    port, dashboard_port = distinct_ports()
    config = tmp_path / 'config.json'
    Settings(data_dir=tmp_path / 'data', port=port, dashboard_port=dashboard_port).save(config)
    assert cli.main(['--config', str(config), 'run']) == 0
    output = capsys.readouterr().out
    assert f'http://127.0.0.1:{port}' in output
    assert f'http://127.0.0.1:{dashboard_port}' in output


def test_cli_run_exits_non_zero_when_the_worker_dies(tmp_path, monkeypatch, capsys):
    runtime = module()
    from academic_os import cli

    def crash(self, stop):
        stop.set()
        time.sleep(.5)
        raise PermissionError('synthetic export lock')
    monkeypatch.setattr(runtime.Worker, 'run', crash)
    port, dashboard_port = distinct_ports()
    config = tmp_path / 'config.json'
    Settings(data_dir=tmp_path / 'data', port=port, dashboard_port=dashboard_port).save(config)
    assert cli.main(['--config', str(config), 'run']) == 1
    assert 'worker failed' in capsys.readouterr().err


def test_cli_initialization_prompts_for_password_and_defaults_shadow(tmp_path, monkeypatch):
    assert importlib.util.find_spec('academic_os.cli'), 'CLI implementation is missing'
    from academic_os import cli
    monkeypatch.setattr(cli.getpass, 'getpass', lambda _: 'a-long-test-password')
    config = tmp_path / 'config.json'
    assert cli.main(['--config', str(config), 'init', '--username', 'owner']) == 0
    settings = Settings.load(config)
    assert settings.mode == 'shadow'
    from academic_os.security import Auth
    assert Auth(Database(settings.database_path), settings).login('owner', 'a-long-test-password', 'test', False)
    assert cli.main(['--config', str(config), 'init', '--username', 'owner']) != 0


def test_package_excludes_data_and_config_credentials(tmp_path):
    assert importlib.util.find_spec('academic_os.cli'), 'CLI implementation is missing'
    import zipfile

    from academic_os.cli import package_source
    root = tmp_path / 'project'
    (root / 'src' / 'academic_os').mkdir(parents=True)
    (root / 'src' / 'academic_os' / '__init__.py').write_text('')
    (root / 'pyproject.toml').write_text('[project]\nname="example"')
    (root / 'config.json').write_text('SECRET')
    (root / 'data').mkdir()
    (root / 'data' / 'state.sqlite3').write_text('SECRET')
    (root / 'src' / 'example.egg-info').mkdir()
    (root / 'src' / 'example.egg-info' / 'PKG-INFO').write_text('generated metadata')
    output = tmp_path / 'portable.zip'
    package_source(root, output)
    with zipfile.ZipFile(output) as archive:
        assert 'src/academic_os/__init__.py' in archive.namelist()
        assert not any('.egg-info/' in name for name in archive.namelist())
        assert not any('SECRET' in archive.read(name).decode() for name in archive.namelist())


def test_cli_backup_restore_invalidates_auth_and_rebases_data(tmp_path, monkeypatch):
    from academic_os import cli
    from academic_os.security import Auth
    monkeypatch.setattr(cli.getpass, 'getpass', lambda _: 'a-long-test-password')
    config = tmp_path / 'config.json'
    assert cli.main(['--config', str(config), 'init']) == 0
    settings = Settings.load(config)
    core = Core(Database(settings.database_path), settings)
    core.create_item({'title': 'before'})
    token = Auth(core.db, settings).issue_token('old-agent', ['read'])
    backup = tmp_path / 'backup'
    assert cli.main(['--config', str(config), 'backup', str(backup)]) == 0
    core.create_item({'title': 'after'})
    assert cli.main(['--config', str(config), 'restore', str(backup)]) == 0
    assert [item['title'] for item in core.list_items()] == ['before']
    assert not Auth(core.db, settings).token_scopes(token)
    assert Settings.load(config).mode == 'shadow'


def test_cutover_requires_legacy_attestation_and_requeues_only_current_state(tmp_path, monkeypatch):
    from academic_os import cli
    from academic_os.security import Auth
    from academic_os.notifications import Notifications
    monkeypatch.setattr(cli.getpass, 'getpass', lambda _: 'a-long-test-password')
    monkeypatch.setattr(cli.SecretStore, 'get', lambda *_: '{"client_id":"id","client_secret":"test","refresh_token":"test"}')
    config = tmp_path / 'config.json'
    assert cli.main(['--config', str(config), 'init']) == 0
    settings = Settings.load(config)
    settings.google_accounts = [{'id': 'personal', 'secret_ref': 'google', 'calendars': [{'id': 'primary', 'write': True}]}]
    settings.notifications = {'google_account': 'personal', 'email_recipients': ['owner@example.test']}
    settings.save(config)
    core = Core(Database(settings.database_path), settings)
    item = core.create_item({'title': 'current'})
    with core.db.transaction() as db:
        item.update(scheduled_start='2026-10-15T01:00:00+00:00', scheduled_end='2026-10-15T02:00:00+00:00')
        core._put(db, item)
        old_job = core._enqueue(db, 'calendar_push', {'item_id': item['id'], 'version': 0}, 'old-job')
        db.execute("UPDATE jobs SET status='preview' WHERE id=?", (old_job,))
    old_notice = Notifications(core).queue('email', {'title': 'stale', 'body': 'stale'}, 'old-notice')
    assert cli.main(['--config', str(config), 'cutover', '--backup-dir', str(tmp_path / 'denied')]) == 1
    assert Settings.load(config).mode == 'shadow'
    assert cli.main(['--config', str(config), 'cutover', '--legacy-stopped', '--backup-dir', str(tmp_path / 'cutover-backup')]) == 0
    assert Settings.load(config).mode == 'live'
    assert (tmp_path / 'cutover-backup' / 'manifest.json').exists()
    jobs = core.list_jobs()
    assert next(j for j in jobs if j['id'] == old_job)['status'] == 'superseded'
    current = [j for j in jobs if j['kind'] == 'calendar_push' and j['status'] == 'queued']
    assert len(current) == 1 and current[0]['payload']['version'] == item['version']
    assert next(n for n in Notifications(core).list() if n['id'] == old_notice)['state'] == 'superseded'
    token = Auth(core.db, settings).issue_token('revoked-name', ['read'])
    assert cli.main(['--config', str(config), 'token-revoke', '--name', 'revoked-name']) == 0
    assert not Auth(core.db, settings).token_scopes(token)
    assert cli.main(['--config', str(config), 'shadow']) == 0
    assert Settings.load(config).mode == 'shadow'
