"""Repository rules that used to live only as prose in docs/. Each test replaces a sentence an agent had to read."""
import hashlib
import json
import re
from pathlib import Path

import pytest

from academic_os import cli
from academic_os.config import Settings

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src/academic_os/web"
CI = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")


# --- runtime invariants (were: README, DEVELOPER, spec, MODEL-CONTRACT, DEPLOYMENT) -------------------------

def test_safe_defaults(tmp_path):
    s = Settings(data_dir=tmp_path)
    assert (s.mode, s.host, s.remote_access, s.agent_gateway_port, s.model["enabled"]) == ("shadow", "127.0.0.1", "dashboard", 0, False)


@pytest.mark.parametrize("override", [{"host": "0.0.0.0"}, {"model": {"enabled": True}}, {"mode": "production"},
                                      {"remote_access": "admin"}, {"port": 8765, "dashboard_port": 8765}])
def test_unsafe_settings_are_rejected(tmp_path, override):
    with pytest.raises(ValueError):
        Settings(data_dir=tmp_path, **override)


def test_agent_tokens_never_get_confirm_or_notify_by_default():
    parser = cli.parser()
    assert set(parser.parse_args(["token"]).scopes) == {"read", "draft", "sync"}
    kit = parser.parse_args(["agent-kit", "--agent", "generic", "--url", "https://h.example.ts.net/mcp"])
    assert kit.write is False  # agent-kit is read-only unless --write


@pytest.mark.parametrize("override", [{"feishu": {"app_secret": "x"}}, {"moodle": {"token": "x"}}, {"model": {"api_key": "x"}},
                                      {"google_accounts": [{"id": "a", "secret_ref": "r", "refresh_token": "x"}]}])
def test_plaintext_credentials_in_config_are_rejected(tmp_path, override):
    with pytest.raises(ValueError, match="Credential Manager"):
        Settings(data_dir=tmp_path, **override)


def test_mcp_proxies_never_follow_redirects_or_env_proxies():
    from academic_os import mcp
    for client in (mcp.APIProxy("http://127.0.0.1:8765", "t").client,):
        assert client.follow_redirects is False and client.trust_env is False


TLS_WEAKENERS = re.compile(r"verify\s*=\s*False|--ignore-certificate-errors|reload\s*=\s*True|CERT_NONE")


def test_no_tls_or_dev_server_weakening_in_src():
    hits = [f"{p.relative_to(ROOT)}:{n}" for p in (ROOT / "src/academic_os").rglob("*.py")
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if TLS_WEAKENERS.search(line)]
    assert not hits, hits


# --- web assets (were: "no build step, no CDN" in DEVELOPER/spec; dead links found by the audit) -----------

LOCAL_REF = re.compile(r'(?:href|src)="([^"#?]+)"')


def _html_files():
    return sorted(WEB.glob("*.html")) + sorted((WEB / "board").glob("*.html"))


@pytest.mark.parametrize("page", _html_files(), ids=lambda p: p.relative_to(WEB).as_posix())
def test_pages_load_only_existing_local_assets(page):
    text = page.read_text(encoding="utf-8")
    missing, remote = [], []
    for ref in LOCAL_REF.findall(text):
        if ref.startswith(("http://", "https://", "//")):
            remote.append(ref)
        elif not ref.startswith(("/", "mailto:", "data:", "javascript:")) and not (page.parent / ref).exists():
            missing.append(ref)
    assert not remote, f"external asset (no CDN allowed): {remote}"
    assert not missing, f"missing local asset: {missing}"


# --- CI coverage (were: test lists in DEVELOPER/ACCEPTANCE that drifted) ------------------------------------

def _ci_jobs():
    """Job name -> its YAML text (jobs are the two-space keys under `jobs:`)."""
    jobs, name = {}, None
    for line in CI.split("\njobs:\n", 1)[1].splitlines():
        match = re.match(r"^  ([\w-]+):\s*$", line)
        if match:
            name = match.group(1)
            jobs[name] = ""
        elif name:
            jobs[name] += line + "\n"
    return jobs


CI_JOBS = _ci_jobs()
CI_TRIGGERS = CI.split("\nconcurrency:", 1)[0]
NODE_TESTS = sorted(p.name for p in (ROOT / "tests").iterdir() if p.name.endswith(".test.cjs"))
BROWSER_CHECKS = sorted(p.name for p in (ROOT / "tests").iterdir()
                        if re.search(r"browser.*\.py$", p.name) and not p.name.startswith("test_"))


