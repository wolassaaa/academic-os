"""Tests never reach the real Windows Credential Manager (review 2026-12-15: about 70 tests used to read
the resident instance's `academic-os-v2` entries). tests/conftest.py installs the isolation."""
import os
import subprocess
import sys

import keyring

from academic_os.security import SecretStore


def test_pytest_process_uses_the_in_memory_keyring():
    assert type(keyring.get_keyring()).__name__ == "MemoryKeyring"  # checked before anything is written
    SecretStore().set("google-oauth-client", "written-by-a-test")
    assert keyring.get_password("academic-os-v2", "google-oauth-client") == "written-by-a-test"


def test_each_test_starts_with_an_empty_keyring():
    # The test above wrote this entry; the autouse fixture must have emptied the store since.
    assert keyring.get_password("academic-os-v2", "google-oauth-client") is None


def test_subprocesses_fail_loudly_instead_of_reaching_the_real_keyring():
    assert os.environ["PYTHON_KEYRING_BACKEND"] == "keyring.backends.fail.Keyring"
    code = "import keyring; keyring.get_password('academic-os-v2', 'google-oauth-client')"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode != 0 and "NoKeyringError" in done.stderr
