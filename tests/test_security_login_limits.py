import pytest
from fastapi.testclient import TestClient

from academic_os import security
from academic_os.api import create_app
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database
from academic_os.security import Auth

PASSWORD = 'a-strong-password-123'


def owner(tmp_path):
    settings = Settings(data_dir=tmp_path, secure_cookies=False)
    core = Core(Database(settings.database_path), settings)
    Auth(core.db, settings).set_password('owner', PASSWORD)
    return core, settings


def test_wrong_remote_logins_never_lock_the_local_management_login(tmp_path):
    core, settings = owner(tmp_path)
    auth = Auth(core.db, settings)
    # tailscale serve is a loopback proxy: remote requests arrive from 127.0.0.1 like local ones.
    for _ in range(5):
        with pytest.raises(PermissionError, match='Invalid'):
            auth.login('owner', 'wrong-password', '127.0.0.1', True)
    with pytest.raises(PermissionError, match='Too many'):
        auth.login('owner', 'wrong-password', '127.0.0.1', True)
    assert auth.login('owner', PASSWORD, '127.0.0.1', False)
    with pytest.raises(PermissionError, match='Too many'):
        auth.login('owner', PASSWORD, '127.0.0.1', True)


def test_remote_address_flood_does_not_lock_local_logins(tmp_path, monkeypatch):
    core, settings = owner(tmp_path)
    # Only the counting is under test; skip the deliberate scrypt cost.
    monkeypatch.setattr(security, 'hash_password', lambda password: 'test$' + password)
    monkeypatch.setattr(security, 'verify_password', lambda password, encoded: encoded == 'test$' + password)
    auth = Auth(core.db, settings)
    auth.set_password('owner', PASSWORD)
    for attempt in range(30):
        with pytest.raises(PermissionError, match='Invalid'):
            auth.login(f'guess-{attempt}', 'wrong-password', '127.0.0.1', True)
    with pytest.raises(PermissionError, match='Too many'):
        auth.login('owner', PASSWORD, '127.0.0.1', True)
    assert auth.login('owner', PASSWORD, '127.0.0.1', False)
    # The local per-account limit still holds.
    for _ in range(5):
        with pytest.raises(PermissionError, match='Invalid'):
            auth.login('owner', 'wrong-password', '127.0.0.1', False)
    with pytest.raises(PermissionError, match='Too many'):
        auth.login('owner', PASSWORD, '127.0.0.1', False)


def test_dashboard_port_lockout_leaves_the_workbench_login_open(tmp_path):
    core, _ = owner(tmp_path)
    local, remote = TestClient(create_app(core)), TestClient(create_app(core, remote=True))
    codes = [remote.post('/api/v1/login', json={'username': 'owner', 'password': 'wrong-password'}).status_code for _ in range(6)]
    assert codes == [401, 401, 401, 401, 401, 429]
    assert local.post('/api/v1/login', json={'username': 'owner', 'password': PASSWORD}).status_code == 200
