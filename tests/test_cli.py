import json
import re
import shlex
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from kintel import cli, store
from kintel.store import connect

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "connect", lambda: connect(tmp_path / "store.db"))
    monkeypatch.setattr(cli, "DATA", tmp_path)
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(store, "utc_now", lambda: "2026-05-06T12:00:00")
    monkeypatch.setattr(cli, "sign_in", lambda: "client")
    monkeypatch.setattr(cli.collect, "run", lambda con, client, comp: None)
    con = connect(tmp_path / "store.db")
    con.execute("INSERT INTO topics (id, comp, thread_fetched_at, first_seen) VALUES (1, 'comp', 't', 't')")
    con.executemany("INSERT INTO messages (id, topic_id, post_date, markdown, first_seen) VALUES (?, 1, ?, 'LB 0.9', 't')",
                    [(i, f"2026-05-0{i}T00:00:00") for i in range(1, 7)])
    con.commit()
    return con


def test_a_session_runs_from_collect_to_caught_up(con, capsys, tmp_path, monkeypatch):
    def run(*args):
        cli.main(list(args))
        return capsys.readouterr().out.splitlines()

    assert run("collect", "comp") == ["covers 2026-05-03T12:00:00 to 2026-05-06T12:00:00 UTC", "3 messages awaiting claim extraction"]
    monkeypatch.setattr(cli, "sign_in", lambda: pytest.fail("signed in"))
    batch, = map(Path, run("extract-queue", "comp"))
    assert batch.parent == tmp_path / "extract" / "comp"
    ids = [m["id"] for m in json.loads(batch.read_text(encoding="utf-8"))]
    assert ids == [6, 5, 4]
    claim = {"kind": "score_report", "lb": 0.9, "summary": "Scores 0.9", "quote": "LB 0.9"}
    batch.write_text(json.dumps([{"message_id": id, "claims": [claim]} for id in ids]))
    assert run("claims-add", "comp", str(batch)) == ["3 claims from 3 messages stored"]
    page, = run("report", "comp")
    assert "(message 6), LB 0.9: Scores 0.9" in Path(page).read_text(encoding="utf-8")
    assert run("caught-up", "comp") == ["caught up to 2026-05-06T12:00:00 UTC"]
    with pytest.raises(SystemExit, match="^kintel: no session is open for comp; run collect first$"):
        cli.main(["caught-up", "comp"])


@pytest.mark.parametrize("slug", ["https://www.kaggle.com/competitions/comp", "../comp", ""])
def test_a_slug_that_is_no_slug_is_refused(con, slug, capsys):
    with pytest.raises(SystemExit):
        cli.main(["report", slug])
    assert "use the part of the competition's URL after /competitions/" in capsys.readouterr().err


@pytest.mark.parametrize("error", [OSError("no network\nmore"), ValueError("bad file\nmore"), sqlite3.OperationalError("locked\nmore")])
def test_an_expected_failure_ends_in_one_line(con, monkeypatch, error):
    def fail(*args):
        raise error

    monkeypatch.setattr(cli.claims, "add", fail)
    with pytest.raises(SystemExit) as caught:
        cli.main(["claims-add", "comp", "results.json"])
    assert caught.value.code == f"kintel: {str(error).splitlines()[0]}"


def test_the_command_line_loads_without_importing_the_kaggle_sdk():
    code = "import sys, kintel.cli; sys.exit('kaggle' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_the_skill_runs_every_command_as_it_parses_and_names_the_plugins_agent():
    skill = (ROOT / "skills" / "catchup" / "SKILL.md").read_text(encoding="utf-8")
    commands = re.findall(r"^kintel (.+)$", skill, re.MULTILINE)
    assert [c.split()[0] for c in commands] == list(cli.COMMANDS)
    for command in commands:
        cli._parser().parse_args(shlex.split(command.replace("<slug>", "comp")))
    agent = (ROOT / "agents" / "claim-extractor.md").read_text(encoding="utf-8")
    assert "kintel:claim-extractor" in skill and "\nname: claim-extractor\n" in agent and "\ntools: Read, Write\n" in agent
