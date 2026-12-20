"""#26: connection kit for agents on a cloud PC (Hermes / OpenClaw / generic MCP client)."""
import json

import pytest

from academic_os import cli
from academic_os.agent_kit import READ_TOOLS, WRITE_TOOLS, render, write_kit
from academic_os.kpi import weekly_report
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database

URL = "https://host.example-tailnet.ts.net:8443/mcp"


def test_openclaw_kit_uses_streamable_http_and_an_env_reference():
    kit = render("openclaw", URL)
    server = json.loads(kit["files"]["openclaw-mcp.json"])["mcp"]["servers"]["academic-os"]
    assert server["url"] == URL and server["transport"] == "streamable-http"
    assert server["headers"] == {"Authorization": "Bearer ${ACADEMIC_OS_TOKEN}"}
    skill_text = kit["files"]["skills/academic-os/SKILL.md"]
    assert "mail_feed" not in skill_text and "acknowledge_mail_feed" not in skill_text
    assert kit["token_command"] == "token --name openclaw-cloud --scopes read"


def test_hermes_kit_is_read_only_unless_asked():
    read = json.loads(render("hermes", URL)["files"]["hermes-mcp.yaml"])["mcp_servers"]["academic-os"]
    assert read["tools"]["include"] == READ_TOOLS
    kit = render("hermes", URL, write=True)
    assert json.loads(kit["files"]["hermes-mcp.yaml"])["mcp_servers"]["academic-os"]["tools"]["include"] == READ_TOOLS + WRITE_TOOLS
    assert kit["token_command"].endswith("--scopes read draft sync")
    assert "confirm_draft" not in READ_TOOLS + WRITE_TOOLS  # confirming stays with the owner


@pytest.mark.parametrize("url", ["http://host.example-tailnet.ts.net:8443/mcp", "https://host/other", "https://user:pw@host/mcp",
                                 "https://host/mcp?token=abc", "ftp://host/mcp"])
def test_unsafe_or_wrong_addresses_are_refused(url):
    with pytest.raises(ValueError):
        render("generic", url)


def test_loopback_http_is_allowed_and_bad_names_are_refused():
    assert render("generic", "http://127.0.0.1:8767/mcp/")["url"] == "http://127.0.0.1:8767/mcp"
    with pytest.raises(ValueError):
        render("generic", URL, env="token; rm -rf /")
    with pytest.raises(ValueError):
        render("generic", URL, consumer="Bad Name")
    with pytest.raises(ValueError):
        render("other", URL)


def test_written_kit_never_overwrites(tmp_path):
    kit = render("openclaw", URL)
    files = write_kit(kit, tmp_path / "kit")
    assert files == ["README.md", "openclaw-mcp.json", "skills/academic-os/SKILL.md", "wake/academic_os_wake.py",
                     "wake/config.example.json", "wake/openclaw-brief-trigger.js"]
    with pytest.raises(ValueError):
        write_kit(kit, tmp_path / "kit")


def test_cli_prints_kit_without_a_data_directory_or_token(tmp_path, capsys):
    assert cli.main(["--config", str(tmp_path / "missing.json"), "agent-kit", "--agent", "openclaw", "--url", URL]) == 0
    printed = capsys.readouterr().out
    kit = json.loads(printed)
    assert kit["agent"] == "openclaw" and "Bearer ${ACADEMIC_OS_TOKEN}" in printed
    assert not (tmp_path / "data").exists()


def test_push_latency_uses_any_agent_consumer(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, secure_cookies=False)
    core = Core(Database(settings.database_path), settings)
    health = core.health()
    health["latency"]["consumption"] = {"openclaw": {"count": 4, "p95_seconds": 120}, "idle": {"count": 0, "p95_seconds": None}}
    monkeypatch.setattr(core, "health", lambda: health)
    r3 = weekly_report(core)["kpis"]["R3_push_latency_p95_seconds"]
    assert (r3["consumer"], r3["value"], r3["verdict"]) == ("openclaw", 120, "pass")


