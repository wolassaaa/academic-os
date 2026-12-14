"""Removed after the 2026-12-15 review: the semester replay (never run on real data) and the model hooks that
were never implemented. They must not linger as dead modules, routes or MCP tools."""
import asyncio
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("module", ["replay", "model_gateway", "classification_ai"])
def test_removed_modules_are_gone(module):
    assert importlib.util.find_spec("academic_os." + module) is None


@pytest.mark.parametrize("path", ["schemas/model-request.schema.json", "schemas/model-response.schema.json",
                                  "docs/REPLAY.md", "scripts/hermes/academic_os_wake.py", "scripts/build-public-pages.py",
                                  "website", "docs/APPLICATION-HOMEPAGE-DRAFT.md", "docs/PRIVACY-POLICY-DRAFT.md"])
def test_removed_files_are_gone(path):
    assert not (ROOT / path).exists()


def test_removed_routes_are_not_served(tmp_path):
    from test_api import clients
    core, local, _, headers = clients(tmp_path)
    item = core.create_item({"title": "project lecture"})
    assert local.get("/api/v1/health", headers=headers).status_code == 200  # the token works
    for method, path, body in [("GET", "/api/v1/replay?from=2026-09-01&to=2026-12-04", None),
                               ("GET", "/api/v1/model/spec", None),
                               ("GET", "/api/v1/classification/spec", None),
                               ("POST", f"/api/v1/items/{item['id']}/classification/ai-preview", {"expected_version": 1})]:
        assert local.request(method, path, headers=headers, json=body).status_code in {404, 405}, path


def test_removed_tools_and_commands_are_gone():
    from academic_os import cli, mcp
    server = mcp.build_server(mcp.APIProxy("http://127.0.0.1:8765", "test-token"))
    names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert "health" in names and not {"replay_report", "model_spec"} & names
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["replay", "--from", "2026-09-01", "--to", "2026-12-04"])
