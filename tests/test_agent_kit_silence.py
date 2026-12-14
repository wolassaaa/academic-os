"""Each agent is told its own silent marker. Hermes cron suppresses delivery only for [SILENT]; NO_REPLY is
OpenClaw's, and Hermes would send it to the owner as a message (both checked 2026-12-15)."""
import pytest

from academic_os.agent_kit import render, write_kit

URL = "https://host.example-tailnet.ts.net:8443/mcp"


@pytest.mark.parametrize("agent, marker, foreign", [("hermes", "[SILENT]", "NO_REPLY"), ("openclaw", "NO_REPLY", "[SILENT]")])
def test_kit_prompts_use_the_agents_own_silent_marker(tmp_path, agent, marker, foreign):
    write_kit(render(agent, URL), tmp_path / "kit")
    readme = (tmp_path / "kit" / "README.md").read_text(encoding="utf-8")
    own_section = readme.split("### Linux")[0]  # the agent's scheduling section comes before the generic ones
    assert f"回复 {marker}" in own_section
    assert foreign not in own_section
