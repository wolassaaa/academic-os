"""The portable package can build the fictional demo instance itself (DEMO.md gap 4)."""
import json

import pytest

from academic_os.cli import main
from academic_os.config import Settings
from academic_os.core import Core
from academic_os.db import Database


def test_demo_subcommand_builds_a_fictional_instance(tmp_path, capsys):
    out = tmp_path / "demo"
    assert main(["demo", "--output", str(out), "--password", "demo-password-1"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["config"] == str((out / "config.json").resolve())
    assert report["login"] == {"username": "demo", "password": "demo-password-1", "url": "http://127.0.0.1:8775/board/"}
    assert report["study_blocks"] >= 3
    settings = Settings.load(out / "config.json")
    core = Core(Database(settings.database_path), settings)
    items = core.list_items()
    assert {i["course"] for i in items if i.get("course")} >= {"DEMO 1010", "DEMO 2020", "DEMO 3030"}
    assert any(len(i.get("study_blocks") or []) > 1 for i in items)
    # nothing real: every mail is from the reserved example domain
    with core.db.connect() as db:
        senders = [json.loads(r[0])["from"] for r in db.execute("SELECT document FROM mail")]
    assert senders and all("@school.example" in s for s in senders)


def test_demo_subcommand_never_reuses_an_existing_directory(tmp_path):
    out = tmp_path / "demo"
    out.mkdir()
    (out / "keep.txt").write_text("owner data")
    with pytest.raises(SystemExit):
        main(["demo", "--output", str(out), "--password", "demo-password-1"])
    assert (out / "keep.txt").read_text() == "owner data"
    assert not (out / "config.json").exists()


def test_demo_subcommand_rejects_short_password(tmp_path):
    with pytest.raises(SystemExit):
        main(["demo", "--output", str(tmp_path / "demo"), "--password", "short"])
    assert not (tmp_path / "demo").exists()
