import json

from pokegent import cli
from pokegent.ledger import open_ledger


def test_real_cli_ingest_is_idempotent_and_keeps_queries(tmp_path, capsys):
    run = tmp_path / "run"
    run.mkdir()
    event = {
        "schema_rev": 1,
        "id": "real:1",
        "run_id": "real",
        "seq": 1,
        "observed_at": "2026-11-21T12:00:00+00:00",
        "type": "runtime.started",
        "source": "runner",
        "details": {},
    }
    (run / "events.jsonl").write_text(json.dumps(event) + "\n")
    db_path = tmp_path / "ledger.sqlite3"
    argv = [
        "ledger",
        "ingest",
        "--save",
        "save",
        "--run-dir",
        str(run),
        "--db",
        str(db_path),
        "--json",
    ]
    assert cli.main(argv) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["runs"][0]["complete_events_processed"] == 1
    assert cli.main(argv) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["runs"][0]["complete_events_processed"] == 0
    with open_ledger(db_path) as db:
        assert db.execute("SELECT count(*) FROM ingested_events").fetchone()[0] == 1
    assert cli.main(["ledger", "status", "--save", "save", "--db", str(db_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["save"]["id"] == "save"


def test_invalid_identity_does_not_create_database(tmp_path, capsys):
    run = tmp_path / "run"
    run.mkdir()
    (run / "events.jsonl").write_text('{"schema_rev":1}\n')
    db_path = tmp_path / "ledger.sqlite3"
    assert (
        cli.main(
            ["ledger", "ingest", "--save", "save", "--run-dir", str(run), "--db", str(db_path)]
        )
        == 2
    )
    assert not db_path.exists()
    assert "run_id" in capsys.readouterr().err


def _journal(run_dir, *rows):
    with (run_dir / "journal.jsonl").open("a", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps({
                "snapshot_seq": 4, "rom_profile": "firered-us-rev0", "game_seconds": 12,
                "badges": [], "key_items": None, "hms": None, "map": "3:0", "pokedex": None, **row,
            }) + "\n")


def _run_dir(path, run_id="real"):
    path.mkdir(parents=True)
    (path / "events.jsonl").write_text(json.dumps({
        "schema_rev": 1, "id": f"{run_id}:1", "run_id": run_id, "seq": 1,
        "observed_at": "2026-11-21T12:00:00+00:00", "type": "runtime.started",
        "source": "runner", "details": {},
    }) + "\n")
    return path


def test_the_journal_of_a_run_fills_the_ledger_once(tmp_path, capsys):
    run_dir = _run_dir(tmp_path / "run")
    _journal(run_dir, {"at": "2026-11-21T12:00:01+00:00"},
             {"at": "2026-11-21T12:05:00+00:00", "badges": [1], "game_seconds": 312})
    db_path = tmp_path / "ledger.sqlite3"
    argv = ["ledger", "ingest", "--save", "save", "--run-dir", str(run_dir),
            "--db", str(db_path), "--json"]
    for _ in range(2):
        assert cli.main(argv) == 0
        result = json.loads(capsys.readouterr().out)["runs"][0]
        assert result["journal_observations"] == 2
    _journal(run_dir, {"at": "2026-11-21T12:06:00+00:00", "badges": [1, 2], "game_seconds": 372})
    assert cli.main(argv) == 0
    capsys.readouterr()
    with open_ledger(db_path) as db:
        assert db.execute(
            "SELECT kind,value,game_seconds,wall_at FROM milestones ORDER BY wall_at"
        ).fetchall() == [
            ("map_first_visit", "3:0", 12, "2026-11-21T12:00:01.000000Z"),
            ("badge", "1", 312, "2026-11-21T12:05:00.000000Z"),
            ("badge", "2", 372, "2026-11-21T12:06:00.000000Z"),
        ]
        assert db.execute("SELECT count(*) FROM observation_clocks").fetchone()[0] == 3
        assert db.execute("SELECT rom_profile FROM saves").fetchone()[0] == "firered-us-rev0"


def test_a_run_without_a_journal_is_still_ingested(tmp_path, capsys):
    run_dir = _run_dir(tmp_path / "run")
    argv = ["ledger", "ingest", "--save", "save", "--run-dir", str(run_dir),
            "--db", str(tmp_path / "ledger.sqlite3"), "--json"]
    assert cli.main(argv) == 0
    result = json.loads(capsys.readouterr().out)["runs"][0]
    assert (result["complete_events_processed"], result["journal_observations"]) == (1, 0)


def test_a_journal_with_impossible_facts_fails_only_its_own_run(tmp_path, capsys):
    good, bad = _run_dir(tmp_path / "runs/a", "a"), _run_dir(tmp_path / "runs/b", "b")
    _journal(good, {"at": "2026-11-21T12:00:01+00:00", "badges": [1]})
    _journal(bad, {"at": "2026-11-21T12:00:01+00:00", "badges": [9]})
    db_path = tmp_path / "ledger.sqlite3"
    argv = ["ledger", "ingest", "--save", "save", "--runs-dir", str(tmp_path / "runs"),
            "--db", str(db_path), "--json"]
    assert cli.main(argv) == 0
    result = json.loads(capsys.readouterr().out)
    assert [run["run_id"] for run in result["runs"]] == ["a"]
    assert "journal.jsonl" in result["failed"][0]["reason"]
    with open_ledger(db_path) as db:
        assert [row[0] for row in db.execute("SELECT run_id FROM runs")] == ["a"]


def test_real_cli_partial_event_resumes_then_rewrite_fails_closed(tmp_path, capsys):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    event = {
        "schema_rev": 1, "id": "real:1", "run_id": "real", "seq": 1,
        "observed_at": "2026-11-21T12:00:00+00:00", "type": "runtime.started",
        "source": "runner", "details": {},
    }
    second = {**event, "id": "real:2", "seq": 2}
    first_bytes = (json.dumps(event) + "\n").encode()
    second_bytes = json.dumps(second).encode()
    log = run_dir / "events.jsonl"
    log.write_bytes(first_bytes + second_bytes[:-4])
    db_path = tmp_path / "ledger.sqlite3"
    argv = [
        "ledger", "ingest", "--save", "save", "--run-dir", str(run_dir),
        "--db", str(db_path), "--json",
    ]
    assert cli.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["runs"][0]["complete_events_processed"] == 1
    log.write_bytes(first_bytes + second_bytes + b"\n")
    assert cli.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["runs"][0]["complete_events_processed"] == 1
    changed = {**second, "source": "driver"}
    log.write_bytes(first_bytes + (json.dumps(changed) + "\n").encode())
    assert cli.main(argv) == 2
    error = capsys.readouterr().err
    assert any(word in error for word in ("cursor", "conflict", "prefix"))
    with open_ledger(db_path) as db:
        assert db.execute("SELECT count(*) FROM ingested_events").fetchone()[0] == 2
