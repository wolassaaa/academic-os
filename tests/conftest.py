"""Keep every test away from the real Windows Credential Manager.

The pytest process gets an in-memory keyring that is emptied before each test. Child processes inherit
PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring, so a subprocess that touches the keyring fails loudly
instead of falling through to the OS store that a resident Academic OS instance uses (`academic-os-v2`).
Without keyring installed (the stdlib-only watcher job in CI) there is no store to protect.
"""
import os

import pytest

SUBPROCESS_BACKEND = "keyring.backends.fail.Keyring"
os.environ["PYTHON_KEYRING_BACKEND"] = SUBPROCESS_BACKEND

try:
    import keyring
    from keyring.backend import KeyringBackend
    from keyring.errors import PasswordDeleteError
except ImportError:
    keyring = MEMORY = None
else:
    class MemoryKeyring(KeyringBackend):
        priority = 1

        def __init__(self):
            super().__init__()
            self.store = {}

        def get_password(self, service, username):
            return self.store.get((service, username))

        def set_password(self, service, username, password):
            self.store[(service, username)] = password

        def delete_password(self, service, username):
            if self.store.pop((service, username), None) is None:
                raise PasswordDeleteError(username)

    MEMORY = MemoryKeyring()
    keyring.set_keyring(MEMORY)


def pytest_sessionstart(session):
    assert os.environ["PYTHON_KEYRING_BACKEND"] == SUBPROCESS_BACKEND
    if keyring is not None:
        assert keyring.get_keyring() is MEMORY, f"tests must not use a real keyring: {keyring.get_keyring()!r}"


@pytest.fixture(autouse=True)
def _empty_keyring():
    if MEMORY is not None:
        MEMORY.store.clear()
    yield MEMORY