@pytest.mark.parametrize("agent", ["hermes", "openclaw", "generic"])
def test_written_kit_carries_the_wake_gate_and_schedules(tmp_path, agent):
    from pathlib import Path
    kit = render(agent, URL, consumer="agent" if agent == "generic" else None)
    write_kit(kit, tmp_path / "kit")
    source = Path(__file__).resolve().parents[1] / "scripts" / "agent" / "academic_os_wake.py"
    copied = tmp_path / "kit" / "wake" / "academic_os_wake.py"
    assert copied.read_bytes() == source.read_bytes()
    example = json.loads((tmp_path / "kit" / "wake" / "config.example.json").read_text(encoding="utf-8"))
    assert example["url"] == URL and example["consumer"] == kit["consumer"] and not example["token"].startswith("aos_")
    readme = (tmp_path / "kit" / "README.md").read_text(encoding="utf-8")
    assert "--mode brief" in readme and "study_block_checkin" in readme
    assert "systemd" in readme and "schtasks" in readme and "chmod 600" in readme and "icacls" in readme
    # There is no release download yet: the token command is given for a source checkout first.
    assert ".venv/Scripts/python.exe -m academic_os.cli --config config.json " + kit["token_command"] in readme
    assert "AcademicOS.exe --cli" in readme
    expected = {"hermes": "hermes cron create", "openclaw": "openclaw automations add", "generic": "crontab"}[agent]
    assert expected in readme
    if agent == "openclaw":
        trigger = (tmp_path / "kit" / "wake" / "openclaw-brief-trigger.js").read_text(encoding="utf-8")
        assert "exec(" in trigger and "fire" in trigger and "--consumer openclaw" in trigger and "--mode brief" in trigger
        assert not (tmp_path / "kit" / "wake" / "openclaw-trigger.js").exists()
        assert "--trigger-script" in readme and "未核实" in readme


@pytest.mark.parametrize("agent", ["hermes", "openclaw", "generic"])
def test_read_only_kit_omits_mail_feed_and_write_kit_includes_it(tmp_path, agent):
    assert "mail_feed" not in READ_TOOLS and "acknowledge_mail_feed" not in READ_TOOLS
    assert "mail_feed" in WRITE_TOOLS and "acknowledge_mail_feed" in WRITE_TOOLS
    consumer = "agent" if agent == "generic" else None

    read_kit = render(agent, URL, consumer=consumer)
    read_files = write_kit(read_kit, tmp_path / "read")
    read_readme = (tmp_path / "read" / "README.md").read_text(encoding="utf-8")
    assert "acknowledge_mail_feed" not in read_readme
    assert "mail_feed" not in read_readme
    assert "academic-os-mail" not in read_readme
    assert "openclaw-trigger.js" not in read_readme
    assert "--mode brief" in read_readme
    if agent == "openclaw":
        read_skill = (tmp_path / "read" / "skills" / "academic-os" / "SKILL.md").read_text(encoding="utf-8")
        assert "mail_feed" not in read_skill and "acknowledge_mail_feed" not in read_skill
        assert "wake/openclaw-trigger.js" not in read_files
        assert "wake/openclaw-brief-trigger.js" in read_files

    write_kit_data = render(agent, URL, consumer=consumer, write=True)
    write_files = write_kit(write_kit_data, tmp_path / "write")
    write_readme = (tmp_path / "write" / "README.md").read_text(encoding="utf-8")
    assert "--mode mail" in write_readme
    if agent != "generic":
        assert "mail_feed" in write_readme and "acknowledge_mail_feed" in write_readme
    if agent == "openclaw":
        write_skill = (tmp_path / "write" / "skills" / "academic-os" / "SKILL.md").read_text(encoding="utf-8")
        assert 'consumer="openclaw"' in write_skill and "acknowledge_mail_feed" in write_skill
        assert "wake/openclaw-trigger.js" in write_files
        assert "wake/openclaw-brief-trigger.js" in write_files


def test_cli_output_directory_includes_the_wake_gate(tmp_path, capsys):
    assert cli.main(["--config", str(tmp_path / "missing.json"), "agent-kit", "--agent", "hermes", "--url", URL,
                     "--output", str(tmp_path / "kit")]) == 0
    written = json.loads(capsys.readouterr().out)["written"]
    assert "wake/academic_os_wake.py" in written and "wake/config.example.json" in written
