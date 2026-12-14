from pathlib import Path
import json
import shutil
import sys
import socket
import subprocess
import tempfile

import pytest

from academic_os.config import Settings


def test_startup_port_error_explains_conflict_and_affected_port(tmp_path):
    from academic_os.portable import startup_error_message
    error = OSError(10048, 'Only one usage of each socket address')
    error.aos_port = 8766
    message = startup_error_message(error, Settings(data_dir=tmp_path))
    assert '8766' in message and '端口' in message and '后台' in message
    assert 'OSError' not in message


def test_portable_first_run_has_no_account_or_model_and_preserves_settings(tmp_path):
    from academic_os.portable import prepare
    config = tmp_path / "中文 directory" / "config.json"
    core = prepare(config)
    assert core.settings.mode == "shadow"
    assert core.settings.model["enabled"] is False
    assert core.settings.data_dir == config.parent / "data"
    with core.db.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    settings = Settings.load(config)
    settings.port = 8875
    settings.save(config)
    assert prepare(config).settings.port == 8875
    assert json.loads(config.read_text())["data_dir"] == "data"
    moved = tmp_path / "new computer"
    shutil.copytree(config.parent, moved)
    assert prepare(moved / "config.json").settings.data_dir == moved / "data"


def test_moodle_subprocess_uses_frozen_dispatch_instead_of_python_module(monkeypatch):
    from academic_os.sources import moodle_command
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(Path("C:/Program Files/AcademicOS/AcademicOS.exe")))
    assert moodle_command() == [sys.executable, "--moodle-collector"]
    monkeypatch.setattr(sys, "frozen", False)
    assert moodle_command() == [sys.executable, "-m", "academic_os.moodle_process"]


def test_desktop_controls_reset_password_and_gracefully_stop(tmp_path, monkeypatch):
    import gc
    import weakref
    tk = pytest.importorskip("tkinter")
    from tkinter import simpledialog, messagebox
    from academic_os import portable
    from academic_os.security import Auth
    settings = Settings(data_dir=tmp_path / "data")
    ports = []
    while len(ports) < 2:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port not in ports:
            ports.append(port)
    settings.port, settings.dashboard_port = ports
    config = tmp_path / "config.json"
    settings.save(config)
    core = portable.prepare(config)
    auth = Auth(core.db, settings)
    auth.set_password("owner", "previous-password")
    original_tk = tk.Tk
    original_variable = tk.StringVar
    status_refs = []
    def variable_factory(*args, **kwargs):
        variable = original_variable(*args, **kwargs)
        status_refs.append(weakref.ref(variable))
        return variable
    monkeypatch.setattr(tk, "StringVar", variable_factory)
    opened, notices, errors = [], [], []
    monkeypatch.setattr(portable.webbrowser, "open", lambda url: opened.append(url))
    monkeypatch.setattr(simpledialog, "askstring", lambda *a, **k: "eight888")
    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **k: notices.append(a))
    monkeypatch.setattr(messagebox, "showerror", lambda *a, **k: errors.append(a))

    def factory():
        root = original_tk()
        root.withdraw()

        def buttons(widget):
            for child in widget.winfo_children():
                if child.winfo_class() == "TButton":
                    yield child
                yield from buttons(child)

        def exercise(attempt=0):
            controls = {button.cget("text"): button for button in buttons(root)}
            if str(controls["打开工作台"].cget("state")) != "normal" and attempt < 100:
                root.after(100, lambda: exercise(attempt + 1))
                return
            if not opened:
                errors.append("runtime_not_ready")
            else:
                controls["忘记密码 / 重置"].invoke()
            controls["停止并退出"].invoke()

        root.after(300, exercise)
        return root

    monkeypatch.setattr(tk, "Tk", factory)
    # GUI state must be released by the GUI thread, not by a later worker's GC.
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        assert portable.launch_gui(config) == 0
        assert status_refs and all(reference() is None for reference in status_refs)
    finally:
        if was_enabled:
            gc.enable()
        gc.collect()
    assert opened and notices and not errors
    assert auth.login("owner", "eight888", "test", False)
    with core.db.connect() as db:
        assert db.execute("SELECT 1 FROM locks WHERE name='active-worker'").fetchone() is None


def free_ports(count):
    ports = []
    while len(ports) < count:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port not in ports:
            ports.append(port)
    return ports


def run_window(tmp_path, scenario):
    """The real desktop window, hidden, in its own process (see tests/desktop_window_probe.py)."""
    import os
    pytest.importorskip("tkinter")
    root = Path(__file__).resolve().parents[1]
    result = tmp_path / "window.json"
    env = {**os.environ, "PYTHONPATH": str(root / "src")}
    completed = subprocess.run([sys.executable, str(root / "tests" / "desktop_window_probe.py"), str(tmp_path / "config.json"), scenario, str(result)],
                               env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
    assert completed.returncode == 0 and result.exists(), completed.stderr[-2000:]
    return json.loads(result.read_text(encoding="utf-8"))


def test_window_reports_a_dead_backend_instead_of_running(tmp_path):
    port, dashboard_port = free_ports(2)
    Settings(data_dir=tmp_path / "data", port=port, dashboard_port=dashboard_port).save(tmp_path / "config.json")
    window = run_window(tmp_path, "die")
    statuses = window["statuses"]
    running = [s for s in statuses if s.startswith("后台运行中")]
    assert running, statuses
    assert f"http://127.0.0.1:{port}" in running[0] and f"http://127.0.0.1:{dashboard_port}" in running[0]
    shown = [s for s in statuses if not s.startswith("正在安全停止")]
    assert "已停止" in shown[-1] and "重新打开" in shown[-1], statuses
    assert window["code"] == 1


def test_window_keeps_a_taken_read_only_port_and_says_so(tmp_path):
    port, dashboard_port = free_ports(2)
    config = tmp_path / "config.json"
    Settings(data_dir=tmp_path / "data", port=port, dashboard_port=dashboard_port).save(config)
    before = config.read_text(encoding="utf-8")
    with socket.socket() as management, socket.socket() as dashboard:
        management.bind(("127.0.0.1", port))
        dashboard.bind(("127.0.0.1", dashboard_port))
        window = run_window(tmp_path, "wait")
    running = [s for s in window["statuses"] if s.startswith("后台运行中")]
    assert running, window["statuses"]
    actual = window["runtime"]["port"]
    assert actual != port and f"http://127.0.0.1:{actual}" in running[0]
    assert str(port) in running[0]  # says the configured workbench port was taken
    assert window["runtime"]["dashboard_port"] is None
    assert str(dashboard_port) in running[0] and "只读看板未启动" in running[0]
    assert config.read_text(encoding="utf-8") == before
    assert window["code"] == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows packaging script")
def test_rebuild_refuses_to_overwrite_existing_user_data():
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        pytest.skip("PowerShell unavailable")
    project = Path(__file__).resolve().parents[1]
    dist = project / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="build-guard-", dir=dist) as directory:
        target = Path(directory)
        marker = target / "AcademicOS" / "data" / "keep.txt"
        marker.parent.mkdir(parents=True)
        marker.write_text("existing user data")
        result = subprocess.run([shell, "-NoProfile", "-File", str(project / "scripts/build-portable.ps1"), "-OutputRoot", str(target), "-Python", "nonexistent-python"], capture_output=True, timeout=30)
        assert result.returncode != 0
        assert b"Refusing to overwrite" in result.stdout + result.stderr
        assert marker.read_text() == "existing user data"
