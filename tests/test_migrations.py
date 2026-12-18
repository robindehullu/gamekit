import sqlite3

import pytest

from gamekit import cli, db, migrations, paths

from conftest import write_site

# The tables as `connect(create=True)` made them before migrations existed (gamekit commit f6c2d1d), stamped 1.
OLD_SCHEMA_1 = migrations.SCHEMA_1 + "INSERT INTO meta VALUES ('schema_version', '1');"


def old_database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(OLD_SCHEMA_1)
    con.close()


def test_migrate_creates_a_new_database_and_a_second_run_changes_nothing(tmp_path, repo):
    path = tmp_path / "data" / "g.sqlite"
    con = db.open_raw(path)
    done = migrations.migrate(con, log=lambda *a: None)
    assert [v for v, _ in done] == sorted(migrations.STEPS)
    assert done[0][1]["tables added"] == 7
    assert db.schema_version(con) == migrations.LATEST
    assert migrations.migrate(con, log=lambda *a: None) == []
    con.close()
    db.connect(path).close()


def test_connect_only_opens(tmp_path, repo):
    path = tmp_path / "g.sqlite"
    with pytest.raises(db.SchemaMismatch, match="gamekit migrate"):
        db.connect(path)
    assert not path.exists()                     # connect never creates the file
    sqlite3.connect(path).close()                # an empty file: schema 0, behind
    with pytest.raises(db.SchemaMismatch):
        db.connect(path)
    assert db.schema_version(sqlite3.connect(path)) == 0


def test_connect_refuses_a_database_behind_or_ahead(tmp_path, repo, monkeypatch):
    path = tmp_path / "g.sqlite"
    con = db.open_raw(path)
    migrations.migrate(con, log=lambda *a: None)
    migrations.stamp(con, migrations.LATEST + 1)
    con.close()
    with pytest.raises(db.SchemaMismatch, match="newer than this code"):
        db.connect(path)
    db.connect(path, readonly=True).close()       # reading a newer database is allowed
    monkeypatch.setattr(migrations, "LATEST", migrations.LATEST + 2)
    with pytest.raises(db.SchemaMismatch, match="run `gamekit migrate`"):
        db.connect(path, readonly=True)


def test_a_database_made_before_migrations_is_at_schema_1(tmp_path, repo):
    path = tmp_path / "g.sqlite"
    old_database(path)
    assert migrations.status(path)["version"] == 1
    con = db.open_raw(path)
    done = migrations.migrate(con, log=lambda *a: None)
    assert 1 not in [v for v, _ in done]          # step 1 is not run again
    assert db.schema_version(con) == migrations.LATEST


def test_a_failing_step_leaves_the_version_before(tmp_path, repo, monkeypatch):
    path = tmp_path / "g.sqlite"
    con = db.open_raw(path)
    migrations.migrate(con, log=lambda *a: None)

    def broken(con):
        con.execute("CREATE TABLE half_done (x)")
        raise RuntimeError("step failed")

    n = migrations.LATEST + 1
    monkeypatch.setitem(migrations.STEPS, n, migrations.Step(n, "broken", broken))
    with pytest.raises(RuntimeError, match="step failed"):
        migrations.migrate(con, log=lambda *a: None)
    assert db.schema_version(con) == migrations.LATEST
    assert not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'half_done'").fetchone()


def test_no_step_runs_while_a_run_is_unfinished(tmp_path, repo, monkeypatch):
    path = tmp_path / "g.sqlite"
    con = db.open_raw(path)
    migrations.migrate(con, log=lambda *a: None)
    con.execute("INSERT INTO run (suite, suite_version, stream, stream_version, started, status) "
                "VALUES ('s', 'v', 't', 'v', 'now', 'running')")
    def adds_a_table(con):
        con.execute("CREATE TABLE x (y)")

    n = migrations.LATEST + 1
    monkeypatch.setitem(migrations.STEPS, n, migrations.Step(n, "adds a table", adds_a_table))
    with pytest.raises(migrations.UnfinishedRuns):
        migrations.migrate(con, log=lambda *a: None)
    assert db.schema_version(con) == migrations.LATEST
    monkeypatch.setenv(migrations.IGNORE_RUNS, "1")
    migrations.migrate(con, log=lambda *a: None)
    assert db.schema_version(con) == n


def test_status_reads_only(tmp_path, repo):
    path = tmp_path / "g.sqlite"
    st = migrations.status(path)
    assert st["version"] == 0 and [v for v, _ in st["pending"]] == sorted(migrations.STEPS)
    assert not path.exists()


