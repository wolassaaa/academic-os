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
    assert 'consumer="openclaw"' in kit["files"]["skills/academic-os/SKILL.md"]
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
    assert files == ["README.md", "openclaw-mcp.json", "skills/academic-os/SKILL.md"]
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
