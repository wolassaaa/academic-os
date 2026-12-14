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


def test_standalone_browser_scripts_give_the_app_in_memory_secrets():
    # The Playwright regressions run as plain scripts (CI's browser job, a developer's shell), outside pytest and
    # this conftest. Built without its own connections, create_app reads academic-os-v2 from the real keyring.
    import re
    from pathlib import Path
    scripts = [p for p in sorted(Path(__file__).parent.glob('*.py')) if not p.name.startswith(('test_', 'conftest'))]
    calls = [(p.name, line.strip()) for p in scripts for line in p.read_text(encoding='utf-8').splitlines()
             if re.search(r'create_app\(', line) and not line.lstrip().startswith(('from ', 'import '))]
    assert len(calls) >= 9  # browser_check.py and the eight board_*browser scripts
    assert [(name, line) for name, line in calls if 'connections=' not in line] == []