def test_cli_migrate_backs_up_an_existing_database_and_sync_needs_it(repo, capsys):
    assert cli.main(["sync"]) == 1                # no database yet: sync refuses, migrate creates it
    assert "gamekit migrate" in capsys.readouterr().err
    assert cli.main(["migrate", "--status"]) == 0
    assert not paths.db_path().exists()
    old_database(paths.db_path())
    assert cli.main(["migrate"]) == 0
    assert len(list(paths.backup_dir().glob("gamekit-schema1-*.sqlite"))) == 1
    assert cli.main(["migrate"]) == 0
    assert "up to date" in capsys.readouterr().out
    assert cli.main(["sync"]) == 0


def test_step_2_adds_git_diff_sha_to_a_schema_1_database(tmp_path, repo):
    path = tmp_path / "g.sqlite"
    old_database(path)
    sqlite3.connect(path).execute("INSERT INTO run (suite, suite_version, stream, stream_version, started, status) "
                                  "VALUES ('s', 'v', 't', 'v', 'now', 'done')").connection.commit()
    con = db.open_raw(path)
    assert migrations.migrate(con, log=lambda *a: None)[0] == (2, {"columns added": 1})
    assert con.execute("SELECT git_diff_sha FROM run").fetchall()[0][0] is None
    assert migrations._git_diff_sha(con) == {}        # by state: the column is there, nothing to do


def test_step_3_adds_notes_json_to_a_schema_2_database(tmp_path, repo):
    path = tmp_path / "g.sqlite"
    old_database(path)
    con = db.open_raw(path)
    migrations._git_diff_sha(con)
    migrations.stamp(con, 2)
    con.execute("INSERT INTO run (suite, suite_version, stream, stream_version, started, status) "
                "VALUES ('s', 'v', 't', 'v', 'now', 'done')")
    con.execute("INSERT INTO pass (run_id, scenario, scenario_version, config, config_version, rep, warmup, status) "
                "VALUES (1, 'g.r', 'v', 'c', 'v', 0, 0, 'ok')")
    assert migrations.migrate(con, log=lambda *a: None)[0] == (3, {"columns added": 1})
    assert con.execute("SELECT notes_json FROM pass").fetchall()[0][0] is None
    assert migrations._pass_notes(con) == {}


def test_step_4_adds_imported_from_to_a_schema_3_database_and_keeps_it_unique(tmp_path, repo):
    path = tmp_path / "g.sqlite"
    old_database(path)
    con = db.open_raw(path)
    migrations._git_diff_sha(con)
    migrations._pass_notes(con)
    migrations.stamp(con, 3)
    con.execute("INSERT INTO run (suite, suite_version, stream, stream_version, started, status) "
                "VALUES ('s', 'v', 't', 'v', 'now', 'done')")
    assert migrations.migrate(con, log=lambda *a: None)[0] == (4, {"columns added": 1, "indexes added": 1})
    assert con.execute("SELECT imported_from FROM run").fetchall()[0][0] is None
    assert migrations._imported_from(con) == {}
    insert = ("INSERT INTO run (suite, suite_version, stream, stream_version, started, status, provenance,"
              " imported_from) VALUES ('s', 'v', 't', 'v', 'now', 'done', ?, ?)")
    con.execute(insert, (None, None))                       # many runs made by gamekit: NULL is not a duplicate
    con.execute(insert, ("imported:hzd-runs", "hzd-runs/base"))
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(insert, ("imported:hzd-runs", "hzd-runs/base"))


def test_step_5_names_the_machine_of_the_old_runs_and_of_the_database(tmp_path, repo):
    path = tmp_path / "g.sqlite"
    old_database(path)
    con = db.open_raw(path)
    for s in (2, 3, 4):
        migrations.STEPS[s].apply(con)
    migrations.stamp(con, 4)
    con.execute("INSERT INTO run (suite, suite_version, stream, stream_version, started, status) "
                "VALUES ('s', 'v', 't', 'v', 'now', 'done')")
    assert migrations.migrate(con, log=lambda *a: None) == [
        (5, {"columns added": 1, "runs named": 1, "machine named": 1})]
    assert con.execute("SELECT machine FROM run").fetchone()[0] == "desktop" and db.machine(con) == "desktop"
    assert migrations._machine(con) == {}
    con.close()
    db.connect(path).close()


def test_connect_refuses_another_machines_database(tmp_path, repo):
    path = tmp_path / "g.sqlite"
    con = db.open_raw(path)
    migrations.migrate(con, log=lambda *a: None)
    con.close()
    write_site(repo, "laptop")
    with pytest.raises(db.MachineMismatch, match="belongs to machine desktop, and this is laptop"):
        db.connect(path, readonly=True)