def test_node_tests_run_on_every_push():
    assert NODE_TESTS and "*.test.cjs" in CI_JOBS["windows"] and "if:" not in CI_JOBS["windows"].split("steps:")[0]


@pytest.mark.parametrize("script", BROWSER_CHECKS)
def test_every_browser_check_runs_in_the_weekly_browser_job(script):
    assert script in CI_JOBS["browser"], f"{script} is not run by CI"


def test_browser_job_is_weekly_and_on_demand_only():
    assert "workflow_dispatch:" in CI_TRIGGERS and re.search(r"schedule:\s*\n\s*- cron:", CI_TRIGGERS)
    assert re.search(r"^    if: github\.event_name == 'workflow_dispatch' \|\| github\.event_name == 'schedule'$", CI_JOBS["browser"], re.M)
    assert not any(script in text for script in BROWSER_CHECKS for job, text in CI_JOBS.items() if job != "browser")


def test_moodle_watcher_runs_on_linux_with_the_lowest_python_and_only_pytest():
    job = CI_JOBS["linux-watcher"]
    assert "runs-on: ubuntu-latest" in job and "python-version: '3.11'" in job
    assert "pytest -q tests/test_moodle_watch.py" in job
    assert ".[dev]" not in job and "requirements" not in job  # the watcher must stay standard library only


def test_ci_lints_every_python_script():
    assert re.search(r"ruff check src tests scripts\s*$", CI, re.M), "CI must lint all of scripts/, not a hand-picked list"


# --- provenance (was: REUSE.md / LEGACY-AUDIT.md hash claims, already stale once) -----------------------------

def test_vendor_provenance_hashes_match_files():
    vendor = ROOT / "src/academic_os/vendor"
    for entry in json.loads((vendor / "provenance.json").read_text(encoding="utf-8"))["files"]:
        data = (vendor / entry["retained_module"]).read_bytes().replace(b"\r\n", b"\n")  # CI checks out with autocrlf
        actual = hashlib.sha256(data).hexdigest()
        assert actual == entry["retained_sha256"], f"update provenance.json for {entry['retained_module']} and say why"


# --- no machine-specific paths in shipped code (was: LEGACY-AUDIT "runtime needs no original path") ---------

ALLOWED_ABSOLUTE = {("connections.py", r"D:\AgentNode\Core\Hermes")}  # opt-in legacy credential import, user-confirmed


def test_no_hardcoded_windows_paths_in_src():
    found = set()
    for path in (ROOT / "src/academic_os").rglob("*.py"):
        for match in re.findall(r"""['"]([A-Za-z]:\\\\?[^'"]+)['"]""", path.read_text(encoding="utf-8")):
            found.add((path.name, match.replace("\\\\", "\\")))
    assert found <= ALLOWED_ABSOLUTE, f"machine-specific path in src: {found - ALLOWED_ABSOLUTE}"


# --- line endings (was: nothing; 16 of 18 agent runs in the ablation rewrote whole files LF -> CRLF) --------

def test_text_files_are_stored_with_lf():
    import shutil
    import subprocess
    git = shutil.which("git")
    if not git or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    assert "* text=auto eol=lf" in (ROOT / ".gitattributes").read_text(encoding="utf-8")
    out = subprocess.run([git, "-c", "safe.directory=*", "ls-files", "--eol"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    bad = [line.split()[-1] for line in out.splitlines() if line.split()[0] in ("i/crlf", "i/mixed")]
    assert not bad, f"CRLF stored in the index (run: git add --renormalize .): {bad}"


# --- docs that remain must not rot (relative links resolve) -------------------------------------------------

MD_LINK = re.compile(r"\]\((?!https?://|mailto:|#)([^)\s#]+)(?:#[^)]*)?\)")


@pytest.mark.parametrize("doc", sorted([ROOT / "README.md", ROOT / "AGENTS.md", *(ROOT / "docs").rglob("*.md")]),
                         ids=lambda p: p.relative_to(ROOT).as_posix())
def test_markdown_links_resolve(doc):
    if not doc.exists():
        pytest.skip("absent")
    broken = [t for t in MD_LINK.findall(doc.read_text(encoding="utf-8")) if not (doc.parent / t).exists()]
    assert not broken, f"broken links: {broken}"
