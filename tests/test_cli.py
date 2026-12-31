import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from kintel import cli


@pytest.fixture
def kintel(db, monkeypatch, capsys, set_time):
    set_time("2026-05-06T12:00:00")
    monkeypatch.setattr(cli, "sign_in", lambda: "client")
    monkeypatch.setattr(cli.collect, "run", lambda db, client, comp: None)
    with db:
        db.execute("INSERT INTO topics (id, comp, thread_fetched_at, first_seen) VALUES (1, 'comp', 't', 't')")
        db.executemany(
            "INSERT INTO messages (id, topic_id, post_date, markdown, first_seen) VALUES (?, 1, ?, 'LB 0.9', 't')",
            [(day, f"2026-05-0{day}T00:00:00") for day in range(1, 7)],
        )

    def kintel(*args):
        monkeypatch.setattr(sys, "argv", ["kintel", *args])
        cli.main()
        return capsys.readouterr().out.splitlines()

    return kintel


def test_a_session_runs_from_collect_to_caught_up(kintel, tmp_path, monkeypatch):
    window = "covers 2026-05-03T12:00:00 to 2026-05-06T12:00:00 UTC"
    assert kintel("collect", "comp") == [window, "3 messages awaiting claim extraction"]
    monkeypatch.setattr(cli, "sign_in", lambda: pytest.fail("signed in"))
    (batch,) = map(Path, kintel("extract-queue", "comp"))
    assert batch.parent == tmp_path.resolve() / "extract" / "comp"
    ids = [message["id"] for message in json.loads(batch.read_text(encoding="utf-8"))]
    assert ids == [6, 5, 4]
    result, claim = batch.with_suffix(".result.json"), {"lb": 0.9, "summary": "Scores 0.9"}
    for quote in ("LB 0.8", "LB 0.9"):
        result.write_text(json.dumps([{"message_id": id, "claims": [{**claim, "quote": quote}]} for id in ids]))
        if quote == "LB 0.8":
            with pytest.raises(SystemExit, match="^kintel: message 6: quote is not in the message"):
                kintel("claims-add", "comp", str(result))
            assert batch.exists() and result.exists()
    assert kintel("claims-add", "comp", str(result)) == ["3 claims from 3 messages stored"]
    assert not any(batch.parent.iterdir()) and kintel("extract-queue", "comp") == []
    (report,) = kintel("report", "comp")
    assert "leaderboard, LB 0.9: Scores 0.9" in Path(report).read_text(encoding="utf-8")
    assert kintel("caught-up", "comp") == ["caught up to 2026-05-06T12:00:00 UTC"]
    with pytest.raises(SystemExit, match="^kintel: no session is open for comp; run collect first$"):
        kintel("caught-up", "comp")


@pytest.mark.parametrize("slug", ["https://www.kaggle.com/competitions/comp", "../comp", ""])
def test_a_slug_that_is_no_slug_is_refused(kintel, slug, capsys):
    with pytest.raises(SystemExit):
        kintel("report", slug)
    assert "use the part of the competition's URL after /competitions/" in capsys.readouterr().err


@pytest.mark.parametrize("kind", [OSError, ValueError, sqlite3.OperationalError])
def test_an_expected_failure_ends_in_one_line(kintel, monkeypatch, kind):
    def fail(*args):
        raise kind("no luck\nmore")

    monkeypatch.setattr(cli.claims, "add", fail)
    with pytest.raises(SystemExit, match="^kintel: no luck$"):
        kintel("claims-add", "comp", "results.json")


def test_the_command_line_loads_without_the_kaggle_package():
    code = "import sys, kintel.cli; sys.exit('kaggle' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
